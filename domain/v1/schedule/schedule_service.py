"""
[일정 관리 비즈니스 서비스 (domain/v1/schedule/schedule_service.py)]

💡 역할:
- 날짜 조회 윈도우 산출(resolve_date_window) 및 반복 일정(DAILY/WEEKLY/MONTHLY/YEARLY) 전개
- schedule_policy(SSOT) 기반 카테고리별 조회·등록·수정·삭제 권한 검증
- 본인 결근계(Lv.1+) 및 사무실 직원 전체 결근계(Lv.3+) 병합 조회
"""

import calendar
from datetime import datetime, date, timedelta
from typing import Any, Dict, List, Optional
from fastapi import HTTPException
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session, joinedload

from models import Schedule, DayOff, User
from domain.dayoff.dayoff_policy_service import (
    get_dayoff_policy,
    get_user_rank_val,
    is_fcfs_user,
)
from domain.dayoff.dayoff_schema import DayOffStatus
from .schedule_policy import (
    assert_can_create_category,
    assert_can_modify_schedule,
    build_schedule_permissions,
    derive_scope,
    get_readable_personal_categories,
    get_readable_shared_categories,
)

DAY_CODE_TO_WEEKDAY = {
    "MO": 0,
    "TU": 1,
    "WE": 2,
    "TH": 3,
    "FR": 4,
    "SA": 5,
    "SU": 6,
}

DAYOFF_TYPE_LABELS = {
    "ANNUAL": "연차",
    "SICK": "병가",
    "SPECIAL": "경조사",
    "OFFICIAL": "공가",
}


def resolve_date_window(
    year: Optional[int],
    month: Optional[int],
    start_date: Optional[str],
    end_date: Optional[str],
) -> tuple[date, date]:
    """요청 파라미터(년/월 또는 시작~종료일)로부터 캘린더 조회 구간을 계산합니다."""
    if start_date and end_date:
        try:
            s_d = date.fromisoformat(start_date[:10])
            e_d = date.fromisoformat(end_date[:10])
            return (s_d, e_d if e_d >= s_d else s_d)
        except ValueError:
            raise HTTPException(status_code=400, detail="유효하지 않은 날짜 형식입니다.")

    today = date.today()
    y = year if year and 1970 <= year <= 2100 else today.year
    m = month if month and 1 <= month <= 12 else today.month
    first_day = date(y, m, 1)
    last_day = date(y, m, calendar.monthrange(y, m)[1])
    # 6주 달력 앞뒤 인접 주(최대 7일) 포함 조회
    return (first_day - timedelta(days=7), last_day + timedelta(days=7))


def _add_months(dt: datetime, months: int, target_day: Optional[int] = None) -> datetime:
    total_months = (dt.year * 12 + (dt.month - 1)) + months
    ny = total_months // 12
    nm = (total_months % 12) + 1
    last_day = calendar.monthrange(ny, nm)[1]
    nd = min(target_day or dt.day, last_day)
    return dt.replace(year=ny, month=nm, day=nd)


