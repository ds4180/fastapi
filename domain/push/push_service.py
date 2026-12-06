from sqlalchemy.orm import Session, joinedload
from models import PushSubscription, User, UserProfile
from . import schemas
from pywebpush import webpush, WebPushException
from typing import Iterable, Optional, Callable, Any
import json
import os
import threading
import logging
from database import SessionLocal

logger = logging.getLogger("push_service")

VAPID_PRIVATE_KEY = os.getenv("VAPID_PRIVATE_KEY", "4pEtY2AYOArlBnYTWlv8-w8pRS21VhiQCZHD2rwUH74")
VAPID_CLAIMS = {"sub": os.getenv("VAPID_SUBJECT", "mailto:admin@jeju.live")}
WEBPUSH_TIMEOUT_SEC = int(os.getenv("WEBPUSH_TIMEOUT_SEC", "10"))


def get_subscription_by_endpoint(db: Session, endpoint: str):
    return db.query(PushSubscription).filter(PushSubscription.endpoint == endpoint).first()


def get_all_subscriptions(db: Session):
    return db.query(PushSubscription).all()


def save_subscription(db: Session, subscription_data: schemas.PushSubscriptionCreate, user_id: int):
    existing_sub = get_subscription_by_endpoint(db, subscription_data.endpoint)

    if existing_sub:
        # ⚡ [자원 최적화] 기존 DB 레코드와 소유자(user_id) 및 암호화 키가 완전히 동일하면 불필요한 DB Write(commit)를 생략합니다.
        if (
            existing_sub.user_id == user_id
            and existing_sub.p256dh == subscription_data.keys.p256dh
            and existing_sub.auth == subscription_data.keys.auth
        ):
            return existing_sub

        # 공용 기기에서 다른 사원이 로그인했거나 키가 갱신된 경우에만 Upsert Commit 수행
        existing_sub.user_id = user_id
        existing_sub.p256dh = subscription_data.keys.p256dh
        existing_sub.auth = subscription_data.keys.auth
        db.commit()
        db.refresh(existing_sub)
        return existing_sub

    new_sub = PushSubscription(
        user_id=user_id,
        endpoint=subscription_data.endpoint,
        p256dh=subscription_data.keys.p256dh,
        auth=subscription_data.keys.auth,
    )
    db.add(new_sub)
    db.commit()
    db.refresh(new_sub)
    return new_sub


def delete_subscription_by_endpoint(db: Session, endpoint: str) -> int:
    """
    로그아웃 시 해당 기기 브라우저의 푸시 엔드포인트를 DB 발송 명단에서 즉시 제거합니다.
    """
    deleted = (
        db.query(PushSubscription)
        .filter(PushSubscription.endpoint == endpoint)
        .delete(synchronize_session=False)
    )
    db.commit()
    return deleted


def _build_push_payload(title: str, body: str, url: str = "/") -> str:
    return json.dumps({
        "title": title,
        "body": body,
        "url": url,
        "icon": "/favicon.png",
        "badge": "/favicon.png",
    }, ensure_ascii=False)


def _classify_delivery_status(total: int, sent: int, failed: int) -> str:
    if total <= 0:
        return "NO_TARGETS"
    if failed <= 0:
        return "ALL_SENT"
    if sent > 0:
        return "PARTIAL_FAILED"
    return "ALL_FAILED"


