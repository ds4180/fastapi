"""
============================================================================
[사내 전역 공지 및 업무 지시 알림 비즈니스 로직 (domain/alert/alert_crud.py)]
============================================================================

💡 이 파일의 역할:
사내 알림 데이터베이스 CRUD 작업 및 실시간 통신(웹소켓 브로드캐스트, L5 웹푸시)을
처리하는 핵심 서비스 계층입니다.
"""

from typing import Optional, List
from datetime import datetime
from fastapi import BackgroundTasks
from sqlalchemy.orm import Session

from models import Alert, User
from domain.alert.alert_schema import AlertCreate, AlertUpdate
from domain.ws.ws_service import manager
from domain.push.push_service import send_push_to_all
from core.audit import safe_log_audit


def get_alert_list(db: Session) -> List[Alert]:
    """
    모든 알림 목록 조회 (관리자용 히스토리)
    """
    return db.query(Alert).order_by(Alert.create_date.desc()).all()


def get_active_alerts(db: Session, user: Optional[User] = None) -> List[Alert]:
    """
    현재 활성화된 알림 목록 조회 (로그인 사용자용 필터링)
    - 🔒 핵심 보안 규칙: 로그인하지 않은 비회원/손님(user is None)에게는 사내 업무 공지가 일체 반환되지 않습니다.
    - 활성 상태(`is_active == True`) 및 노출 기간(`start_date` ~ `end_date`) 일치 여부 확인
    - 특정 대상 유저(`target_users`)가 설정된 경우 해당 사용자에게만 필터링하여 노출
    """
    # 🛡️ [비로그인 차단] 로그인 세션이 없으면 즉시 빈 목록 반환 (사내 정보 유출 원천 차단)
    if not user:
        return []

    now = datetime.now()
    query = db.query(Alert).filter(
        Alert.is_active == True,
        (Alert.start_date == None) | (Alert.start_date <= now),
        (Alert.end_date == None) | (Alert.end_date >= now)
    )
    all_active = query.all()

    filtered_alerts: List[Alert] = []
    current_user_id_str = str(user.id)

    # Redis 클라이언트 로드 (타겟 그룹 실시간 판별용)
    rd_client = None
    try:
        from redis_config import rd
        rd_client = rd
    except Exception:
        pass

    for a in all_active:
        # DB 컬럼 누락 방어
        if not hasattr(a, 'position') or a.position is None:
            a.position = 'top'

        is_matched = False

        # 🎯 1. Redis 타겟 그룹 필터링 (target-group 앱 연산 출력물)
        if hasattr(a, 'target_group') and a.target_group and a.target_group.strip():
            tg_name = a.target_group.strip()
            if rd_client:
                try:
                    if rd_client.sismember(f"group:data:{tg_name}", current_user_id_str):
                        is_matched = True
                except Exception:
                    pass

        # 🎯 2. 특정 타겟 유저 필터링
        if not is_matched and a.target_users and a.target_users.strip():
            target_ids = [uid.strip() for uid in a.target_users.split(',') if uid.strip()]
            if current_user_id_str in target_ids:
                is_matched = True

        # 🎯 3. 그룹이나 개별 대상이 지정되지 않은 경우 전사 전체 공지로 노출
        has_group = bool(hasattr(a, 'target_group') and a.target_group and a.target_group.strip())
        has_users = bool(a.target_users and a.target_users.strip())
        if not has_group and not has_users:
            is_matched = True

        if is_matched:
            filtered_alerts.append(a)

    return filtered_alerts