def _expand_schedule_occurrences(
    s: Schedule,
    win_start: date,
    win_end: date,
) -> List[Dict[str, Any]]:
    rule = s.recurrence_rule if isinstance(s.recurrence_rule, dict) else {}
    freq = str(rule.get("freq") or "NONE").upper()
    interval = max(1, int(rule.get("interval") or 1))
    by_day = [str(d).upper() for d in (rule.get("byDay") or []) if str(d).upper() in DAY_CODE_TO_WEEKDAY]
    by_month_day = rule.get("byMonthDay")
    count_limit = int(rule["count"]) if rule.get("count") else None
    until_date = None
    if rule.get("until"):
        try:
            until_date = date.fromisoformat(str(rule["until"])[:10])
        except ValueError:
            until_date = None

    base_start = s.start_at
    base_end = s.end_at if (s.end_at and s.end_at >= base_start) else base_start
    duration = base_end - base_start

    occurrences: List[tuple[datetime, datetime]] = []

    if freq == "NONE":
        if base_start.date() <= win_end and base_end.date() >= win_start:
            occurrences.append((base_start, base_end))
    else:
        max_cap = min(count_limit or 200, 200)
        generated = 0
        hard_end = min(win_end, until_date) if until_date else win_end

        if freq == "DAILY":
            cur = base_start
            while cur.date() <= hard_end and generated < max_cap:
                cur_end = cur + duration
                generated += 1
                if cur_end.date() >= win_start:
                    occurrences.append((cur, cur_end))
                cur = cur + timedelta(days=interval)

        elif freq == "WEEKLY":
            target_weekdays = sorted({DAY_CODE_TO_WEEKDAY[c] for c in by_day}) or [base_start.weekday()]
            week_start = base_start.date() - timedelta(days=base_start.weekday())
            while week_start <= hard_end and generated < max_cap:
                for wd in target_weekdays:
                    cand_date = week_start + timedelta(days=wd)
                    if cand_date < base_start.date():
                        continue
                    if cand_date > hard_end or generated >= max_cap:
                        break
                    cur = datetime.combine(cand_date, base_start.time())
                    cur_end = cur + duration
                    generated += 1
                    if cur_end.date() >= win_start:
                        occurrences.append((cur, cur_end))
                week_start += timedelta(weeks=interval)

        elif freq == "MONTHLY":
            step = 0
            day_target = int(by_month_day) if by_month_day else base_start.day
            while generated < max_cap:
                cur = _add_months(base_start, step * interval, target_day=day_target)
                if cur.date() > hard_end:
                    break
                cur_end = cur + duration
                generated += 1
                if cur_end.date() >= win_start:
                    occurrences.append((cur, cur_end))
                step += 1

        elif freq == "YEARLY":
            step = 0
            while generated < max_cap:
                cur = _add_months(base_start, step * 12 * interval, target_day=base_start.day)
                if cur.date() > hard_end:
                    break
                cur_end = cur + duration
                generated += 1
                if cur_end.date() >= win_start:
                    occurrences.append((cur, cur_end))
                step += 1

    owner_name = (getattr(s.user, "real_name", None) or getattr(s.user, "username", None)) if s.user else None
    results: List[Dict[str, Any]] = []
    for idx, (occ_start, occ_end) in enumerate(occurrences):
        start_d_str = occ_start.date().isoformat()
        end_d_str = occ_end.date().isoformat()
        results.append({
            "id": s.id if idx == 0 and freq == "NONE" else f"{s.id}_{idx}_{start_d_str}",
            "schedule_id": s.id,
            "source": "SCHEDULE",
            "user_id": s.user_id,
            "owner_name": owner_name,
            "title": s.title,
            "content": s.content,
            "category": s.category,
            "scope": s.scope,
            "color": s.color,
            "start_at": occ_start.strftime("%Y-%m-%dT%H:%M"),
            "end_at": occ_end.strftime("%Y-%m-%dT%H:%M"),
            "date": start_d_str,
            "endDate": end_d_str if end_d_str != start_d_str else None,
            "time": "종일" if s.is_all_day else occ_start.strftime("%H:%M"),
            "is_all_day": s.is_all_day,
            "display_mode": s.display_mode,
            "importance": s.importance,
            "is_dday": s.is_dday,
            "is_holiday": s.category == "HOLIDAY",
            "recurrence": rule or {"freq": "NONE", "interval": 1, "byDay": [], "byMonthDay": None, "until": None, "count": None},
        })
    return results