def _dispatch_push(db: Session, subscriptions: list, title: str, body: str, url: str = "/") -> dict:
    """
    [공통 Web Push 발송 및 만료 구독(404/410) 자동 정리기]
    - 개별 기기 실패 사유(status_code, error)와 재발송 대상(failed_sub_ids)을 구조화해
      SystemTask.result에 기록하여 /v1/admin/pushs에서 원인과 재발송을 통합 관제할 수 있게 합니다.
    """
    if not subscriptions:
        return {
            "total": 0,
            "sent": 0,
            "failed": 0,
            "cleaned": 0,
            "delivery_status": "NO_TARGETS",
            "failed_sub_ids": [],
            "failed_details": [],
            "status_summary": {},
        }

    payload = _build_push_payload(title, body, url)
    sent = 0
    failed = 0
    expired_ids: list[int] = []
    failed_sub_ids: list[int] = []
    failed_details: list[dict[str, Any]] = []
    status_summary: dict[str, int] = {}

    for sub in subscriptions:
        sub_id = getattr(sub, "id", None)
        user_id = getattr(sub, "user_id", None)
        try:
            webpush(
                subscription_info={
                    "endpoint": sub.endpoint,
                    "keys": {"p256dh": sub.p256dh, "auth": sub.auth},
                },
                data=payload,
                vapid_private_key=VAPID_PRIVATE_KEY,
                vapid_claims=VAPID_CLAIMS,
                timeout=WEBPUSH_TIMEOUT_SEC,
            )
            sent += 1
        except WebPushException as e:
            failed += 1
            status_code = getattr(getattr(e, "response", None), "status_code", None)
            code_key = str(status_code) if status_code is not None else "webpush_error"
            status_summary[code_key] = status_summary.get(code_key, 0) + 1

            is_expired = status_code in (404, 410) and sub_id is not None
            if is_expired:
                expired_ids.append(sub_id)
            else:
                if sub_id is not None:
                    failed_sub_ids.append(sub_id)
                logger.warning(f"WebPush 실패 ({sub.endpoint}): {e}")

            if len(failed_details) < 20:
                failed_details.append(
                    {
                        "sub_id": sub_id,
                        "user_id": user_id,
                        "status_code": status_code,
                        "cleaned": is_expired,
                        "error": str(e)[:180],
                    }
                )
        except Exception as e:
            failed += 1
            status_summary["exception"] = status_summary.get("exception", 0) + 1
            if sub_id is not None:
                failed_sub_ids.append(sub_id)
            logger.warning(f"Push 예외 ({sub.endpoint}): {e}")
            if len(failed_details) < 20:
                failed_details.append(
                    {
                        "sub_id": sub_id,
                        "user_id": user_id,
                        "status_code": None,
                        "cleaned": False,
                        "error": str(e)[:180],
                    }
                )

    cleaned = 0
    if expired_ids:
        try:
            cleaned = (
                db.query(PushSubscription)
                .filter(PushSubscription.id.in_(expired_ids))
                .delete(synchronize_session=False)
            )
            db.commit()
            logger.info(f"🧹 [PushService] 만료된 구독 {cleaned}건 자동 정리 완료")
        except Exception as e:
            db.rollback()
            logger.warning(f"만료 구독 정리 실패: {e}")

    total = len(subscriptions)
    return {
        "total": total,
        "sent": sent,
        "failed": failed,
        "cleaned": cleaned,
        "delivery_status": _classify_delivery_status(total, sent, failed),
        "failed_sub_ids": failed_sub_ids,
        "failed_details": failed_details,
        "status_summary": status_summary,
    }


def enqueue_web_push(
    mode: str,
    payload: dict,
    db: Session = None,
    priority: int = 2,
) -> Optional[int]:
    """
    [SystemTask 큐 기반 웹 푸시 예약]
    - 데몬 스레드 무제한 생성 대신 DB 비동기 작업 큐(WEB_PUSH)에 적재하여
      워커가 우선순위(기본 2)에 따라 순차 발송·실패 재시도·이력 관제를 수행합니다.
    """
    from domain.system.task_service import enqueue_task

    task_payload = {"mode": mode, **(payload or {})}
    if db is not None:
        task = enqueue_task(
            db,
            task_type="WEB_PUSH",
            payload=task_payload,
            priority=priority,
            tags=["web_push", mode],
        )
        db.commit()
        return getattr(task, "id", None)

    own_db = SessionLocal()
    try:
        task = enqueue_task(
            own_db,
            task_type="WEB_PUSH",
            payload=task_payload,
            priority=priority,
            tags=["web_push", mode],
        )
        own_db.commit()
        return getattr(task, "id", None)
    finally:
        own_db.close()


