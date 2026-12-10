"""
============================================================================
[결근/휴무 선착순 정원·직군 판별·월간 현황 서비스 (domain/dayoff/dayoff_quota_service.py)]
============================================================================
"""

import calendar
from datetime import date
from typing import Any, Dict, List, Optional
from sqlalchemy import and_
from sqlalchemy.orm import Session, joinedload

from domain.dayoff.dayoff_schema import DayOffStatus
from models import DayOff, User


def get_user_rank_val(user: Optional[User]) -> int:
    if not user:
        return 0
    if callable(getattr(user, "rank", None)):
        return int(user.rank() or 0)
    if getattr(user, "profile", None) and user.profile.rank_level is not None:
        return int(user.profile.rank_level)
    return 0


def is_fcfs_user(user: Optional[User], policy: Dict[str, Any]) -> bool:
    """
    사용자가 운전직(선착순제: FCFS) 대상인지 판별합니다.
    - False 반환 시 사무직(신청·승인제: APPROVAL)으로 동작합니다.
    """
    if not user:
        return False

    mode = policy.get("classify_mode", "BOTH")
    fcfs_groups = set(policy.get("fcfs_groups") or [])
    fcfs_ranks = set(policy.get("fcfs_ranks") or [])

    raw_groups = user.all_groups() if callable(getattr(user, "all_groups", None)) else (getattr(user, "all_groups", None) or [])
    user_groups = set(raw_groups)
    if user.primary_group:
        user_groups.add(user.primary_group)

    user_rank = get_user_rank_val(user)

    group_match = bool(fcfs_groups and (user_groups & fcfs_groups))
    rank_match = user_rank in fcfs_ranks

    if mode == "GROUP":
        return group_match
    if mode == "RANK":
        return rank_match
    return group_match or rank_match


def get_quota_for_date(
    date_str: str,
    policy: Dict[str, Any],
    date_overrides: Optional[Dict[str, int]] = None,
) -> int:
    overrides = date_overrides if date_overrides is not None else (policy.get("date_overrides") or {})
    if date_str in overrides:
        return max(0, int(overrides[date_str]))
    return max(0, int(policy.get("daily_quota", 3)))


def get_user_monthly_request_count(db: Session, user_id: int, year: int, month: int) -> int:
    """특정 월에 사용자가 제출한 활성 결근계(group_id 또는 단건) 횟수를 반환합니다."""
    _, last_day = calendar.monthrange(year, month)
    start_d = date(year, month, 1)
    end_d = date(year, month, last_day)

    rows = (
        db.query(DayOff.id, DayOff.group_id)
        .filter(
            and_(
                DayOff.user_id == user_id,
                DayOff.date >= start_d,
                DayOff.date <= end_d,
                DayOff.is_deleted == False,
                DayOff.status.in_([DayOffStatus.REQUESTED.value, DayOffStatus.APPROVED.value]),
            )
        )
        .all()
    )
    batches = {r.group_id or f"single-{r.id}" for r in rows}
    return len(batches)


def get_fcfs_approved_count_for_date(db: Session, target_date: date, policy: Dict[str, Any]) -> int:
    """특정 날짜에 선착순(운전직) 대상자 중 승인(APPROVED)된 휴무 인원 수를 반환합니다."""
    rows = (
        db.query(DayOff)
        .options(joinedload(DayOff.user).joinedload(User.profile))
        .filter(
            and_(
                DayOff.date == target_date,
                DayOff.is_deleted == False,
                DayOff.status == DayOffStatus.APPROVED.value,
            )
        )
        .all()
    )
    count = 0
    for r in rows:
        if r.user and is_fcfs_user(r.user, policy):
            count += 1
    return count


def get_monthly_quota_status(
    db: Session,
    year: int,
    month: int,
    current_user: Optional[User] = None,
) -> Dict[str, Any]:
    """
    지정된 연/월의 일자별 선착순 정원(Quota), 현재 확정 인원, 마감 여부를 반환합니다.
    각 날짜별로 pick()으로 선택된 정책 레코드를 적용해 과거/현재/미래 정원이 공존합니다.
    """
    from domain.dayoff.dayoff_policy_service import (
        compute_request_window,
        get_all_dayoff_policies,
        get_date_overrides,
        resolve_policy_for_date,
    )

    policy_rows = get_all_dayoff_policies(db)
    date_overrides = get_date_overrides(db)
    _, last_day = calendar.monthrange(year, month)
    start_d = date(year, month, 1)
    end_d = date(year, month, last_day)

    rows = (
        db.query(DayOff)
        .options(joinedload(DayOff.user).joinedload(User.profile))
        .filter(
            and_(
                DayOff.date >= start_d,
                DayOff.date <= end_d,
                DayOff.is_deleted == False,
                DayOff.status == DayOffStatus.APPROVED.value,
            )
        )
        .all()
    )

    day_policies: Dict[str, Dict[str, Any]] = {}
    for day_num in range(1, last_day + 1):
        d_obj = date(year, month, day_num)
        day_policies[str(d_obj)] = resolve_policy_for_date(policy_rows, d_obj)

    counts_by_date: Dict[str, int] = {}
    names_by_date: Dict[str, List[str]] = {}
    for r in rows:
        d_str = str(r.date)
        d_policy = day_policies.get(d_str) or resolve_policy_for_date(policy_rows, r.date)
        if r.user and is_fcfs_user(r.user, d_policy):
            counts_by_date[d_str] = counts_by_date.get(d_str, 0) + 1
            staff_name = r.user.real_name or r.user.username
            names_by_date.setdefault(d_str, []).append(staff_name)

    days_map: Dict[str, Any] = {}
    for day_num in range(1, last_day + 1):
        d_str = f"{year:04d}-{month:02d}-{day_num:02d}"
        d_policy = day_policies[d_str]
        quota = get_quota_for_date(d_str, d_policy, date_overrides)
        approved_cnt = counts_by_date.get(d_str, 0)
        remaining = max(0, quota - approved_cnt)
        days_map[d_str] = {
            "date": d_str,
            "quota": quota,
            "policy_id": d_policy.get("id"),
            "effective_date": d_policy.get("effective_date"),
            "is_override": d_str in date_overrides,
            "approved_count": approved_cnt,
            "remaining": remaining,
            "is_full": approved_cnt >= quota,
            "approved_names": names_by_date.get(d_str, []),
        }

    today = date.today()
    ref_date = today if (year == today.year and month == today.month) else start_d
    summary_policy = resolve_policy_for_date(policy_rows, ref_date)
    today_policy = resolve_policy_for_date(policy_rows, today)
    user_is_fcfs = is_fcfs_user(current_user, summary_policy) if current_user else False

    if user_is_fcfs:
        request_window = compute_request_window(today_policy, today)
    else:
        request_window = {
            "today": str(today),
            "min_advance_days": 0,
            "max_advance_days": 0,
            "min_date": None,
            "max_date": None,
        }

    monthly_used = (
        get_user_monthly_request_count(db, current_user.id, year, month)
        if current_user else 0
    )

    return {
        "policy": summary_policy,
        "today_policy": today_policy,
        "request_window": request_window,
        "user_mode": "FCFS" if user_is_fcfs else "APPROVAL",
        "enforce_limits": user_is_fcfs,
        "user_primary_group": current_user.primary_group if current_user else None,
        "user_rank_level": get_user_rank_val(current_user),
        "monthly_used_count": monthly_used,
        "year": year,
        "month": month,
        "days": days_map,
    }
