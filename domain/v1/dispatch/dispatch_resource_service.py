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


def build_driver_work_stats(db: Session, target_date: date) -> Dict[str, Any]:
    """
    조회일(target_date) 기준 어제(target_date - 1일)까지의 기사별 운행 통계(월간/주간/야간/직전종료)와
    당일 결근·병가·징계 여부를 집계합니다.
    """
    settings = get_dispatch_settings(db)

    cache_key: Optional[str] = None
    if redis_client is not None:
        try:
            sig_payload = json.dumps(
                {
                    "weekly_basis": settings.get("weekly_basis"),
                    "min_rest_hours": settings.get("min_rest_hours"),
                    "night_metric_mode": settings.get("night_metric_mode"),
                    "night_route_turn_rules": settings.get("night_route_turn_rules"),
                    "night_morning_end": settings.get("night_morning_end"),
                    "night_evening_start": settings.get("night_evening_start"),
                    "stats_include_draft": settings.get("stats_include_draft"),
                },
                sort_keys=True,
                ensure_ascii=False,
            )
            sig_hash = hashlib.md5(sig_payload.encode("utf-8")).hexdigest()[:12]
            cache_key = f"{DISPATCH_STATS_CACHE_PREFIX}{target_date.isoformat()}:{sig_hash}"
            cached_raw = redis_client.get(cache_key)
            if cached_raw:
                return json.loads(cached_raw)
        except Exception:
            cache_key = None

    yesterday = target_date - timedelta(days=1)
    month_start = target_date.replace(day=1)

    if settings.get("weekly_basis") == "rolling_7d":
        week_start = target_date - timedelta(days=7)
    else:
        # 달력 주(일~토) 기준 이번 주 일요일
        days_since_sunday = (target_date.weekday() + 1) % 7
        week_start = target_date - timedelta(days=days_since_sunday)

    query_start = min(month_start, week_start, yesterday)

    resolve_tt, max_seq_by_route = build_timetable_rotation_resolver(db)

    q = (
        db.query(
            Dispatch.driver_name,
            Dispatch.target_date,
            Dispatch.start_time,
            Dispatch.timetable_id,
        )
        .filter(
            Dispatch.target_date >= query_start,
            Dispatch.target_date <= yesterday,
            Dispatch.driver_name.isnot(None),
            Dispatch.driver_name != "",
        )
    )
    if not settings.get("stats_include_draft", True):
        q = q.filter(Dispatch.status.in_(("CONFIRMED", "ANNOUNCED")))

    rows = q.all()

    night_route_rules = [
        (r["route_keyword"], set(r["turn_seqs"]))
        for r in (settings.get("night_route_turn_rules") or [])
        if r.get("route_keyword") and r.get("turn_seqs")
    ]
    morning_end_min = _parse_hhmm_to_min(settings.get("night_morning_end", "06:00")) or 360
    evening_start_min = _parse_hhmm_to_min(settings.get("night_evening_start", "21:00")) or 1260
    min_rest_min = int(settings.get("min_rest_hours", 8)) * 60

    stats_map: Dict[str, Dict[str, Any]] = {}

    def _ensure(name: str) -> Dict[str, Any]:
        if name not in stats_map:
            stats_map[name] = {
                "name": name,
                "month_dates": set(),
                "week_dates": set(),
                "month_work_minutes": 0,
                "month_night_count": 0,
                "month_night_minutes": 0,
                "prev_end_min": None,
                "prev_end_time": None,
                "worked_yesterday": False,
                "last_work_date": None,
                "dayoff_type": None,
                "dayoff_status": None,
                "is_disciplined": False,
            }
        return stats_map[name]

    for d_name_raw, d_date, disp_start_time, tt_id in rows:
        d_name = str(d_name_raw or "").strip()
        if not d_name:
            continue
        ref_t = resolve_tt(tt_id, d_date)
        if not ref_t:
            continue
        rm_id = ref_t["route_master_id"]
        tt_seq = ref_t["seq"]
        tt_start_time = ref_t["start_time"]
        tt_end_time = ref_t["end_time"]

        entry = _ensure(d_name)

        s_min = _parse_hhmm_to_min(disp_start_time or tt_start_time)
        e_min = _parse_hhmm_to_min(tt_end_time)
        if s_min is not None and e_min is not None:
            if e_min < s_min:
                e_min += 1440
            dur = max(0, e_min - s_min)
        else:
            dur = 0

        if month_start <= d_date <= yesterday:
            entry["month_dates"].add(d_date)
            entry["month_work_minutes"] += dur

            tt_route_name = ref_t.get("route_name") or ""
            matched_rule_seqs = next(
                (seqs for kw, seqs in night_route_rules if kw in tt_route_name),
                None,
            )
            if matched_rule_seqs is not None and tt_seq in matched_rule_seqs:
                entry["month_night_count"] += 1

            if s_min is not None and e_min is not None:
                entry["month_night_minutes"] += _calc_night_minutes(
                    s_min, e_min, morning_end_min, evening_start_min
                )

        if week_start <= d_date <= yesterday:
            entry["week_dates"].add(d_date)

        if d_date <= yesterday:
            if entry["last_work_date"] is None or d_date > entry["last_work_date"]:
                entry["last_work_date"] = d_date

        if d_date == yesterday:
            entry["worked_yesterday"] = True
            if e_min is not None and (entry["prev_end_min"] is None or e_min > entry["prev_end_min"]):
                entry["prev_end_min"] = e_min
                hh = (e_min % 1440) // 60
                mm = e_min % 60
                entry["prev_end_time"] = f"{hh:02d}:{mm:02d}"

    # 당일 결근·병가(DayOff) 매칭
    dayoff_rows = (
        db.query(DayOff)
        .options(joinedload(DayOff.user))
        .filter(
            DayOff.date == target_date,
            DayOff.is_deleted == False,
            DayOff.status.notin_(["REJECTED", "CANCELLED"]),
        )
        .all()
    )
    for do in dayoff_rows:
        u = do.user
        if not u:
            continue
        for cand in {getattr(u, "real_name", None), getattr(u, "username", None)}:
            if cand and str(cand).strip():
                entry = _ensure(str(cand).strip())
                entry["dayoff_type"] = do.type
                entry["dayoff_status"] = do.status

    # 직렬화 (Set 제거 및 휴식 가능 시각 계산)
    result: Dict[str, Any] = {}
    for name, st in stats_map.items():
        prev_end = st["prev_end_min"]
        earliest_today_min: Optional[int] = None
        earliest_time_str: Optional[str] = None
        if prev_end is not None:
            # 어제 기준 분(prev_end) + min_rest_min -> 오늘 자정(1440) 기준 차감
            avail_from_midnight = (prev_end + min_rest_min) - 1440
            if avail_from_midnight > 0:
                earliest_today_min = avail_from_midnight
                eh = (avail_from_midnight % 1440) // 60
                em = avail_from_midnight % 60
                earliest_time_str = f"{eh:02d}:{em:02d}"
            else:
                earliest_today_min = 0
                earliest_time_str = "00:00"

        if st["worked_yesterday"]:
            consecutive_off_days = 0
        elif st["last_work_date"] is not None:
            consecutive_off_days = max(1, (target_date - st["last_work_date"]).days - 1)
        else:
            consecutive_off_days = max(3, (target_date - query_start).days)

        result[name] = {
            "name": name,
            "month_work_days": len(st["month_dates"]),
            "week_work_days": len(st["week_dates"]),
            "month_work_minutes": st["month_work_minutes"],
            "month_night_count": st["month_night_count"],
            "month_night_minutes": st["month_night_minutes"],
            "prev_end_time": st["prev_end_time"],
            "worked_yesterday": st["worked_yesterday"],
            "consecutive_off_days": consecutive_off_days,
            "earliest_today_min": earliest_today_min,
            "earliest_available_time": earliest_time_str,
            "dayoff_type": st["dayoff_type"],
            "dayoff_status": st["dayoff_status"],
            "is_disciplined": st["is_disciplined"],
        }

    # 당일(target_date) 이미 배정된 기사 목록 (단일 노선 조회 시 타 노선 배정자 제외용)
    assigned_today_rows = (
        db.query(Dispatch.driver_name)
        .filter(
            Dispatch.target_date == target_date,
            Dispatch.driver_name.isnot(None),
            Dispatch.driver_name != "",
        )
        .distinct()
        .all()
    )
    assigned_today_drivers = sorted(
        {str(name).strip() for (name,) in assigned_today_rows if str(name or "").strip()}
    )

    payload = {
        "target_date": target_date.isoformat(),
        "stats": result,
        "assigned_today_drivers": assigned_today_drivers,
    }
    if cache_key and redis_client is not None:
        try:
            redis_client.set(cache_key, json.dumps(payload, ensure_ascii=False), ex=DISPATCH_STATS_CACHE_TTL)
        except Exception:
            pass
    return payload


