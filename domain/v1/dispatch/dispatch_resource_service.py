"""
============================================================================
[차량 배차 리소스·기사 운행통계·순환로번 서비스 (domain/v1/dispatch/dispatch_resource_service.py)]
============================================================================
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload

from models import DayOff, Dispatch, RouteMaster, RouteTimetable, User
from domain.v1.dispatch.dispatch_settings_service import (
    DEFAULT_ROUTE_FLEET_RULES,
    get_dispatch_settings,
)

try:
    from redis_config import rd as redis_client
except Exception:
    redis_client = None

DISPATCH_STATS_CACHE_PREFIX = "dispatch:driver_stats:"
DISPATCH_STATS_CACHE_TTL = 300
DISPATCH_TIMETABLE_ROTATION_CACHE_KEY = "dispatch:timetable_rotation_map"
DISPATCH_TIMETABLE_ROTATION_TTL = 1800


def invalidate_driver_work_stats_cache() -> None:
    """기사별 운행 통계 Redis 캐시를 무효화합니다."""
    if redis_client is None:
        return
    try:
        keys = list(redis_client.scan_iter(match=f"{DISPATCH_STATS_CACHE_PREFIX}*"))
        if keys:
            redis_client.delete(*keys)
    except Exception:
        pass


def invalidate_timetable_rotation_cache() -> None:
    """노선 시간표 순환 맵 및 관련 통계 Redis 캐시를 무효화합니다."""
    if redis_client is not None:
        try:
            redis_client.delete(DISPATCH_TIMETABLE_ROTATION_CACHE_KEY)
        except Exception:
            pass
    invalidate_driver_work_stats_cache()


def resolve_route_fleet(
    route_name: str,
    vehicles_by_group: Dict[str, List[str]],
    route_fleet_rules: Optional[List[Dict[str, Any]]] = None,
) -> List[str]:
    """노선명과 설정된 route_fleet_rules를 기반으로 전담 차량 풀을 동적 매칭합니다."""
    r_name = str(route_name or "")
    rules = route_fleet_rules if isinstance(route_fleet_rules, list) else DEFAULT_ROUTE_FLEET_RULES
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        keywords = [str(k).strip() for k in (rule.get("keywords") or []) if str(k).strip()]
        fleet_key = str(rule.get("fleet_key") or "").strip()
        if fleet_key and any(kw in r_name for kw in keywords):
            matched = vehicles_by_group.get(fleet_key)
            if isinstance(matched, list):
                return matched
    all_vehicles: List[str] = []
    seen = set()
    for arr in (vehicles_by_group or {}).values():
        if isinstance(arr, list):
            for v in arr:
                if v not in seen:
                    seen.add(v)
                    all_vehicles.append(v)
    return all_vehicles


def get_dispatch_resources(db: Session) -> Dict[str, Any]:
    """배차 조율에 필요한 차량 풀, 기사 목록, 전역 설정을 반환합니다."""
    from domain.v1.dispatch.dispatch_builder import (
        _resolve_shared_data_path,
        load_vehicles_metadata,
    )

    vehicles_by_group = load_vehicles_metadata() or {}
    drivers_raw: Any = []
    drivers_path = _resolve_shared_data_path("drivers.json")
    if drivers_path:
        try:
            with open(drivers_path, "r", encoding="utf-8") as f:
                drivers_raw = json.load(f)
        except Exception:
            drivers_raw = []

    return {
        "vehicles_by_group": vehicles_by_group,
        "drivers": drivers_raw if isinstance(drivers_raw, list) else [],
        "settings": get_dispatch_settings(db),
    }


def _parse_hhmm_to_min(hhmm: Any) -> Optional[int]:
    s = str(hhmm or "").strip()
    m = re.match(r"^(\d{1,2}):(\d{2})$", s)
    if not m:
        return None
    h, mn = int(m.group(1)), int(m.group(2))
    if not (0 <= h <= 30 and 0 <= mn <= 59):
        return None
    return h * 60 + mn


def _calc_overlap_minutes(a_start: int, a_end: int, b_start: int, b_end: int) -> int:
    lo = max(a_start, b_start)
    hi = min(a_end, b_end)
    return max(0, hi - lo)


def _calc_night_minutes(start_min: int, end_min: int, morning_end_min: int, evening_start_min: int) -> int:
    if end_min <= start_min:
        return 0
    total = 0
    # 당일 아침 00:00 ~ morning_end_min
    total += _calc_overlap_minutes(start_min, end_min, 0, morning_end_min)
    # 당일 저녁 evening_start_min ~ 24:00 (1440)
    total += _calc_overlap_minutes(start_min, end_min, evening_start_min, 1440)
    # 자정 이후(익일 새벽 24:00 ~ 24:00 + morning_end_min)
    total += _calc_overlap_minutes(start_min, end_min, 1440, 1440 + morning_end_min)
    return total


def build_timetable_rotation_resolver(db: Session):
    """
    Dispatch.timetable_id(기준 슬롯)를 target_date 기준 실제 순환 로번(ref_t) 정보로
    변환하는 (resolve_fn, max_seq_by_route)를 반환합니다. (Redis 캐시 활용)
    """
    cached_bundle: Optional[Dict[str, Any]] = None
    if redis_client is not None:
        try:
            raw = redis_client.get(DISPATCH_TIMETABLE_ROTATION_CACHE_KEY)
            if raw:
                cached_bundle = json.loads(raw)
        except Exception:
            cached_bundle = None

    if cached_bundle is None:
        master_rows = db.query(
            RouteMaster.id, RouteMaster.start_date, RouteMaster.start_turn_seq
        ).all()
        master_info_raw = {
            str(rm_id): [rm_start_date.isoformat() if rm_start_date else None, rm_start_turn or 1]
            for rm_id, rm_start_date, rm_start_turn in master_rows
        }

        tt_rows = (
            db.query(
                RouteTimetable.id,
                RouteTimetable.route_master_id,
                RouteTimetable.route_name,
                RouteTimetable.seq,
                RouteTimetable.start_time,
                RouteTimetable.end_time,
                RouteTimetable.start_location,
                RouteTimetable.end_location,
            )
            .order_by(RouteTimetable.route_master_id, RouteTimetable.seq)
            .all()
        )
        timetables_by_rm_raw: Dict[str, List[Dict[str, Any]]] = {}
        index_by_tt_id_raw: Dict[str, List[Any]] = {}
        max_seq_raw: Dict[str, int] = {}
        for tt_id, rm_id, r_name, tt_seq, tt_start, tt_end, s_loc, e_loc in tt_rows:
            if rm_id is None:
                continue
            rm_key = str(rm_id)
            bucket = timetables_by_rm_raw.setdefault(rm_key, [])
            index_by_tt_id_raw[str(tt_id)] = [rm_key, len(bucket)]
            bucket.append({
                "route_master_id": rm_id,
                "route_name": r_name or "-",
                "seq": tt_seq or 0,
                "start_time": tt_start or "",
                "end_time": tt_end or "",
                "start_location": s_loc or "-",
                "end_location": e_loc or "-",
            })
            if tt_seq is not None:
                prev_max = max_seq_raw.get(rm_key)
                if prev_max is None or tt_seq > prev_max:
                    max_seq_raw[rm_key] = tt_seq

        start_offset_raw: Dict[str, int] = {}
        for rm_key, tts in timetables_by_rm_raw.items():
            _, s_turn = master_info_raw.get(rm_key, [None, 1])
            start_offset_raw[rm_key] = next(
                (idx for idx, item in enumerate(tts) if item["seq"] == s_turn),
                0,
            )

        cached_bundle = {
            "master_info": master_info_raw,
            "timetables_by_rm": timetables_by_rm_raw,
            "index_by_tt_id": index_by_tt_id_raw,
            "max_seq_by_route": max_seq_raw,
            "start_offset_by_rm": start_offset_raw,
        }
        if redis_client is not None:
            try:
                redis_client.set(
                    DISPATCH_TIMETABLE_ROTATION_CACHE_KEY,
                    json.dumps(cached_bundle, ensure_ascii=False),
                    ex=DISPATCH_TIMETABLE_ROTATION_TTL,
                )
            except Exception:
                pass

    master_info: Dict[str, tuple] = {}
    for rm_key, val in (cached_bundle.get("master_info") or {}).items():
        s_date = date.fromisoformat(val[0]) if val and val[0] else None
        master_info[rm_key] = (s_date, val[1] if val else 1)

    timetables_by_rm = cached_bundle.get("timetables_by_rm") or {}
    index_by_tt_id = cached_bundle.get("index_by_tt_id") or {}
    start_offset_by_rm = cached_bundle.get("start_offset_by_rm") or {}
    max_seq_by_route: Dict[int, int] = {
        int(k): v for k, v in (cached_bundle.get("max_seq_by_route") or {}).items()
    }

    def resolve(tt_id: int, d_date: date) -> Optional[Dict[str, Any]]:
        tt_meta = index_by_tt_id.get(str(tt_id))
        if not tt_meta:
            return None
        rm_key, base_idx = tt_meta
        tts = timetables_by_rm.get(rm_key) or []
        if not tts:
            return None
        rm_start_date, _ = master_info.get(rm_key, (d_date, 1))
        delta_days = max(0, (d_date - rm_start_date).days) if rm_start_date else 0
        start_offset = start_offset_by_rm.get(rm_key, 0)
        return tts[(base_idx + delta_days + start_offset) % len(tts)]

    return resolve, max_seq_by_route


from domain.v1.dispatch.dispatch_driver_stats_service import (  # noqa: E402,F401
    build_driver_work_stats,
    get_driver_dispatch_detail,
)