def _collect_dayoff_events(
    db: Session,
    current_user: User,
    win_start: date,
    win_end: date,
    include_mine: bool,
    include_all_office: bool,
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    결근계(DayOff) 오버레이 이벤트 수집:
    - include_mine (Lv.1+): 본인 결근계 조회
    - include_all_office (Lv.3+): 사무실 직원 전체 결근계 조회 (선착순 운전직 제외)
    """
    if not include_mine and not include_all_office:
        return [], [], []

    policy = get_dayoff_policy(db)
    q = (
        db.query(DayOff)
        .options(joinedload(DayOff.user).joinedload(User.profile))
        .filter(
            and_(
                DayOff.is_deleted == False,
                DayOff.date >= win_start,
                DayOff.date <= win_end,
                DayOff.status.in_([DayOffStatus.REQUESTED.value, DayOffStatus.APPROVED.value]),
            )
        )
        .order_by(DayOff.date.asc(), DayOff.user_id.asc())
    )

    if not include_all_office:
        q = q.filter(DayOff.user_id == current_user.id)

    rows = q.all()

    # 연속 휴무 그룹화 (user_id + group_id + type + status)
    buckets: Dict[str, List[DayOff]] = {}
    for r in rows:
        is_mine = r.user_id == current_user.id
        is_office_staff = bool(r.user and not is_fcfs_user(r.user, policy))
        if not ((include_mine and is_mine) or (include_all_office and is_office_staff)):
            continue
        key = f"{r.user_id}|{r.group_id or f's-{r.id}'}|{r.type}|{r.status}"
        buckets.setdefault(key, []).append(r)

    calendar_items: List[Dict[str, Any]] = []
    my_dayoffs: List[Dict[str, Any]] = []
    office_dayoffs: List[Dict[str, Any]] = []

    for key, group_rows in buckets.items():
        group_rows.sort(key=lambda x: x.date)
        # 연속 일자 분리
        runs: List[List[DayOff]] = []
        cur_run = [group_rows[0]]
        for item in group_rows[1:]:
            if item.date == cur_run[-1].date:
                continue
            if item.date == cur_run[-1].date + timedelta(days=1):
                cur_run.append(item)
            else:
                runs.append(cur_run)
                cur_run = [item]
        runs.append(cur_run)

        for run in runs:
            first = run[0]
            last = run[-1]
            u = first.user
            staff_name = (u.real_name or u.username) if u else f"사원#{first.user_id}"
            type_label = DAYOFF_TYPE_LABELS.get(first.type, first.type)
            status_label = "승인" if first.status == "APPROVED" else "대기"
            is_mine = first.user_id == current_user.id
            is_office_staff = bool(u and not is_fcfs_user(u, policy))

            title = f"{staff_name} · {type_label}({status_label})"
            item_dict = {
                "id": f"dayoff_{first.id}",
                "dayoff_id": first.id,
                "source": "DAYOFF",
                "user_id": first.user_id,
                "staff_name": staff_name,
                "primary_group": u.primary_group if u else None,
                "is_mine": is_mine,
                "is_office_staff": is_office_staff,
                "title": title,
                "content": first.memo,
                "category": "DAYOFF",
                "scope": "PERSONAL" if is_mine else "OFFICE",
                "dayoff_type": first.type,
                "dayoff_status": first.status,
                "date": first.date.isoformat(),
                "endDate": last.date.isoformat() if last.date != first.date else None,
                "days_count": len(run),
                "time": "종일",
                "is_all_day": True,
                "display_mode": "bar",
                "importance": 2,
                "is_dday": False,
                "is_holiday": False,
            }
            calendar_items.append(item_dict)
            if include_mine and is_mine:
                my_dayoffs.append(item_dict)
            if include_all_office and is_office_staff:
                office_dayoffs.append(item_dict)

    return calendar_items, my_dayoffs, office_dayoffs


def get_schedules_for_user(
    db: Session,
    current_user: User,
    start_date: date,
    end_date: date,
) -> Dict[str, Any]:
    """
    사용자 랭크 정책(schedule_policy)에 따라 허용된 카테고리만 DB에서 조회하고,
    반복 일정 전개 및 결근계 오버레이를 병합해 반환합니다.
    """
    rank = get_user_rank_val(current_user)
    permissions = build_schedule_permissions(rank)
    readable_shared = get_readable_shared_categories(rank)
    readable_personal = get_readable_personal_categories(rank)

    # 1. Schedule 테이블 조회: 정책(schedule_policy)에 허용된 카테고리만 정확히 필터링
    visibility_clauses = []
    if readable_shared:
        visibility_clauses.append(Schedule.category.in_(readable_shared))
    if readable_personal:
        visibility_clauses.append(
            and_(
                Schedule.user_id == current_user.id,
                Schedule.category.in_(readable_personal),
            )
        )

    rows: List[Schedule] = []
    if visibility_clauses:
        rows = (
            db.query(Schedule)
            .options(joinedload(Schedule.user))
            .filter(
                and_(
                    Schedule.is_deleted == False,
                    or_(*visibility_clauses),
                )
            )
            .order_by(Schedule.start_at.asc(), Schedule.id.asc())
            .all()
        )

    schedule_events: List[Dict[str, Any]] = []
    for row in rows:
        schedule_events.extend(_expand_schedule_occurrences(row, start_date, end_date))

    # 2. 결근계(DayOff) 오버레이: 본인 결근계(Lv.1+) + 사무실 직원 전체 결근계(Lv.3+)
    dayoff_events, my_dayoffs, office_dayoffs = _collect_dayoff_events(
        db=db,
        current_user=current_user,
        win_start=start_date,
        win_end=end_date,
        include_mine=permissions["can_view_my_dayoffs"],
        include_all_office=permissions["can_view_office_dayoffs"],
    )

    all_events = sorted(
        schedule_events + dayoff_events,
        key=lambda x: (x["date"], 0 if x["category"] == "HOLIDAY" else 1, str(x["title"])),
    )

    return {
        "events": all_events,
        "schedules": schedule_events,
        "my_dayoffs": my_dayoffs,
        "office_dayoffs": office_dayoffs,
        "user_rank": rank,
        "permissions": permissions,
        "can_manage_office": permissions["can_manage_office"],
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
    }


def create_schedule(db: Session, current_user: User, payload: Any) -> Schedule:
    """일정 생성: schedule_policy 기반으로 카테고리 작성 권한을 검증한 뒤 저장합니다."""
    rank = get_user_rank_val(current_user)
    permissions = build_schedule_permissions(rank)
    cat = payload.category
    assert_can_create_category(rank, cat)

    end_at = payload.end_at if (payload.end_at and payload.end_at >= payload.start_at) else payload.start_at
    rule_dict = payload.recurrence.model_dump() if payload.recurrence else {
        "freq": "NONE",
        "interval": 1,
        "byDay": [],
        "byMonthDay": None,
        "until": None,
        "count": None,
    }

    obj = Schedule(
        user_id=current_user.id,
        title=payload.title.strip(),
        content=payload.content,
        category=cat,
        scope=derive_scope(cat),
        color=payload.color or ("#ef4444" if cat == "HOLIDAY" else "#3b82f6"),
        start_at=payload.start_at,
        end_at=end_at,
        is_all_day=True if cat == "HOLIDAY" else payload.is_all_day,
        display_mode=payload.display_mode if permissions["can_use_background_mode"] else "bar",
        importance=payload.importance,
        is_dday=payload.is_dday,
        recurrence_rule=rule_dict,
    )
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return obj


def update_schedule(db: Session, current_user: User, schedule_id: int, payload: Any) -> Schedule:
    """일정 수정: 기존 일정의 수정 권한과 변경 대상 카테고리의 작성 권한을 모두 검증합니다."""
    obj = db.query(Schedule).filter(Schedule.id == schedule_id, Schedule.is_deleted == False).first()
    if not obj:
        raise HTTPException(status_code=404, detail="일정을 찾을 수 없습니다.")

    rank = get_user_rank_val(current_user)
    permissions = build_schedule_permissions(rank)
    assert_can_modify_schedule(rank, current_user.id, obj)

    data = payload.model_dump(exclude_unset=True)
    if "category" in data and data["category"]:
        assert_can_create_category(rank, data["category"])
        obj.scope = derive_scope(data["category"])

    if "display_mode" in data and not permissions["can_use_background_mode"]:
        data["display_mode"] = "bar"

    if "recurrence" in data:
        rec = data.pop("recurrence")
        obj.recurrence_rule = rec if isinstance(rec, dict) else (rec.model_dump() if rec else {})

    for k, v in data.items():
        setattr(obj, k, v)

    if obj.end_at and obj.end_at < obj.start_at:
        obj.end_at = obj.start_at
    obj.updated_at = datetime.now()
    db.commit()
    db.refresh(obj)
    return obj


def delete_schedule(db: Session, current_user: User, schedule_id: int) -> None:
    """일정 소프트 삭제: schedule_policy 기반으로 삭제 권한을 검증합니다."""
    obj = db.query(Schedule).filter(Schedule.id == schedule_id, Schedule.is_deleted == False).first()
    if not obj:
        raise HTTPException(status_code=404, detail="일정을 찾을 수 없습니다.")

    rank = get_user_rank_val(current_user)
    assert_can_modify_schedule(rank, current_user.id, obj)

    obj.is_deleted = True
    obj.updated_at = datetime.now()
    db.commit()