async def create_alert(
    db: Session,
    alert_create: AlertCreate,
    user: User,
    background_tasks: BackgroundTasks
) -> Alert:
    """
    새로운 알림 생성
    - Level 5(시스템 락 / 비상 공지)의 경우 전 사용자에게 백그라운드 Web Push 자동 발송 (HIST-007 표준)
    - 실시간 WebSocket 브로드캐스트로 접속 중인 모든 클라이언트 즉각 갱신 유도
    """
    from domain.alert.alert_service import format_alert_inbox_title, get_alert_settings
    alert_cfg = get_alert_settings(db)

    db_alert = Alert(
        message=alert_create.message,
        level=alert_create.level or alert_cfg["default_level"],
        style=alert_create.style or alert_cfg["default_style"],
        position=alert_create.position or 'top',
        category=alert_create.category or 'NOTIFICATION',
        target_group=alert_create.target_group,
        route=alert_create.route,
        redirect_url=alert_create.redirect_url,
        start_date=alert_create.start_date,
        end_date=alert_create.end_date,
        target_users=alert_create.target_users,
        confirm_text=alert_create.confirm_text or alert_cfg["default_confirm_text"],
        reset_sec=alert_create.reset_sec,
        create_date=datetime.now(),
        user=user
    )
    db.add(db_alert)
    db.commit()
    db.refresh(db_alert)

    # 📱 [전역 통합 알림 단일화 core.notify 호출]
    cat = alert_create.category or ("INSTRUCTION" if alert_create.position == "modal" else "NOTICE")
    
    target_uids = []
    if alert_create.target_users and alert_create.target_users.strip():
        for uid_s in alert_create.target_users.split(","):
            if uid_s.strip().isdigit():
                target_uids.append(int(uid_s.strip()))

    # 🔔 Web Push 발송 여부 결정 우선순위:
    # 1순위: /v1/admin/alerts 생성 요청에서 명시적으로 전달한 send_web_push (True/False 절대 존중)
    # 2순위: 미지정(None) 시 alerts 정책 기본값(default_send_web_push) 적용
    # 3순위: 여전히 False이고 L3 이상 지시/긴급공지인 경우에만 pushs/config 전역 기본값(alert_instruction) 폴백
    if alert_create.send_web_push is not None:
        send_push_flag = bool(alert_create.send_web_push)
    else:
        send_push_flag = bool(alert_cfg["default_send_web_push"])
        if not send_push_flag and db_alert.level >= 3 and cat in ("INSTRUCTION", "URGENT_NOTICE"):
            try:
                from domain.push.push_service import is_push_domain_enabled
                if is_push_domain_enabled(db, "alert_instruction"):
                    send_push_flag = True
            except Exception:
                pass

    save_to_inbox = (
        bool(alert_create.save_to_inbox)
        if alert_create.save_to_inbox is not None
        else bool(alert_cfg["default_save_to_inbox"])
    )
    inbox_title = format_alert_inbox_title(alert_create.message, cat, alert_cfg)
    if save_to_inbox:
        from core.notify import safe_notify
        safe_notify(
            db=db,
            category=cat,
            title=inbox_title,
            message=alert_create.message,
            sender=user,
            target_user_ids=target_uids if target_uids else None,
            target_groups=[alert_create.target_group] if alert_create.target_group else None,
            level=db_alert.level,
            link=alert_create.redirect_url,
            background_tasks=background_tasks,
            extra_payload={
                "alert_id": db_alert.id,
                "target_group": alert_create.target_group,
                "send_web_push": send_push_flag
            }
        )
    elif send_push_flag:
        # 알림함 미기록("팝업만")이라도 사용자가 Web Push를 명시적으로 켠 경우 WEB_PUSH 큐에 예약
        try:
            from core.notify import resolve_target_user_ids
            from domain.push.push_service import enqueue_web_push

            resolved_uids = resolve_target_user_ids(
                db,
                target_user_ids=target_uids if target_uids else None,
                target_groups=[alert_create.target_group] if alert_create.target_group else None,
            )
            push_url = alert_create.redirect_url or "/"
            push_priority = 1 if (alert_create.level or 1) >= 4 else 2
            if resolved_uids:
                enqueue_web_push(
                    mode="users",
                    payload={
                        "user_ids": list(resolved_uids),
                        "title": inbox_title,
                        "body": alert_create.message,
                        "url": push_url,
                    },
                    db=db,
                    priority=push_priority,
                )
            elif not target_uids and not alert_create.target_group:
                enqueue_web_push(
                    mode="all",
                    payload={
                        "title": inbox_title,
                        "body": alert_create.message,
                        "url": push_url,
                    },
                    db=db,
                    priority=push_priority,
                )
        except Exception:
            pass

    # 🔔 실시간 웹소켓 갱신 신호 브로드캐스트 (기존 레거시 팝업/토스트 화면 동기화)
    background_tasks.add_task(manager.broadcast, {"type": "new_alert"})

    # 📜 [보안 감사로그]: 새 알림/지시사항 생성 기록
    safe_log_audit(
        db=db,
        app_id="alerts",
        log_type="CHANGE",
        severity="INFO" if db_alert.level < 4 else "WARN",
        action="ALERT_CREATED",
        title=f"관리자({user.username})에 의한 새 공지·지시 발행 (#{db_alert.id})",
        user=user,
        resource_type="alert",
        resource_id=str(db_alert.id),
        message=f"[{db_alert.category}] 레벨 {db_alert.level}, 대상그룹: {db_alert.target_group or '전사'} - {db_alert.message[:40]}",
        metadata={"alert_id": db_alert.id, "level": db_alert.level, "category": db_alert.category, "target_group": db_alert.target_group}
    )

    return db_alert


