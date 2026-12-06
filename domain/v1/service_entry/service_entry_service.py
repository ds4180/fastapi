"""
============================================================================
[통합 서비스 앱·위젯 원장 비즈니스 레이어 (domain/v1/service_entry/service_entry_service.py)]
============================================================================
- 단일 `post_service_entry` 테이블 위에서 게시판(`host_type='post'`) 서비스앱과
  CMS 페이지(`host_type='page'`) 위젯의 모든 원장 CRUD 및 집계를 통합 처리합니다.
- 서비스별 검증·정규화·집계·감사로그 정책은 `handlers.py`(Strategy 레지스트리)에 위임합니다.
- 동시성 충돌(`IntegrityError`) 방어 및 서버측 설정(`ServiceApp.config` / 위젯 정책) 강제를 보장합니다.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.audit import safe_log_audit
from domain.v1.admin.service_service import enforce_post_service_permission, get_post_service_config
from domain.v1.service_entry.handlers import get_service_handler
from domain.v1.service_entry.service_entry_config import (
    MAX_ENTRY_KEY_LENGTH,
    SUPPORTED_PAGE_WIDGET_SERVICES,
    SUPPORTED_POST_SERVICE_IDS,
)
from models import Post, PostServiceEntry, User


def _normalize_service_id(service_id: str, allowed: set[str]) -> str:
    sid = (service_id or "").strip().lower()
    if sid not in allowed:
        raise HTTPException(status_code=400, detail=f"지원하지 않는 서비스 유형입니다: {sid}")
    return sid


def _get_active_post_or_404(db: Session, post_id: int) -> Post:
    post = db.query(Post).filter(Post.id == post_id, Post.is_deleted == False).first()
    if not post:
        raise HTTPException(status_code=404, detail="게시물을 찾을 수 없습니다.")
    return post


def _serialize_entry(entry: PostServiceEntry, user: Optional[User]) -> Dict[str, Any]:
    payload = entry.payload_json if isinstance(entry.payload_json, dict) else {}
    return {
        "id": entry.id,
        "user_id": entry.user_id,
        "username": user.username if user else "",
        "real_name": user.real_name if user else "",
        "display_name": (user.real_name or user.username) if user else f"User #{entry.user_id}",
        "value_str": entry.value_str,
        "value_num": entry.value_num,
        "payload": payload,
        "created_at": entry.created_at.isoformat() if entry.created_at else None,
        "updated_at": entry.updated_at.isoformat() if entry.updated_at else None,
    }


def _fetch_host_entries(
    db: Session,
    host_type: str,
    host_key: str,
    service_id: str,
    limit: Optional[int] = None,
) -> List[Dict[str, Any]]:
    q = (
        db.query(PostServiceEntry, User)
        .join(User, PostServiceEntry.user_id == User.id)
        .filter(
            PostServiceEntry.host_type == host_type,
            PostServiceEntry.host_key == host_key,
            PostServiceEntry.service_id == service_id,
        )
        .order_by(PostServiceEntry.updated_at.desc())
    )
    if limit is not None:
        q = q.limit(limit)
    rows = q.all()
    return [_serialize_entry(e, u) for e, u in rows]


def build_host_summary(
    db: Session,
    host_type: str,
    host_key: str,
    service_id: str,
    current_user: Optional[User],
    post_id: Optional[int] = None,
    host_obj: Any = None,
) -> Dict[str, Any]:
    handler = get_service_handler(service_id)
    entries = _fetch_host_entries(db, host_type, host_key, service_id)
    uid = current_user.id if current_user else None
    my_entry = next((x for x in entries if x["user_id"] == uid), None) if uid is not None else None

    base: Dict[str, Any] = {
        "service_id": service_id,
        "host_type": host_type,
        "entry_key": host_key,
        "total_count": len(entries),
        "my_entry": my_entry,
    }
    if post_id is not None:
        base["post_id"] = post_id

    extra = handler.build_summary(
        db=db,
        host_type=host_type,
        host_key=host_key,
        entries=entries,
        my_entry=my_entry,
        current_user=current_user,
        host_obj=host_obj,
    )
    base.update(extra)
    return base


def _upsert_or_delete_row(
    db: Session,
    host_type: str,
    host_key: str,
    service_id: str,
    current_user: User,
    action: str,
    value_str: Optional[str],
    value_num: Optional[int],
    payload: Dict[str, Any],
    now: datetime,
    post_id: Optional[int] = None,
    page_slug: Optional[str] = None,
) -> None:
    existing = (
        db.query(PostServiceEntry)
        .filter(
            PostServiceEntry.host_type == host_type,
            PostServiceEntry.host_key == host_key,
            PostServiceEntry.service_id == service_id,
            PostServiceEntry.user_id == current_user.id,
        )
        .first()
    )

    if action == "noop":
        return

    if action == "delete":
        if existing:
            db.delete(existing)
            db.commit()
        return

    if existing:
        existing.value_str = value_str
        existing.value_num = value_num
        existing.payload_json = payload
        if page_slug and not existing.page_slug:
            existing.page_slug = page_slug
        existing.updated_at = now
        db.commit()
        return

    new_row = PostServiceEntry(
        host_type=host_type,
        host_key=host_key,
        page_slug=page_slug,
        post_id=post_id,
        service_id=service_id,
        user_id=current_user.id,
        value_str=value_str,
        value_num=value_num,
        payload_json=payload,
        created_at=now,
        updated_at=now,
    )
    try:
        db.add(new_row)
        db.commit()
    except IntegrityError:
        # 동시 요청(더블 클릭 등) 충돌 시 기존 행 갱신으로 안전 복구
        db.rollback()
        retry = (
            db.query(PostServiceEntry)
            .filter(
                PostServiceEntry.host_type == host_type,
                PostServiceEntry.host_key == host_key,
                PostServiceEntry.service_id == service_id,
                PostServiceEntry.user_id == current_user.id,
            )
            .first()
        )
        if retry:
            retry.value_str = value_str
            retry.value_num = value_num
            retry.payload_json = payload
            retry.updated_at = now
            db.commit()


def _emit_audit_if_needed(
    db: Session,
    current_user: User,
    audit_event: Optional[Dict[str, Any]],
) -> None:
    if not audit_event:
        return
    safe_log_audit(
        db=db,
        app_id=audit_event["app_id"],
        log_type=audit_event.get("log_type", "CHANGE"),
        severity=audit_event.get("severity", "INFO"),
        action=audit_event["action"],
        title=audit_event["title"],
        user=current_user,
        resource_type=audit_event.get("resource_type"),
        resource_id=audit_event.get("resource_id"),
        message=audit_event.get("message"),
        metadata=audit_event.get("metadata"),
    )


# ============================================================================
# [게시글(post) 서비스 앱 API]
# ============================================================================

def get_service_entry_summary(
    db: Session,
    service_id: str,
    post_id: int,
    current_user: Optional[User],
) -> Dict[str, Any]:
    sid = _normalize_service_id(service_id, SUPPORTED_POST_SERVICE_IDS)
    post = _get_active_post_or_404(db, post_id)
    enforce_post_service_permission(db, post, current_user, sid, action="read")
    return build_host_summary(
        db=db,
        host_type="post",
        host_key=str(post_id),
        service_id=sid,
        current_user=current_user,
        post_id=post_id,
        host_obj=getattr(post, "board", None),
    )


def upsert_service_entry(
    db: Session,
    service_id: str,
    post_id: int,
    current_user: User,
    value_str: Optional[str] = None,
    value_num: Optional[int] = None,
    payload: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    sid = _normalize_service_id(service_id, SUPPORTED_POST_SERVICE_IDS)
    post = _get_active_post_or_404(db, post_id)
    enforce_post_service_permission(db, post, current_user, sid, action="write")

    handler = get_service_handler(sid)
    server_config = get_post_service_config(db, post, sid)
    host_key = str(post_id)
    now = datetime.now()
    clean_payload: Dict[str, Any] = dict(payload) if isinstance(payload, dict) else {}

    existing = (
        db.query(PostServiceEntry)
        .filter(
            PostServiceEntry.host_type == "post",
            PostServiceEntry.host_key == host_key,
            PostServiceEntry.service_id == sid,
            PostServiceEntry.user_id == current_user.id,
        )
        .first()
    )

    post_title = getattr(post, "title", None) or f"게시글 #{post_id}"
    result = handler.normalize_and_validate(
        db=db,
        host_type="post",
        host_key=host_key,
        current_user=current_user,
        existing=existing,
        value_str=value_str,
        value_num=value_num,
        payload=clean_payload,
        server_config=server_config,
        label_title=post_title,
        now=now,
    )

    _upsert_or_delete_row(
        db=db,
        host_type="post",
        host_key=host_key,
        service_id=sid,
        current_user=current_user,
        action=result.action,
        value_str=result.value_str,
        value_num=result.value_num,
        payload=result.payload,
        now=now,
        post_id=post_id,
    )
    _emit_audit_if_needed(db, current_user, result.audit_event)

    return build_host_summary(
        db=db,
        host_type="post",
        host_key=host_key,
        service_id=sid,
        current_user=current_user,
        post_id=post_id,
        host_obj=getattr(post, "board", None),
    )


def delete_service_entry(
    db: Session,
    service_id: str,
    post_id: int,
    current_user: User,
) -> Dict[str, Any]:
    sid = _normalize_service_id(service_id, SUPPORTED_POST_SERVICE_IDS)
    post = _get_active_post_or_404(db, post_id)
    enforce_post_service_permission(db, post, current_user, sid, action="write")

    host_key = str(post_id)
    _upsert_or_delete_row(
        db=db,
        host_type="post",
        host_key=host_key,
        service_id=sid,
        current_user=current_user,
        action="delete",
        value_str=None,
        value_num=None,
        payload={},
        now=datetime.now(),
        post_id=post_id,
    )
    return build_host_summary(
        db=db,
        host_type="post",
        host_key=host_key,
        service_id=sid,
        current_user=current_user,
        post_id=post_id,
        host_obj=getattr(post, "board", None),
    )


# ============================================================================
# [CMS 페이지 위젯(page) 통합 원장 API]
# ============================================================================

def get_page_service_summary(
    db: Session,
    service_id: str,
    entry_key: str,
    current_user: Optional[User],
    host_obj: Any = None,
) -> Dict[str, Any]:
    sid = _normalize_service_id(service_id, SUPPORTED_PAGE_WIDGET_SERVICES)
    safe_key = (entry_key or "").strip()[:MAX_ENTRY_KEY_LENGTH]
    if not safe_key:
        raise HTTPException(status_code=400, detail="유효한 위젯 식별 키가 필요합니다.")
    return build_host_summary(
        db=db,
        host_type="page",
        host_key=safe_key,
        service_id=sid,
        current_user=current_user,
        host_obj=host_obj,
    )


def upsert_page_service_entry(
    db: Session,
    service_id: str,
    entry_key: str,
    current_user: User,
    value_str: Optional[str] = None,
    value_num: Optional[int] = None,
    payload: Optional[Dict[str, Any]] = None,
    server_config: Optional[Dict[str, Any]] = None,
    label_title: Optional[str] = None,
    page_slug: Optional[str] = None,
    host_obj: Any = None,
) -> Dict[str, Any]:
    sid = _normalize_service_id(service_id, SUPPORTED_PAGE_WIDGET_SERVICES)
    safe_key = (entry_key or "").strip()[:MAX_ENTRY_KEY_LENGTH]
    if not safe_key:
        raise HTTPException(status_code=400, detail="유효한 위젯 식별 키가 필요합니다.")

    handler = get_service_handler(sid)
    now = datetime.now()
    clean_payload: Dict[str, Any] = dict(payload) if isinstance(payload, dict) else {}

    existing = (
        db.query(PostServiceEntry)
        .filter(
            PostServiceEntry.host_type == "page",
            PostServiceEntry.host_key == safe_key,
            PostServiceEntry.service_id == sid,
            PostServiceEntry.user_id == current_user.id,
        )
        .first()
    )

    resolved_title = (label_title or safe_key).strip()[:120]
    result = handler.normalize_and_validate(
        db=db,
        host_type="page",
        host_key=safe_key,
        current_user=current_user,
        existing=existing,
        value_str=value_str,
        value_num=value_num,
        payload=clean_payload,
        server_config=server_config or {},
        label_title=resolved_title,
        now=now,
    )

    _upsert_or_delete_row(
        db=db,
        host_type="page",
        host_key=safe_key,
        service_id=sid,
        current_user=current_user,
        action=result.action,
        value_str=result.value_str,
        value_num=result.value_num,
        payload=result.payload,
        now=now,
        page_slug=page_slug,
    )
    _emit_audit_if_needed(db, current_user, result.audit_event)

    return build_host_summary(
        db=db,
        host_type="page",
        host_key=safe_key,
        service_id=sid,
        current_user=current_user,
        host_obj=host_obj,
    )


def delete_page_service_entry(
    db: Session,
    service_id: str,
    entry_key: str,
    current_user: User,
    host_obj: Any = None,
) -> Dict[str, Any]:
    sid = _normalize_service_id(service_id, SUPPORTED_PAGE_WIDGET_SERVICES)
    safe_key = (entry_key or "").strip()[:MAX_ENTRY_KEY_LENGTH]
    if not safe_key:
        raise HTTPException(status_code=400, detail="유효한 위젯 식별 키가 필요합니다.")

    _upsert_or_delete_row(
        db=db,
        host_type="page",
        host_key=safe_key,
        service_id=sid,
        current_user=current_user,
        action="delete",
        value_str=None,
        value_num=None,
        payload={},
        now=datetime.now(),
    )
    return build_host_summary(
        db=db,
        host_type="page",
        host_key=safe_key,
        service_id=sid,
        current_user=current_user,
        host_obj=host_obj,
    )
