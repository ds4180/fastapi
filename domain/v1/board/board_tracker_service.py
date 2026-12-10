from datetime import datetime
from typing import Any, Dict, List
from sqlalchemy.orm import Session

from models import Post, PostServiceEntry, User


def get_post_tracker(db: Session, post_id: int) -> Dict[str, Any]:
    """게시글 이슈/처리 상태 트래커 조회"""
    row = (
        db.query(PostServiceEntry)
        .filter(
            PostServiceEntry.host_type == "board",
            PostServiceEntry.host_key == f"tracker:{post_id}",
            PostServiceEntry.service_id == "status_tracker",
        )
        .first()
    )
    if not row:
        return {"status": "OPEN", "assignee": "", "due_date": "", "memo": "", "updated_at": None, "updated_by": ""}
    data = row.payload_json if isinstance(row.payload_json, dict) else {}
    return {
        "status": row.value_str or data.get("status") or "OPEN",
        "assignee": data.get("assignee") or "",
        "due_date": data.get("due_date") or "",
        "memo": data.get("memo") or "",
        "updated_by": data.get("updated_by") or "",
        "updated_at": row.updated_at.isoformat() if row.updated_at else (row.created_at.isoformat() if row.created_at else None),
    }


def upsert_post_tracker(
    db: Session,
    post: Post,
    actor: User,
    status_val: str,
    assignee: str = "",
    due_date: str = "",
    memo: str = "",
) -> Dict[str, Any]:
    """게시글 이슈/처리 상태 트래커 저장"""
    allowed = {"OPEN", "IN_PROGRESS", "DONE", "HOLD"}
    clean_status = status_val.strip().upper()
    if clean_status not in allowed:
        clean_status = "OPEN"

    actor_name = (actor.real_name or actor.username) if actor else "관리자"
    row = (
        db.query(PostServiceEntry)
        .filter(
            PostServiceEntry.host_type == "board",
            PostServiceEntry.host_key == f"tracker:{post.id}",
            PostServiceEntry.service_id == "status_tracker",
        )
        .first()
    )
    payload = {
        "status": clean_status,
        "assignee": assignee.strip()[:80],
        "due_date": due_date.strip()[:20],
        "memo": memo.strip()[:500],
        "updated_by": actor_name,
    }
    if row:
        row.value_str = clean_status
        row.payload_json = payload
        row.updated_at = datetime.now()
    else:
        row = PostServiceEntry(
            host_type="board",
            host_key=f"tracker:{post.id}",
            post_id=post.id,
            service_id="status_tracker",
            user_id=0,
            value_str=clean_status,
            payload_json=payload,
        )
        db.add(row)
    db.commit()
    return get_post_tracker(db, post.id)


def get_post_related_links(db: Session, post_id: int) -> List[Dict[str, str]]:
    """게시글 연관 링크 목록 조회"""
    row = (
        db.query(PostServiceEntry)
        .filter(
            PostServiceEntry.host_type == "board",
            PostServiceEntry.host_key == f"related:{post_id}",
            PostServiceEntry.service_id == "related_links",
        )
        .first()
    )
    if not row or not isinstance(row.payload_json, dict):
        return []
    links = row.payload_json.get("links")
    return links if isinstance(links, list) else []


def upsert_post_related_links(db: Session, post: Post, links: List[Dict[str, str]]) -> List[Dict[str, str]]:
    """게시글 연관 링크 목록 저장"""
    cleaned = []
    for item in links[:20]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()[:120]
        url = str(item.get("url") or "").strip()[:400]
        note = str(item.get("note") or "").strip()[:160]
        if title and url:
            cleaned.append({"title": title, "url": url, "note": note})

    row = (
        db.query(PostServiceEntry)
        .filter(
            PostServiceEntry.host_type == "board",
            PostServiceEntry.host_key == f"related:{post.id}",
            PostServiceEntry.service_id == "related_links",
        )
        .first()
    )
    if row:
        row.payload_json = {"links": cleaned}
        row.updated_at = datetime.now()
    else:
        row = PostServiceEntry(
            host_type="board",
            host_key=f"related:{post.id}",
            post_id=post.id,
            service_id="related_links",
            user_id=0,
            value_str="links",
            payload_json={"links": cleaned},
        )
        db.add(row)
    db.commit()
    return cleaned
