"""
============================================================================
[열람 확인 비즈니스 서비스 레이어 (domain/v1/read_receipt/read_receipt_service.py)]
============================================================================
"""

from datetime import datetime
from typing import Optional
from fastapi import HTTPException
from sqlalchemy.orm import Session

from models import Post, PostServiceEntry, User
from domain.v1.admin.service_service import enforce_post_service_permission
from domain.v1.service_entry.service_entry_config import get_eligible_target_users

SERVICE_ID = "read_receipt"


def _get_active_post_or_404(db: Session, post_id: int) -> Post:
    post = db.query(Post).filter(Post.id == post_id, Post.is_deleted == False).first()
    if not post:
        raise HTTPException(status_code=404, detail="게시물을 찾을 수 없습니다.")
    return post


def _build_read_summary(db: Session, post_id: int, user_id: Optional[int], board: Optional[object] = None) -> dict:
    reads = (
        db.query(PostServiceEntry, User)
        .join(User, PostServiceEntry.user_id == User.id)
        .filter(
            PostServiceEntry.host_type == "post",
            PostServiceEntry.host_key == str(post_id),
            PostServiceEntry.service_id == SERVICE_ID,
        )
        .order_by(PostServiceEntry.created_at.asc())
        .all()
    )

    read_user_ids = {r.user_id for r, _ in reads}
    readers = []
    for r, u in reads:
        payload = r.payload_json if isinstance(r.payload_json, dict) else {}
        readers.append(
            {
                "user_id": u.id,
                "username": u.username,
                "real_name": u.real_name,
                "display_name": u.real_name or u.username,
                "first_read_at": payload.get("first_read_at") or r.created_at,
                "last_read_at": payload.get("last_read_at") or r.updated_at or r.created_at,
                "read_count": int(r.value_num or 1),
            }
        )

    unread_users = get_eligible_target_users(db, read_user_ids, host_obj=board, host_type="post")

    my_read = next((x for x in readers if x["user_id"] == user_id), None) if user_id is not None else None

    return {
        "post_id": post_id,
        "read_count": len(readers),
        "unread_count": len(unread_users),
        "readers": readers,
        "unread_users": unread_users,
        "my_read": my_read,
    }


def get_read_receipt_summary(db: Session, post_id: int, current_user: Optional[User]) -> dict:
    post = _get_active_post_or_404(db, post_id)
    enforce_post_service_permission(db, post, current_user, SERVICE_ID, action="read")
    return _build_read_summary(db, post_id, current_user.id if current_user else None, board=getattr(post, "board", None))


def ensure_post_read_recorded(db: Session, post_id: int, user_id: int) -> None:
    """게시글 상세 조회 시 통합 원장(post_service_entry)에 최초 읽음 기록을 중복 방어하며 저장합니다."""
    from sqlalchemy.exc import IntegrityError

    host_key = str(post_id)
    existing = (
        db.query(PostServiceEntry.id)
        .filter(
            PostServiceEntry.host_type == "post",
            PostServiceEntry.host_key == host_key,
            PostServiceEntry.service_id == SERVICE_ID,
            PostServiceEntry.user_id == user_id,
        )
        .first()
    )
    if existing:
        return

    now = datetime.now()
    now_iso = now.isoformat(timespec="seconds")
    try:
        db.add(
            PostServiceEntry(
                host_type="post",
                host_key=host_key,
                post_id=post_id,
                service_id=SERVICE_ID,
                user_id=user_id,
                value_str="READ",
                value_num=1,
                payload_json={
                    "first_read_at": now_iso,
                    "last_read_at": now_iso,
                    "device_category": None,
                },
                created_at=now,
                updated_at=now,
            )
        )
        db.commit()
    except IntegrityError:
        db.rollback()


def mark_post_read(
    db: Session,
    post_id: int,
    device_category: Optional[str],
    current_user: User,
) -> dict:
    post = _get_active_post_or_404(db, post_id)
    enforce_post_service_permission(db, post, current_user, SERVICE_ID, action="write")

    now = datetime.now()
    now_iso = now.isoformat(timespec="seconds")
    host_key = str(post_id)
    existing = (
        db.query(PostServiceEntry)
        .filter(
            PostServiceEntry.host_type == "post",
            PostServiceEntry.host_key == host_key,
            PostServiceEntry.service_id == SERVICE_ID,
            PostServiceEntry.user_id == current_user.id,
        )
        .first()
    )

    if existing:
        payload = dict(existing.payload_json) if isinstance(existing.payload_json, dict) else {}
        payload.setdefault("first_read_at", existing.created_at.isoformat(timespec="seconds") if existing.created_at else now_iso)
        payload["last_read_at"] = now_iso
        if device_category:
            payload["device_category"] = device_category
        existing.value_str = "READ"
        existing.value_num = int(existing.value_num or 1) + 1
        existing.payload_json = payload
        existing.updated_at = now
    else:
        db.add(
            PostServiceEntry(
                host_type="post",
                host_key=host_key,
                post_id=post_id,
                service_id=SERVICE_ID,
                user_id=current_user.id,
                value_str="READ",
                value_num=1,
                payload_json={
                    "first_read_at": now_iso,
                    "last_read_at": now_iso,
                    "device_category": device_category,
                },
                created_at=now,
                updated_at=now,
            )
        )

    db.commit()
    return _build_read_summary(db, post_id, current_user.id, board=getattr(post, "board", None))
