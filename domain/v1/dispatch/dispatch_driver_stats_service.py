"""
============================================================================
[배차 기사 운행통계·상세 이력 서비스 (domain/v1/dispatch/dispatch_driver_stats_service.py)]
============================================================================
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload

from domain.v1.dispatch.dispatch_settings_service import get_dispatch_settings
from models import DayOff, Dispatch, User


def build_driver_work_stats(db: Session, target_date: date) -> Dict[str, Any]:
    """
    조회일(target_date) 기준 어제(target_date - 1일)까지의 기사별 운행 통계(월간/주간/야간/직전종료)와
    당일 결근·병가·징계 여부를 집계합니다.
    """
    from domain.v1.dispatch.dispatch_resource_service import (
        DISPATCH_STATS_CACHE_PREFIX,
        DISPATCH_STATS_CACHE_TTL,
        _calc_night_minutes,
        _parse_hhmm_to_min,
        build_timetable_rotation_resolver,
        redis_client,
    )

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
        days_since_sunday = (target_date.weekday() + 1) % 7
        week_start = target_date - timedelta(days=days_since_sunday)

    query_start = min(month_start, week_start, yesterday)

    resolve_tt, _ = build_timetable_rotation_resolver(db)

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

    result: Dict[str, Any] = {}
    for name, st in stats_map.items():
        prev_end = st["prev_end_min"]
        earliest_today_min: Optional[int] = None
        earliest_time_str: Optional[str] = None
        if prev_end is not None:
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
    from domain.v1.dispatch.dispatch_resource_service import build_timetable_rotation_resolver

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