def delete_alert(db: Session, db_alert: Alert, admin_user: Optional[User] = None):
    """
    알림 삭제 (감사로그 연동)
    """
    alert_id = db_alert.id
    msg_snippet = db_alert.message[:30] if db_alert.message else ""
    cat = db_alert.category or "NOTICE"

    db.delete(db_alert)
    db.commit()

    if admin_user:
        safe_log_audit(
            db=db,
            app_id="alerts",
            log_type="SECURITY",
            severity="WARN",
            action="ALERT_DELETED",
            title=f"관리자({admin_user.username})에 의한 알림 #{alert_id} 삭제",
            user=admin_user,
            resource_type="alert",
            resource_id=str(alert_id),
            message=f"삭제된 공지/지시: [{cat}] {msg_snippet}",
            metadata={"alert_id": alert_id, "category": cat}
        )


def get_alert(db: Session, alert_id: int) -> Optional[Alert]:
    """
    특정 알림 단건 조회
    """
    return db.query(Alert).filter(Alert.id == alert_id).first()


async def toggle_alert(db: Session, db_alert: Alert, admin_user: Optional[User] = None) -> Alert:
    """
    알림 활성/비활성 상태 전환 (감사로그 연동)
    - 상태 변경 후 실시간 웹소켓으로 클라이언트 화면 동기화
    """
    old_status = db_alert.is_active
    db_alert.is_active = not db_alert.is_active
    db.commit()
    db.refresh(db_alert)

    if admin_user:
        safe_log_audit(
            db=db,
            app_id="alerts",
            log_type="CHANGE",
            severity="INFO",
            action="ALERT_TOGGLED",
            title=f"관리자({admin_user.username})에 의한 알림 #{db_alert.id} 활성상태 변경 ({old_status} -> {db_alert.is_active})",
            user=admin_user,
            resource_type="alert",
            resource_id=str(db_alert.id),
            message=f"알림 #{db_alert.id} 상태: {'활성화됨' if db_alert.is_active else '비활성화됨'}",
            metadata={"alert_id": db_alert.id, "is_active": db_alert.is_active}
        )

    # 활성 상태가 변경되었으므로 클라이언트에 즉시 갱신 신호 발송
    try:
        await manager.broadcast({"type": "new_alert"})
    except Exception as e:
        print(f"WebSocket broadcast error: {e}")

    return db_alert


def update_alert(db: Session, db_alert: Alert, alert_update: AlertUpdate, admin_user: Optional[User] = None) -> Alert:
    """
    알림 수정 (감사로그 연동)
    """
    diff_payload = []
    update_data = alert_update.model_dump(exclude_unset=True)
    send_web_push = bool(update_data.pop("send_web_push", False))
    for key, value in update_data.items():
        old_val = getattr(db_alert, key, None)
        if str(old_val) != str(value):
            diff_payload.append({"field": key, "from": str(old_val), "to": str(value)})
            setattr(db_alert, key, value)
    db.commit()
    db.refresh(db_alert)

    if send_web_push:
        try:
            from core.notify import resolve_target_user_ids
            from domain.alert.alert_service import format_alert_inbox_title, get_alert_settings
            from domain.push.push_service import enqueue_web_push

            alert_settings = get_alert_settings(db)
            push_title = format_alert_inbox_title(
                db_alert.message,
                db_alert.category or "NOTICE",
                alert_settings,
            )
            target_uids = []
            if db_alert.target_users:
                for tok in str(db_alert.target_users).split(","):
                    tok = tok.strip()
                    if tok.isdigit():
                        target_uids.append(int(tok))

            resolved_uids = resolve_target_user_ids(
                db,
                target_user_ids=target_uids if target_uids else None,
                target_groups=[db_alert.target_group] if db_alert.target_group else None,
            )
            push_url = db_alert.redirect_url or "/"
            push_priority = 1 if (db_alert.level or 1) >= 4 else 2
            if resolved_uids:
                enqueue_web_push(
                    mode="users",
                    payload={
                        "user_ids": list(resolved_uids),
                        "title": push_title,
                        "body": db_alert.message,
                        "url": push_url,
                    },
                    db=db,
                    priority=push_priority,
                )
            elif not target_uids and not db_alert.target_group:
                enqueue_web_push(
                    mode="all",
                    payload={
                        "title": push_title,
                        "body": db_alert.message,
                        "url": push_url,
                    },
                    db=db,
                    priority=push_priority,
                )
        except Exception:
            pass

    if (diff_payload or send_web_push) and admin_user:
        safe_log_audit(
            db=db,
            app_id="alerts",
            log_type="CHANGE",
            severity="INFO",
            action="ALERT_UPDATED",
            title=f"관리자({admin_user.username})에 의한 알림 #{db_alert.id} 내용 수정",
            user=admin_user,
            resource_type="alert",
            resource_id=str(db_alert.id),
            message=(
                f"알림 #{db_alert.id}의 {len(diff_payload)}개 필드가 수정되었습니다."
                + (" (웹 푸시 재발송 큐 등록)" if send_web_push else "")
            ),
            diff_payload=diff_payload,
            metadata={
                "alert_id": db_alert.id,
                "changes": [d["field"] for d in diff_payload],
                "send_web_push": send_web_push,
            },
        )

    return db_alert


