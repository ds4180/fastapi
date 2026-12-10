from sqlalchemy.orm import Session, joinedload
from models import PushSubscription, User, UserProfile
from . import schemas
from pywebpush import webpush, WebPushException
from typing import Iterable, Optional, Callable, Any
import json
import os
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
    [큐 기반 비동기 푸시 디스패처 (WEB_PUSH 단일화)]
    - 모든 표준 send_push_to_* 호출을 SystemTask('WEB_PUSH') 큐에 적재하여
      워커가 순차 발송·재시도·이력 관제를 수행하도록 강제합니다. (데몬 스레드 폴백 제거)
    """
    mode = _FN_TO_PUSH_MODE.get(getattr(fn, "__name__", ""))
    if not mode:
        raise ValueError(f"WEB_PUSH 큐로 지원하지 않는 푸시 함수입니다: {getattr(fn, '__name__', fn)}")

    import inspect

    bound = inspect.signature(fn).bind_partial(*args, **kwargs)
    bound.apply_defaults()
    raw_args = dict(bound.arguments)
    passed_db = raw_args.pop("db", None)
    clean_payload = {
        k: (list(v) if isinstance(v, (set, tuple)) else v)
        for k, v in raw_args.items()
    }
    enqueue_web_push(mode=mode, payload=clean_payload, db=passed_db)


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


from domain.push.push_targeting_service import (  # noqa: E402,F401
    DEFAULT_PUSH_DOMAIN_OPTIONS,
    PUSH_DOMAIN_OPTIONS_KEY,
    _filter_allowed_subscriptions,
    get_push_domain_options,
    is_push_domain_enabled,
    is_push_option_enabled,
    send_push_to_app_users,
    send_push_to_board_readers,
    send_push_to_groups,
    update_push_domain_options,
)