def get_driver_dispatch_detail(db: Session, driver_name: str, target_date: date) -> Dict[str, Any]:
    """
    기사 상세 모달용 다중 테이블 조회:
    - 당일/명일 노선 투입 여부 (Dispatch + RouteTimetable 순환 보정)
    - 최근 30일 노선 운행 내역 및 이번 달 노선별 분포
    - 결근계·병가 작성 내역 (DayOff + User)
    """
    clean_name = str(driver_name or "").strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="기사명을 입력해 주세요.")

    resolve_tt, _ = build_timetable_rotation_resolver(db)
    month_start = target_date.replace(day=1)
    recent_start = min(month_start, target_date - timedelta(days=30))
    tomorrow = target_date + timedelta(days=1)

    disp_rows = (
        db.query(
            Dispatch.target_date,
            Dispatch.timetable_id,
            Dispatch.vehicle_no,
            Dispatch.start_time,
            Dispatch.status,
            Dispatch.memo,
        )
        .filter(
            Dispatch.driver_name == clean_name,
            Dispatch.target_date >= recent_start,
            Dispatch.target_date <= tomorrow,
        )
        .order_by(Dispatch.target_date.desc())
        .all()
    )

    today_assignments: List[Dict[str, Any]] = []
    tomorrow_assignments: List[Dict[str, Any]] = []
    recent_dispatches: List[Dict[str, Any]] = []
    route_counts: Dict[str, int] = {}

    for d_date, tt_id, vno, disp_start, status_val, memo_val in disp_rows:
        ref_t = resolve_tt(tt_id, d_date) if tt_id else None
        item = {
            "target_date": d_date.isoformat(),
            "route_name": ref_t["route_name"] if ref_t else "-",
            "seq": ref_t["seq"] if ref_t else 0,
            "vehicle_no": vno or "-",
            "start_time": disp_start or (ref_t["start_time"] if ref_t else ""),
            "end_time": ref_t["end_time"] if ref_t else "",
            "status": status_val or "DRAFT",
            "memo": memo_val or "",
        }
        if d_date == target_date:
            today_assignments.append(item)
        elif d_date == tomorrow:
            tomorrow_assignments.append(item)
        else:
            if len(recent_dispatches) < 12:
                recent_dispatches.append(item)
            if month_start <= d_date < target_date and item["route_name"] != "-":
                route_counts[item["route_name"]] = route_counts.get(item["route_name"], 0) + 1

    route_breakdown = [
        {"route_name": rname, "count": cnt}
        for rname, cnt in sorted(route_counts.items(), key=lambda x: (-x[1], x[0]))
    ]

    # 결근계 · 병가 작성 내역 (최근 60일 ~ 향후 30일)
    matched_users = (
        db.query(User.id)
        .filter(or_(User.real_name == clean_name, User.username == clean_name))
        .all()
    )
    user_ids = [u_id for (u_id,) in matched_users]
    dayoff_history: List[Dict[str, Any]] = []
    if user_ids:
        do_rows = (
            db.query(DayOff)
            .filter(
                DayOff.user_id.in_(user_ids),
                DayOff.is_deleted == False,
                DayOff.date >= target_date - timedelta(days=60),
                DayOff.date <= target_date + timedelta(days=30),
            )
            .order_by(DayOff.date.desc())
            .limit(15)
            .all()
        )
        for do in do_rows:
            dayoff_history.append({
                "id": do.id,
                "date": do.date.isoformat() if do.date else "",
                "type": do.type,
                "status": do.status,
                "memo": do.memo or "",
                "create_date": do.create_date.strftime("%Y-%m-%d %H:%M") if do.create_date else "",
            })

    return {
        "driver_name": clean_name,
        "target_date": target_date.isoformat(),
        "today_assignments": today_assignments,
        "tomorrow_assignments": tomorrow_assignments,
        "recent_dispatches": recent_dispatches,
        "route_breakdown": route_breakdown,
        "dayoff_history": dayoff_history,
    }