def get_alert_acknowledgements(db: Session, alert_id: int) -> dict:
    """
    [지시사항/공지 양방향 수신 확인 현황 집계 (방안 B 1:N 수신 확인 모델 연동)]
    특정 Alert ID와 연결된 MiniappItem 및 MiniappRead 서명을 조회하여 수신 확인 통계를 산출합니다.
    - 전사 공지(receiver_id IS NULL): MiniappRead 확인 서명 기록을 바탕으로 전체 사원 대비 확인/미확인 집계
    - 그룹/개인 공지(receiver_id IS NOT NULL): 개별 할당된 MiniappItem의 status를 기반으로 집계
    """
    from models.miniapp import MiniappItem, MiniappRead
    from models.alert import Alert

    db_alert = db.query(Alert).filter(Alert.id == alert_id).first()

    # extra_payload에 alert_id가 저장된 미니앱 아이템 조회
    all_items = db.query(MiniappItem).all()
    alert_items = [
        item for item in all_items
        if (item.extra_payload or {}).get("alert_id") == alert_id
    ]

    confirmed_users = []
    pending_users = []

    # 1. 전사 공지(receiver_id is None)가 포함된 경우 (방안 B: MiniappRead 집계)
    broadcast_item = next((item for item in alert_items if item.receiver_id is None), None)

    if broadcast_item:
        # 전사 활성 사원 목록 조회
        all_users = db.query(User).filter(User.is_active == True).order_by(User.id.asc()).all()
        if not all_users:
            all_users = db.query(User).order_by(User.id.asc()).all()

        # MiniappRead 서명 목록 조회
        reads = db.query(MiniappRead).filter(
            MiniappRead.item_id == broadcast_item.id,
            MiniappRead.status.in_(["CONFIRMED", "COMPLETED", "READ"])
        ).all()
        reads_by_user = {r.user_id: r for r in reads}

        for u in all_users:
            read_rec = reads_by_user.get(u.id)
            u_info = {
                "user_id": u.id,
                "username": getattr(u, "username", f"user_{u.id}"),
                "real_name": getattr(u, "real_name", None) or getattr(u, "username", "사원"),
                "phone": getattr(u, "phone", None),
                "status": read_rec.status if read_rec else "PENDING",
                "confirmed_at": read_rec.confirmed_at.isoformat() if read_rec and read_rec.confirmed_at else None
            }
            if read_rec:
                confirmed_users.append(u_info)
            else:
                pending_users.append(u_info)

        total_count = len(all_users)

    # 2. 그룹 또는 특정 개인 지정 공지인 경우 (개별 MiniappItem 집계)
    else:
        total_count = len(alert_items)
        receiver_ids = [item.receiver_id for item in alert_items if item.receiver_id is not None]
        users_by_id = {}
        if receiver_ids:
            users = db.query(User).filter(User.id.in_(receiver_ids)).all()
            users_by_id = {u.id: u for u in users}

        for item in alert_items:
            u = users_by_id.get(item.receiver_id)
            u_info = {
                "user_id": item.receiver_id,
                "username": getattr(u, "username", f"user_{item.receiver_id}") if u else f"user_{item.receiver_id}",
                "real_name": (getattr(u, "real_name", None) or getattr(u, "username", "사원")) if u else "사원",
                "phone": getattr(u, "phone", None) if u else None,
                "status": item.status,
                "confirmed_at": (item.extra_payload or {}).get("confirmed_at")
            }

            if item.status in ("CONFIRMED", "COMPLETED", "READ"):
                confirmed_users.append(u_info)
            else:
                pending_users.append(u_info)

    confirmed_count = len(confirmed_users)
    pending_count = len(pending_users)
    confirm_rate = round((confirmed_count / total_count * 100), 1) if total_count > 0 else 0.0

    return {
        "alert_id": alert_id,
        "total_count": total_count,
        "confirmed_count": confirmed_count,
        "pending_count": pending_count,
        "confirm_rate": confirm_rate,
        "confirmed_users": confirmed_users,
        "pending_users": pending_users
    }

