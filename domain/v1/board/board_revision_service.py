import re
from datetime import datetime
from typing import Any, Dict, List, Optional
from sqlalchemy.orm import Session

from models import Post, PostServiceEntry, User


def save_post_revision(db: Session, db_post: Post, actor: Optional[User] = None, reason: str = "UPDATE"):
    """게시글 수정·롤백 직전 스냅샷을 PostServiceEntry 영구 원장에 저장 (최근 20개 유지)"""
    ts_ms = int(datetime.now().timestamp() * 1000)
    editor_name = (
        (getattr(actor, "real_name", None) or getattr(actor, "username", None) or "사용자")
        if actor
        else "시스템"
    )
    entry = PostServiceEntry(
        host_type="board",
        host_key=f"post_rev:{db_post.id}:{ts_ms}",
        post_id=db_post.id,
        service_id="post_revision",
        user_id=getattr(actor, "id", None),
        value_str=reason[:120],
        value_num=len(db_post.content or ""),
        payload_json={
            "title": db_post.title,
            "content": db_post.content or "",
            "content_json": db_post.content_json,
            "extra_data": db_post.extra_data or {},
            "status": db_post.status or "published",
            "editor_name": editor_name,
        },
    )
    db.add(entry)
    db.flush()

    old_rows = (
        db.query(PostServiceEntry)
        .filter(
            PostServiceEntry.host_type == "board",
            PostServiceEntry.service_id == "post_revision",
            PostServiceEntry.host_key.like(f"post_rev:{db_post.id}:%"),
        )
        .order_by(PostServiceEntry.created_at.desc(), PostServiceEntry.id.desc())
        .offset(20)
        .all()
    )
    for old in old_rows:
        db.delete(old)
    db.commit()
    return entry


def list_post_revisions(db: Session, post_id: int, limit: int = 20) -> List[Dict[str, Any]]:
    """게시글 수정 이력 목록 조회"""
    safe_limit = max(1, min(20, limit))
    rows = (
        db.query(PostServiceEntry)
        .filter(
            PostServiceEntry.host_type == "board",
            PostServiceEntry.service_id == "post_revision",
            PostServiceEntry.host_key.like(f"post_rev:{post_id}:%"),
        )
        .order_by(PostServiceEntry.created_at.desc(), PostServiceEntry.id.desc())
        .limit(safe_limit)
        .all()
    )
    out: List[Dict[str, Any]] = []
    for r in rows:
        data = r.payload_json if isinstance(r.payload_json, dict) else {}
        plain = re.sub(r"<[^>]+>", " ", str(data.get("content") or "")).strip()
        plain = re.sub(r"\s+", " ", plain)
        out.append({
            "id": r.id,
            "reason": r.value_str or "UPDATE",
            "title": data.get("title") or "",
            "status": data.get("status") or "published",
            "editor_name": data.get("editor_name") or "사용자",
            "content_length": r.value_num or len(str(data.get("content") or "")),
            "content_preview": plain[:140],
            "content": data.get("content") or "",
            "created_at": r.created_at.isoformat() if r.created_at else None,
        })
    return out


def restore_post_revision(db: Session, db_post: Post, rev_id: int, actor: Optional[User] = None) -> Optional[Post]:
    """특정 리비전으로 게시글 1클릭 롤백"""
    rev = (
        db.query(PostServiceEntry)
        .filter(
            PostServiceEntry.id == rev_id,
            PostServiceEntry.host_type == "board",
            PostServiceEntry.service_id == "post_revision",
            PostServiceEntry.host_key.like(f"post_rev:{db_post.id}:%"),
        )
        .first()
    )
    if not rev:
        return None
    data = rev.payload_json if isinstance(rev.payload_json, dict) else {}
    save_post_revision(db, db_post, actor=actor, reason=f"BEFORE_ROLLBACK(#{rev_id})")

    db_post.title = data.get("title") or db_post.title
    db_post.content = data.get("content") or ""
    db_post.content_json = data.get("content_json")
    if isinstance(data.get("extra_data"), dict):
        db_post.extra_data = data["extra_data"]
    if data.get("status"):
        db_post.status = data["status"]
    db_post.modify_date = datetime.now()
    db.commit()
    db.refresh(db_post)
    return db_post


def duplicate_post(db: Session, db_post: Post, user_id: int) -> Post:
    """기존 게시글을 임시저장(draft) 복사본으로 1클릭 복제"""
    from domain.v1.board.board_crud import _allocate_next_board_seq

    new_seq = _allocate_next_board_seq(db, db_post.board_id)
    copy_extra = dict(db_post.extra_data or {})
    copy_extra.pop("is_pinned", None)
    copy_extra.pop("push_on_create", None)
    copy_extra.pop("pinned_comment_id", None)
    copy_extra.pop("accepted_comment_id", None)

    dup = Post(
        board_id=db_post.board_id,
        board_seq=new_seq,
        user_id=user_id,
        title=f"{db_post.title} (복사본)",
        content=db_post.content or "",
        content_json=db_post.content_json,
        extra_data=copy_extra,
        status="draft",
        create_date=datetime.now(),
    )
    db.add(dup)
    db.commit()
    db.refresh(dup)
    return dup