def execute_web_push_task(payload: dict, db: Session) -> dict:
    """[task_worker 전용] WEB_PUSH 태스크 페이로드를 해석하여 실제 Web Push를 순차 발송합니다."""
    mode = (payload or {}).get("mode", "all")
    title = payload.get("title") or "알림"
    body = payload.get("body") or ""
    url = payload.get("url") or "/"

    if mode == "all":
        return send_push_to_all(title=title, body=body, url=url, db=db)
    if mode == "subscriptions":
        return send_push_to_subscriptions(
            subscription_ids=[int(sid) for sid in (payload.get("subscription_ids") or [])],
            title=title,
            body=body,
            url=url,
            db=db,
        )
    if mode == "user":
        return send_push_to_user(
            user_id=int(payload["user_id"]),
            title=title,
            body=body,
            url=url,
            db=db,
        )
    if mode == "users":
        return send_push_to_users(
            user_ids=[int(uid) for uid in (payload.get("user_ids") or [])],
            title=title,
            body=body,
            url=url,
            db=db,
        )
    if mode == "rank":
        return send_push_to_rank(
            min_rank=int(payload.get("min_rank", 1)),
            title=title,
            body=body,
            url=url,
            exclude_user_id=payload.get("exclude_user_id"),
            db=db,
        )
    if mode == "groups":
        return send_push_to_groups(
            groups=list(payload.get("groups") or []),
            title=title,
            body=body,
            url=url,
            exclude_user_id=payload.get("exclude_user_id"),
            db=db,
        )
    if mode == "app_users":
        return send_push_to_app_users(
            app_id=str(payload["app_id"]),
            title=title,
            body=body,
            url=url,
            action=payload.get("action", "read"),
            exclude_user_id=payload.get("exclude_user_id"),
            db=db,
        )
    if mode == "board_readers":
        return send_push_to_board_readers(
            board_id=int(payload["board_id"]),
            title=title,
            body=body,
            url=url,
            exclude_user_id=payload.get("exclude_user_id"),
            db=db,
        )
    raise ValueError(f"지원하지 않는 WEB_PUSH 모드입니다: {mode}")


_FN_TO_PUSH_MODE = {
    "send_push_to_all": "all",
    "send_push_to_subscriptions": "subscriptions",
    "send_push_to_user": "user",
    "send_push_to_users": "users",
    "send_push_to_rank": "rank",
    "send_push_to_groups": "groups",
    "send_push_to_app_users": "app_users",
    "send_push_to_board_readers": "board_readers",
}


