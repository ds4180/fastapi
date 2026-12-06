"""
============================================================================
[차량 배차 공개 상태 머신 & 자동고지·푸시 알림 서비스 (domain/v1/dispatch/dispatch_announce_service.py)]
============================================================================
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from models import Dispatch, RouteTimetable, SystemConfig, User
from domain.v1.dispatch.dispatch_settings_service import (
    DEFAULT_DISPATCH_SETTINGS,
    _now_kst,
    get_dispatch_settings,
)

DISPATCH_AUTO_ANNOUNCE_STATE_KEY = "dispatch_auto_announce_state"
DISPATCH_PUBLISHED_DATES_KEY = "dispatch_published_dates"


def get_published_dates_map(db: Session) -> Dict[str, Any]:
    """날짜별 배차 공개(배포) 상태 맵을 조회합니다. ({'YYYY-MM-DD': {'published_at': ..., 'mode': ...}})"""
    row = db.query(SystemConfig).filter(SystemConfig.key == DISPATCH_PUBLISHED_DATES_KEY).first()
    if row and isinstance(row.value, dict):
        return dict(row.value)
    return {}


def is_date_published(db: Session, target_date: date) -> bool:
    """해당 날짜의 배차가 공개(배포)되었는지 여부를 반환합니다. (날짜 단위 단일 진실 공급원)"""
    date_key = target_date.isoformat()
    pub_map = get_published_dates_map(db)
    if date_key in pub_map:
        entry = pub_map.get(date_key)
        if isinstance(entry, dict) and entry.get("published") is False:
            return False
        return True
    # 하위 호환: 기존에 행 단위 ANNOUNCED로 저장된 날짜도 공개된 것으로 인정
    return (
        db.query(Dispatch.id)
        .filter(Dispatch.target_date == target_date, Dispatch.status == "ANNOUNCED")
        .first()
        is not None
    )


def get_dispatch_date_state(db: Session, target_date: date) -> Dict[str, Any]:
    """
    [배차 상태 머신 단일 진실 공급원 (SSOT)]
    특정 날짜의 저장/확정/배포/재배포 가능 여부를 일관되게 계산합니다.
    - PAST (< today): 수정·저장·확정·배포 모두 불가
    - TODAY (== today): 긴급 수정 저장 가능
    - D_MINUS_1 (== today + 1): 저장·확정↔확정취소 무제한, 최초 배포 1회, 공개취소↔재배포 무제한
    - FUTURE (> today + 1): 언제든 DRAFT 저장 가능, 확정·배포 불가
    """
    from domain.v1.dispatch.dispatch_builder import query_active_routes_for_date

    today_kst = _now_kst().date()
    tomorrow_kst = today_kst + timedelta(days=1)
    if target_date < today_kst:
        date_role = "PAST"
    elif target_date == today_kst:
        date_role = "TODAY"
    elif target_date == tomorrow_kst:
        date_role = "D_MINUS_1"
    else:
        date_role = "FUTURE"

    date_key = target_date.isoformat()
    pub_map = get_published_dates_map(db)
    meta = pub_map.get(date_key) if isinstance(pub_map.get(date_key), dict) else None

    active_routes = query_active_routes_for_date(db, target_date)
    route_ids = [r["id"] for r in active_routes if isinstance(r, dict) and r.get("id")]

    total_count = 0
    saved_count = 0
    confirmed_count = 0
    announced_count = 0

    if route_ids:
        tt_ids = [
            tid
            for (tid,) in db.query(RouteTimetable.id)
            .filter(RouteTimetable.route_master_id.in_(route_ids))
            .all()
        ]
        total_count = len(tt_ids)
        if tt_ids:
            saved_count = (
                db.query(Dispatch.id)
                .filter(Dispatch.target_date == target_date, Dispatch.timetable_id.in_(tt_ids))
                .count()
            )
            confirmed_count = (
                db.query(Dispatch.id)
                .filter(
                    Dispatch.target_date == target_date,
                    Dispatch.timetable_id.in_(tt_ids),
                    Dispatch.status.in_(("CONFIRMED", "ANNOUNCED")),
                )
                .count()
            )
            announced_count = (
                db.query(Dispatch.id)
                .filter(
                    Dispatch.target_date == target_date,
                    Dispatch.timetable_id.in_(tt_ids),
                    Dispatch.status == "ANNOUNCED",
                )
                .count()
            )

    published = is_date_published(db, target_date)
    publish_count = int((meta or {}).get("publish_count") or (1 if (meta and meta.get("published", True)) else 0))
    was_published = bool(publish_count > 0 or (meta and meta.get("unpublished_at")))
    is_all_confirmed = bool(total_count > 0 and confirmed_count >= total_count)

    return {
        "target_date": date_key,
        "date_role": date_role,
        "published": published,
        "was_published": was_published,
        "publish_count": publish_count,
        "confirmed": is_all_confirmed,
        "confirmed_count": confirmed_count,
        "announced_count": announced_count,
        "saved_count": saved_count,
        "total_count": total_count,
        "meta": meta,
        "can_save_draft": date_role != "PAST",
        "can_confirm_toggle": date_role == "D_MINUS_1" and not published,
        "can_initial_publish": date_role == "D_MINUS_1" and is_all_confirmed and not published and not was_published,
        "can_republish": date_role == "D_MINUS_1" and is_all_confirmed and not published and was_published,
        "can_unpublish": date_role == "D_MINUS_1" and published,
    }


def set_date_published(
    db: Session,
    target_date: date,
    published: bool,
    *,
    mode: str = "manual",
) -> Dict[str, Any]:
    """
    전날(D-1) 배차의 공개(최초 배포 1회) / 공개 취소(무제한) / 재배포(무제한) 상태를 원자적으로 전이합니다.
    """
    date_key = target_date.isoformat()
    now_kst = _now_kst()
    tomorrow_kst = now_kst.date() + timedelta(days=1)

    if target_date != tomorrow_kst:
        raise HTTPException(
            status_code=400,
            detail="배차 배포 및 배포 취소는 운행 전날(D-1, 내일 배차)에만 수행할 수 있습니다.",
        )

    now_str = now_kst.strftime("%Y-%m-%d %H:%M")
    row = db.query(SystemConfig).filter(SystemConfig.key == DISPATCH_PUBLISHED_DATES_KEY).first()
    pub_map = dict(row.value) if (row and isinstance(row.value, dict)) else {}

    cutoff = (now_kst.date() - timedelta(days=30)).isoformat()
    pub_map = {k: v for k, v in pub_map.items() if str(k) >= cutoff}

    prev_meta = pub_map.get(date_key) if isinstance(pub_map.get(date_key), dict) else {}
    prev_published = bool(prev_meta.get("published", True)) if prev_meta else False
    prev_count = int(prev_meta.get("publish_count") or 0)
    if prev_count == 0 and prev_meta:
        prev_count = 1

    is_reannounce = False
    publish_count = prev_count

    if published:
        if prev_published:
            raise HTTPException(
                status_code=409,
                detail="이미 배포(공개) 중인 배차입니다. 재배포하려면 먼저 '배포 취소'를 실행해 주세요.",
            )
        is_reannounce = bool(prev_meta.get("unpublished_at")) or prev_count > 0
        publish_count = prev_count + 1
        pub_map[date_key] = {
            "published": True,
            "published_at": now_str,
            "mode": mode,
            "publish_count": publish_count,
            "is_reannounce": is_reannounce,
            "unpublished_at": prev_meta.get("unpublished_at"),
        }
    else:
        if not prev_published and not is_date_published(db, target_date):
            raise HTTPException(
                status_code=409,
                detail="현재 배포(공개) 중인 상태가 아닙니다.",
            )
        publish_count = max(1, prev_count)
        pub_map[date_key] = {
            **prev_meta,
            "published": False,
            "unpublished_at": now_str,
            "publish_count": publish_count,
        }
        # 배포 취소 시 확정/배포 상태를 DRAFT로 되돌려 수정 및 재확정->재배포 흐름을 따르도록 함
        db.query(Dispatch).filter(
            Dispatch.target_date == target_date,
            Dispatch.status.in_(("ANNOUNCED", "CONFIRMED")),
        ).update({"status": "DRAFT"}, synchronize_session=False)

    if row:
        row.value = pub_map
        flag_modified(row, "value")
    else:
        db.add(
            SystemConfig(
                key=DISPATCH_PUBLISHED_DATES_KEY,
                value=pub_map,
                description="날짜별 배차 공개(배포) 상태",
            )
        )
    db.commit()
    return {
        "target_date": date_key,
        "published": published,
        "is_reannounce": is_reannounce,
        "publish_count": publish_count,
        "meta": pub_map.get(date_key),
    }


def filter_custom_dispatch_rows(db: Session, target_date: date, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """백엔드 단일 진실 공급원(SSOT): 날짜 단위 공개 여부 및 예고 구간 정책으로 조회 가능 여부를 판정합니다."""
    today = datetime.now().date()
    tomorrow = today + timedelta(days=1)
    settings = get_dispatch_settings(db)

    if target_date == today:
        if settings.get("confirm_d_day_always_open", True):
            return rows
        return rows if is_date_published(db, today) else []

    if target_date == tomorrow:
        if not settings.get("confirm_d1_require_announced", True):
            return rows
        return rows if is_date_published(db, tomorrow) else []

    # 미래(D+2+) 배차 예고는 verify_custom_preview_access()의 날짜 구간/일시정지 정책만으로 결정
    return rows


def announce_tomorrow_dispatch(
    db: Session,
    *,
    force: bool = False,
    trigger_user: Optional[User] = None,
) -> Dict[str, Any]:
    """명일(D+1) 배차를 일괄 확정(CONFIRMED)하고 인앱 알림 + 웹 푸시를 발송합니다."""
    from domain.v1.dispatch.dispatch_builder import (
        build_daily_dispatch_rows,
        query_active_routes_for_date,
    )
    from core.notify import safe_notify
    from domain.push.push_service import (
        is_push_domain_enabled,
        dispatch_push_async,
        send_push_to_app_users,
    )

    settings = get_dispatch_settings(db)
    now = _now_kst()
    today_str = now.date().isoformat()
    tomorrow = now.date() + timedelta(days=1)
    tomorrow_str = tomorrow.isoformat()

    # 🔒 [상태 머신 검증] 전날(D-1) 전체 노선 확정(CONFIRMED) 및 미배포 상태 검증
    state = get_dispatch_date_state(db, tomorrow)
    if state["published"]:
        if not force:
            return {"status": "already_published", "target_date": tomorrow_str, "updated_count": 0}
        raise HTTPException(
            status_code=409,
            detail="이미 배포(공개) 중인 명일 배차입니다. 재배포하려면 먼저 '배포 취소'를 실행해 주세요.",
        )
    if not state["confirmed"]:
        if not force:
            return {
                "status": "waiting_confirmation",
                "target_date": tomorrow_str,
                "confirmed_count": state["confirmed_count"],
                "total_count": state["total_count"],
            }
        raise HTTPException(
            status_code=400,
            detail=f"모든 노선의 명일 배차가 확정되어야 배포할 수 있습니다. (현재 확정: {state['confirmed_count']}/{state['total_count']})",
        )

    active_routes = query_active_routes_for_date(db, tomorrow)
    route_ids = [r["id"] for r in active_routes if isinstance(r, dict) and r.get("id")]

    updated_count = 0
    already_announced_all = True

    if route_ids:
        timetable_rows = (
            db.query(RouteTimetable)
            .filter(RouteTimetable.route_master_id.in_(route_ids))
            .all()
        )
        tt_ids = [t.id for t in timetable_rows]
        existing_map: Dict[int, Dispatch] = {}
        if tt_ids:
            existing_rows = (
                db.query(Dispatch)
                .filter(Dispatch.target_date == tomorrow, Dispatch.timetable_id.in_(tt_ids))
                .all()
            )
            existing_map = {d.timetable_id: d for d in existing_rows}

        for rid in route_ids:
            computed_rows = build_daily_dispatch_rows(db, tomorrow, rid)
            for cr in computed_rows:
                tid = cr.get("timetable_id")
                if not tid:
                    continue
                d_row = existing_map.get(tid)
                if d_row:
                    if d_row.status != "ANNOUNCED":
                        already_announced_all = False
                        d_row.status = "ANNOUNCED"
                        updated_count += 1
                else:
                    already_announced_all = False
                    new_row = Dispatch(
                        target_date=tomorrow,
                        timetable_id=tid,
                        driver_name=cr.get("driver_name"),
                        vehicle_no=cr.get("vehicle_no"),
                        start_time=cr.get("start_time"),
                        status="ANNOUNCED",
                        memo=cr.get("memo") or "",
                    )
                    db.add(new_row)
                    existing_map[tid] = new_row
                    updated_count += 1

        if not existing_map:
            already_announced_all = False

    if not force and settings.get("auto_announce_skip_if_confirmed", True) and already_announced_all and updated_count == 0:
        return {"status": "skipped_already_announced", "target_date": tomorrow_str, "updated_count": 0}

    db.commit()
    pub_res = set_date_published(db, tomorrow, True, mode="manual" if force else "auto")
    is_reannounce = bool(pub_res.get("is_reannounce", False))
    publish_count = int(pub_res.get("publish_count") or 1)

    # 자동/수동 고지 실행 이력 기록 (수동 배포가 예약된 자동 배포를 막지 않도록 분리)
    state_row = db.query(SystemConfig).filter(SystemConfig.key == DISPATCH_AUTO_ANNOUNCE_STATE_KEY).first()
    prev_val = dict(state_row.value) if (state_row and isinstance(state_row.value, dict)) else {}
    state_val = {
        **prev_val,
        "target_date": tomorrow_str,
        "ran_at": now.strftime("%Y-%m-%d %H:%M"),
    }
    if force:
        state_val["last_manual_date"] = today_str
        state_val["last_manual_at"] = now.strftime("%Y-%m-%d %H:%M")
    else:
        state_val["last_run_date"] = today_str
        state_val["last_auto_date"] = today_str
        state_val["last_auto_at"] = now.strftime("%Y-%m-%d %H:%M")
    if state_row:
        state_row.value = state_val
        flag_modified(state_row, "value")
    else:
        db.add(SystemConfig(key=DISPATCH_AUTO_ANNOUNCE_STATE_KEY, value=state_val, description="명일 배차 자동 고지 실행 이력"))
    db.commit()

    push_sent = False
    if settings.get("auto_announce_push", True):
        # 전체 활성 사용자 ID 조회 (dispatch 앱 접근 가능 대상)
        active_users = db.query(User).all()
        target_ids = [u.id for u in active_users if u.profile is None or u.profile.is_active is not False]
        min_rank = int(settings.get("announce_sender_min_rank", 4))
        sender = trigger_user or next((u for u in active_users if u.rank() >= min_rank), None)
        if is_reannounce:
            title_tpl = str(
                settings.get("reannounce_title_template")
                or DEFAULT_DISPATCH_SETTINGS["reannounce_title_template"]
            )
            body_tpl = str(
                settings.get("reannounce_body_template")
                or DEFAULT_DISPATCH_SETTINGS["reannounce_body_template"]
            )
        else:
            title_tpl = str(
                settings.get("auto_announce_title_template")
                or DEFAULT_DISPATCH_SETTINGS["auto_announce_title_template"]
            )
            body_tpl = str(
                settings.get("auto_announce_body_template")
                or DEFAULT_DISPATCH_SETTINGS["auto_announce_body_template"]
            )
        title = title_tpl.replace("{target_date}", tomorrow_str)
        msg = body_tpl.replace("{target_date}", tomorrow_str)
        if sender and target_ids:
            safe_notify(
                db=db,
                category="NOTIFICATION",
                title=title,
                message=msg,
                sender=sender,
                target_user_ids=target_ids,
                level=2,
                link="/v1/custom/dispatch",
                extra_payload={
                    "target_date": tomorrow_str,
                    "is_reannounce": is_reannounce,
                    "publish_count": publish_count,
                    "send_web_push": False,
                },
            )
        if is_push_domain_enabled(db, "dispatch_announce"):
            dispatch_push_async(
                send_push_to_app_users,
                app_id="dispatch",
                title=title,
                body=msg,
                url="/v1/custom/dispatch",
            )
        push_sent = True

    return {
        "status": "announced",
        "target_date": tomorrow_str,
        "updated_count": updated_count,
        "push_sent": push_sent,
        "is_reannounce": is_reannounce,
        "publish_count": publish_count,
    }


def _check_and_run_auto_announce_impl(
    db: Session,
    *,
    get_settings_fn: Callable[[Session], Dict[str, Any]] = get_dispatch_settings,
    now_fn: Callable[[], datetime] = _now_kst,
    get_date_state_fn: Callable[[Session, date], Dict[str, Any]] = get_dispatch_date_state,
    announce_fn: Callable[..., Dict[str, Any]] = announce_tomorrow_dispatch,
) -> Dict[str, Any]:
    """자동 고지 스케줄러 내부 구현 (테스트/파사드 의존성 주입 지원)."""
    settings = get_settings_fn(db)
    if not settings.get("auto_announce_enabled", False):
        return {"status": "disabled"}

    now = now_fn()
    now_hhmm = now.strftime("%H:%M")
    target_hhmm = str(settings.get("auto_announce_time") or "17:00")

    if now_hhmm < target_hhmm:
        return {"status": "waiting", "now": now_hhmm, "target": target_hhmm}

    tomorrow = now.date() + timedelta(days=1)
    state = get_date_state_fn(db, tomorrow)
    if state["published"]:
        return {"status": "already_published", "date": tomorrow.isoformat()}
    if state["was_published"]:
        return {"status": "manual_republish_required", "date": tomorrow.isoformat()}
    if not state["confirmed"]:
        return {
            "status": "waiting_confirmation",
            "date": tomorrow.isoformat(),
            "confirmed_count": state["confirmed_count"],
            "total_count": state["total_count"],
        }

    return announce_fn(db, force=False)


def check_and_run_auto_announce(db: Session) -> Dict[str, Any]:
    """
    1분 주기 크론에서 호출되어 설정된 자동 고지 시각(D-1 xx:yy)에 명일 배차를 최초 1회 자동 공개합니다.
    - 이미 공개 중(published=True)이거나 공개 취소 이력이 있는(was_published=True) 날짜는
      자동 재공개하지 않으며, 반드시 관리자가 수동 [재공개] 버튼으로만 처리합니다.
    - 전 노선 확정 완료(confirmed=True) 상태일 때만 실행됩니다.
    """
    return _check_and_run_auto_announce_impl(db)
