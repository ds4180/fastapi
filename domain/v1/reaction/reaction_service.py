"""
============================================================================
[게시글 반응 비즈니스 서비스 레이어 (domain/v1/reaction/reaction_service.py)]
============================================================================
"""

from typing import Optional, Dict
from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from models import Post, PostServiceEntry, User
from domain.v1.admin.service_service import enforce_post_service_permission

SERVICE_ID = "reaction"


def _get_active_post_or_404(db: Session, post_id: int) -> Post:
    post = db.query(Post).filter(Post.id == post_id, Post.is_deleted == False).first()
    if not post:
        raise HTTPException(status_code=404, detail="게시물을 찾을 수 없습니다.")
    return post


def _build_reaction_summary(db: Session, post_id: int, user_id: Optional[int]) -> dict:
    rows = (
        db.query(PostServiceEntry, User)
        .join(User, PostServiceEntry.user_id == User.id)
        .filter(
            PostServiceEntry.host_type == "post",
            PostServiceEntry.host_key == str(post_id),
            PostServiceEntry.service_id == SERVICE_ID,
            PostServiceEntry.value_str.isnot(None),
        )
        .order_by(PostServiceEntry.updated_at.desc())
        .all()
    )
    counts: Dict[str, int] = {}
    my_reaction: Optional[str] = None
    reactors = []
    for entry, u in rows:
        rtype = str(entry.value_str or "").strip().lower()
        if not rtype:
            continue
        counts[rtype] = counts.get(rtype, 0) + 1
        if user_id is not None and entry.user_id == user_id:
            my_reaction = rtype
        reactors.append(
            {
                "user_id": u.id,
                "display_name": u.real_name or u.username,
                "reaction_type": rtype,
            }
        )

    return {
        "post_id": post_id,
        "counts": counts,
        "my_reaction": my_reaction,
        "total": sum(counts.values()),
        "reactors": reactors,
    }


def get_reaction_summary(db: Session, post_id: int, current_user: Optional[User]) -> dict:
    post = _get_active_post_or_404(db, post_id)
    enforce_post_service_permission(db, post, current_user, SERVICE_ID, action="read")
    return _build_reaction_summary(db, post_id, current_user.id if current_user else None)


def toggle_reaction(db: Session, post_id: int, reaction_type: str, current_user: User) -> dict:
    post = _get_active_post_or_404(db, post_id)
    enforce_post_service_permission(db, post, current_user, SERVICE_ID, action="write")

    rtype = (reaction_type or "like").strip().lower()
    existing = (
        db.query(PostServiceEntry)
        .filter(
            PostServiceEntry.host_type == "post",
            PostServiceEntry.host_key == str(post_id),
            PostServiceEntry.service_id == SERVICE_ID,
            PostServiceEntry.user_id == current_user.id,
        )
        .first()
    )

    if existing:
        if existing.value_str == rtype:
            db.delete(existing)
        else:
            existing.value_str = rtype
    else:
        db.add(
            PostServiceEntry(
                host_type="post",
                host_key=str(post_id),
                post_id=post_id,
                service_id=SERVICE_ID,
                user_id=current_user.id,
                value_str=rtype,
            )
        )

    db.commit()
    return _build_reaction_summary(db, post_id, current_user.id)