def dispatch_push_async(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
    """
    [v3.8 큐 기반 비동기 푸시 디스패처]
    - 표준 send_push_to_* 함수 호출을 자동으로 SystemTask('WEB_PUSH') 큐에 적재하여
      워커가 순차 발송·재시도·이력 관제를 수행하도록 전환합니다.
    - 커스텀 함수이거나 큐 적재 예외 시에만 기존 데몬 스레드로 안전 폴백합니다.
    """
    mode = _FN_TO_PUSH_MODE.get(getattr(fn, "__name__", ""))
    if mode:
        try:
            import inspect

            bound = inspect.signature(fn).bind_partial(*args, **kwargs)
            bound.apply_defaults()
            raw_args = dict(bound.arguments)
            passed_db = raw_args.pop("db", None)
            # JSON 직렬화 안전 정규화 (set/tuple -> list)
            clean_payload = {
                k: (list(v) if isinstance(v, (set, tuple)) else v)
                for k, v in raw_args.items()
            }
            enqueue_web_push(mode=mode, payload=clean_payload, db=passed_db)
            return
        except Exception as e:
            logger.warning(f"WEB_PUSH 태스크 큐 적재 실패, 데몬 스레드 폴백: {e}")

    def _runner():
        try:
            fn(*args, **kwargs)
        except Exception as e:
            logger.warning(f"비동기 푸시 발송 오류: {e}")

    threading.Thread(target=_runner, daemon=True).start()


def send_to_all_subscribers(db: Session):
    all_subscriptions = get_all_subscriptions(db)
    return _dispatch_push(
        db,
        all_subscriptions,
        "새로운 알림!",
        "모든 구독자에게 보내는 테스트 메시지입니다.",
        "/",
    )


def send_push_to_all(title: str, body: str, url: str = "/", db: Session = None):
    """
    [v2.2] 모든 구독자에게 정규화된 JSON 푸시 발송 (만료 구독 자동 정리 포함)
    """
    own_session = False
    if db is None:
        db = SessionLocal()
        own_session = True

    try:
        subscriptions = db.query(PushSubscription).all()
        return _dispatch_push(db, subscriptions, title, body, url)
    finally:
        if own_session:
            db.close()


def send_push_to_subscriptions(
    subscription_ids: Iterable[int],
    title: str,
    body: str,
    url: str = "/",
    db: Session = None,
):
    """
    [특정 구독 기기 ID 목록 타겟 Web Push 발송 (실패 기기 재발송 / 단건 테스트용)]
    """
    ids = [int(sid) for sid in set(subscription_ids) if sid is not None]
    if not ids:
        return _dispatch_push(db, [], title, body, url)

    own_session = False
    if db is None:
        db = SessionLocal()
        own_session = True

    try:
        subscriptions = db.query(PushSubscription).filter(PushSubscription.id.in_(ids)).all()
        return _dispatch_push(db, subscriptions, title, body, url)
    finally:
        if own_session:
            db.close()


def send_push_to_user(user_id: int, title: str, body: str, url: str = "/", db: Session = None):
    """
    [특정 사용자 타겟 Web Push 발송]
    """
    own_session = False
    if db is None:
        db = SessionLocal()
        own_session = True

    try:
        subscriptions = db.query(PushSubscription).filter(PushSubscription.user_id == user_id).all()
        if not subscriptions:
            return {"sent": 0, "failed": 0, "cleaned": 0, "reason": "no_subscriptions"}
        return _dispatch_push(db, subscriptions, title, body, url)
    finally:
        if own_session:
            db.close()


def send_push_to_users(
    user_ids: Iterable[int],
    title: str,
    body: str,
    url: str = "/",
    db: Session = None,
):
    """
    [다중 사용자 타겟 Web Push 일괄 발송]
    """
    ids = [int(uid) for uid in set(user_ids) if uid is not None]
    if not ids:
        return {"sent": 0, "failed": 0, "cleaned": 0}

    own_session = False
    if db is None:
        db = SessionLocal()
        own_session = True

    try:
        subscriptions = db.query(PushSubscription).filter(PushSubscription.user_id.in_(ids)).all()
        return _dispatch_push(db, subscriptions, title, body, url)
    finally:
        if own_session:
            db.close()


def send_push_to_rank(
    min_rank: int,
    title: str,
    body: str,
    url: str = "/",
    exclude_user_id: Optional[int] = None,
    db: Session = None,
):
    """
    [최소 랭크 기준 타겟 Web Push 발송]
    """
    own_session = False
    if db is None:
        db = SessionLocal()
        own_session = True

    try:
        q = (
            db.query(PushSubscription)
            .join(User, PushSubscription.user_id == User.id)
            .join(UserProfile, User.id == UserProfile.user_id)
            .filter(UserProfile.is_active == True, UserProfile.rank_level >= int(min_rank))
        )
        if exclude_user_id is not None:
            q = q.filter(PushSubscription.user_id != int(exclude_user_id))
        subscriptions = q.all()
        return _dispatch_push(db, subscriptions, title, body, url)
    finally:
        if own_session:
            db.close()


def is_push_option_enabled(options: Any, key: str, default: bool = False) -> bool:
    """
    [공용 옵션 플래그 판독기]
    BoardConfig.options / AppRegistry.config_schema 등의 JSON 옵션에서
    단순 bool 또는 { "value": bool } 형태를 일관되게 판별합니다.
    """
    if not isinstance(options, dict) or key not in options:
        return default
    raw = options.get(key)
    if isinstance(raw, dict):
        return bool(raw.get("value", default))
    return bool(raw)


def _filter_allowed_subscriptions(
    db: Session,
    predicate: Callable[[User], bool],
    exclude_user_id: Optional[int] = None,
) -> list:
    """활성 사용자 중 predicate(user)를 만족하는 구독 목록만 필터링합니다."""
    q = db.query(PushSubscription)
    if exclude_user_id is not None:
        q = q.filter(PushSubscription.user_id != int(exclude_user_id))
    subs = q.all()
    if not subs:
        return []

    user_ids = {s.user_id for s in subs if s.user_id is not None}
    if not user_ids:
        return []

    users = (
        db.query(User)
        .options(joinedload(User.profile))
        .filter(User.id.in_(user_ids))
        .all()
    )
    allowed_user_ids = {
        u.id
        for u in users
        if (u.profile is None or u.profile.is_active is not False) and predicate(u)
    }
    return [s for s in subs if s.user_id in allowed_user_ids]


def send_push_to_groups(
    groups: Iterable[str],
    title: str,
    body: str,
    url: str = "/",
    exclude_user_id: Optional[int] = None,
    db: Session = None,
):
    """
    [특정 그룹(주그룹/부그룹) 소속 구독자 대상 Web Push 발송]
    """
    from core.permission import get_user_groups

    target_groups = {str(g) for g in groups if g}
    if not target_groups:
        return _dispatch_push(db, [], title, body, url)

    own_session = False
    if db is None:
        db = SessionLocal()
        own_session = True

    try:
        target_subs = _filter_allowed_subscriptions(
            db,
            lambda u: bool(get_user_groups(u) & target_groups),
            exclude_user_id=exclude_user_id,
        )
        return _dispatch_push(db, target_subs, title, body, url)
    finally:
        if own_session:
            db.close()


def send_push_to_app_users(
    app_id: str,
    title: str,
    body: str,
    url: str = "/",
    action: str = "read",
    exclude_user_id: Optional[int] = None,
    db: Session = None,
):
    """
    [AppRegistry 4단계 권한(can_access_app) 충족 구독자 대상 범용 푸시 발송]
    - 배차, 휴무, 블랙박스 등 어떤 도메인 앱에서도 app_id만 넘겨 권한자에게 즉시 발송할 수 있습니다.
    """
    from models import AppRegistry
    from core.permission import can_access_app

    own_session = False
    if db is None:
        db = SessionLocal()
        own_session = True

    try:
        app_obj = db.query(AppRegistry).filter(AppRegistry.app_id == app_id).first()
        if not app_obj:
            return _dispatch_push(db, [], title, body, url)

        target_subs = _filter_allowed_subscriptions(
            db,
            lambda u: can_access_app(user=u, app_obj=app_obj, action=action),
            exclude_user_id=exclude_user_id,
        )
        return _dispatch_push(db, target_subs, title, body, url)
    finally:
        if own_session:
            db.close()


def send_push_to_board_readers(
    board_id: int,
    title: str,
    body: str,
    url: str = "/",
    exclude_user_id: Optional[int] = None,
    db: Session = None,
):
    """
    [게시판 4단계 열람 권한(can_access_board) 충족 구독자 대상 비동기 푸시 발송]
    """
    from models import BoardConfig
    from core.permission import can_access_board

    own_session = False
    if db is None:
        db = SessionLocal()
        own_session = True

    try:
        board = db.query(BoardConfig).filter(BoardConfig.id == board_id).first()
        if not board:
            return _dispatch_push(db, [], title, body, url)

        target_subs = _filter_allowed_subscriptions(
            db,
            lambda u: can_access_board(u, board, action="read"),
            exclude_user_id=exclude_user_id,
        )
        return _dispatch_push(db, target_subs, title, body, url)
    finally:
        if own_session:
            db.close()


PUSH_DOMAIN_OPTIONS_KEY = "PUSH_DOMAIN_OPTIONS"
DEFAULT_PUSH_DOMAIN_OPTIONS = {
    "dispatch_confirmed": True,
    "dayoff_request": True,
    "dayoff_result": True,
    "blackbox_request": True,
    "alert_instruction": True,
    "survey_request": True,
}


def get_push_domain_options(db: Session) -> dict:
    """
    [도메인별 Web Push 발송 옵션 조회]
    SystemConfig('PUSH_DOMAIN_OPTIONS')를 읽어 기본값과 병합해 반환합니다.
    """
    from models import SystemConfig

    merged = dict(DEFAULT_PUSH_DOMAIN_OPTIONS)
    row = db.query(SystemConfig).filter(SystemConfig.key == PUSH_DOMAIN_OPTIONS_KEY).first()
    if row and isinstance(row.value, dict):
        for k in DEFAULT_PUSH_DOMAIN_OPTIONS:
            if k in row.value:
                merged[k] = bool(row.value[k])
    return merged


def update_push_domain_options(db: Session, options: dict) -> dict:
    """
    [도메인별 Web Push 발송 옵션 저장]
    허용된 키만 정규화하여 SystemConfig('PUSH_DOMAIN_OPTIONS')에 저장합니다.
    """
    from models import SystemConfig

    merged = get_push_domain_options(db)
    if isinstance(options, dict):
        for k in DEFAULT_PUSH_DOMAIN_OPTIONS:
            if k in options:
                merged[k] = bool(options[k])

    row = db.query(SystemConfig).filter(SystemConfig.key == PUSH_DOMAIN_OPTIONS_KEY).first()
    if row:
        row.value = merged
    else:
        db.add(
            SystemConfig(
                key=PUSH_DOMAIN_OPTIONS_KEY,
                value=merged,
                description="도메인별 Web Push 자동 발송 ON/OFF 설정",
            )
        )
    db.commit()
    return merged


def is_push_domain_enabled(db: Session, key: str) -> bool:
    """특정 도메인 푸시 옵션의 활성화 여부를 반환합니다."""
    return bool(get_push_domain_options(db).get(key, False))
