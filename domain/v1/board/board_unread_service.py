from datetime import datetime
from typing import Any, Dict, List
from sqlalchemy import and_, exists, or_
from sqlalchemy.orm import Session

from core.permission import can_access_board
from domain.v1.board.board_permissions import (
    _parse_iso_dt,
    can_view_post,
    get_board_admin_rank,
    is_post_effectively_pinned,
    mask_post_author_name,
)
from models import BoardConfig, Post, PostServiceEntry, User


def _build_read_receipt_entry(post_id: int, user_id: int, now_dt: datetime, now_iso: str) -> PostServiceEntry:
    """일괄 읽음 처리용 PostServiceEntry 레코드를 생성합니다."""
    return PostServiceEntry(
        host_type="post",
        host_key=str(post_id),
        post_id=post_id,
        service_id="read_receipt",
        user_id=user_id,
        value_str="READ",
        value_num=1,
        payload_json={
            "first_read_at": now_iso,
            "last_read_at": now_iso,
            "batch_mark": True,
        },
        created_at=now_dt,
        updated_at=now_dt,
    )


def mark_board_recent_posts_read(
    db: Session,
    board: BoardConfig,
    user: User,
    date_from: str = "",
    date_to: str = "",
) -> Dict[str, int]:
    """지정된 기간(없으면 전체) 내 게시판 미열람 글 일괄 읽음 처리"""
    now_dt = datetime.now()
    now_iso = now_dt.isoformat(timespec="seconds")
    df_dt = _parse_iso_dt(date_from)
    dt_dt = _parse_iso_dt(date_to)
    if dt_dt and len((date_to or "").strip()) == 10:
        dt_dt = dt_dt.replace(hour=23, minute=59, second=59)

    admin_rank = get_board_admin_rank(db)
    query = db.query(Post).filter(
        Post.board_id == board.id,
        Post.is_deleted == False,
    )
    if df_dt:
        query = query.filter(Post.create_date >= df_dt)
    if dt_dt:
        query = query.filter(Post.create_date <= dt_dt)

    target_posts = query.all()
    viewable_ids = [
        p.id for p in target_posts
        if can_view_post(p, user, board, db=db, admin_rank=admin_rank)
    ]
    if not viewable_ids:
        return {"marked_count": 0}

    existing_rows = (
        db.query(PostServiceEntry.post_id)
        .filter(
            PostServiceEntry.host_type == "post",
            PostServiceEntry.service_id == "read_receipt",
            PostServiceEntry.user_id == user.id,
            PostServiceEntry.post_id.in_(viewable_ids),
        )
        .all()
    )
    already_read_ids = {int(pid) for (pid,) in existing_rows if pid is not None}
    to_mark = [pid for pid in viewable_ids if pid not in already_read_ids]

    for pid in to_mark:
        db.add(_build_read_receipt_entry(pid, user.id, now_dt, now_iso))
    if to_mark:
        db.commit()
    return {"marked_count": len(to_mark)}


def _get_accessible_boards(db: Session, user: User, board_slug: str = "") -> List[BoardConfig]:
    """사용자가 읽기 권한을 가진 활성 게시판 목록 조회"""
    q = db.query(BoardConfig).filter(BoardConfig.is_active == True).order_by(BoardConfig.id.asc())
    slug_clean = (board_slug or "").strip()
    if slug_clean:
        q = q.filter(BoardConfig.slug == slug_clean)
    return [b for b in q.all() if can_access_board(user, b, action="read")]


def _query_unread_posts_across_boards(
    db: Session,
    user: User,
    boards: List[BoardConfig],
    date_from: str = "",
    date_to: str = "",
    keyword: str = "",
    sort: str = "latest",
) -> List[tuple[Post, BoardConfig]]:
    """SQL WHERE + NOT EXISTS 기반 전체 게시판 미열람 글 조회"""
    if not boards:
        return []

    board_map = {b.id: b for b in boards}
    board_ids = list(board_map.keys())
    df_dt = _parse_iso_dt(date_from)
    dt_dt = _parse_iso_dt(date_to)
    if dt_dt and len((date_to or "").strip()) == 10:
        dt_dt = dt_dt.replace(hour=23, minute=59, second=59)

    read_exists = exists().where(
        and_(
            PostServiceEntry.post_id == Post.id,
            PostServiceEntry.service_id == "read_receipt",
            PostServiceEntry.user_id == user.id,
        )
    )
    query = db.query(Post).filter(
        Post.board_id.in_(board_ids),
        Post.is_deleted == False,
        ~read_exists,
    )
    if df_dt:
        query = query.filter(Post.create_date >= df_dt)
    if dt_dt:
        query = query.filter(Post.create_date <= dt_dt)

    kw_clean = (keyword or "").strip()
    if kw_clean:
        search = f"%{kw_clean}%"
        conds = [
            Post.title.ilike(search),
            Post.content.ilike(search),
            User.username.ilike(search),
            User.real_name.ilike(search),
        ]
        if kw_clean.isdigit():
            conds.append(Post.board_seq == int(kw_clean))
        query = query.outerjoin(User).filter(or_(*conds)).distinct()

    order_clauses = (
        (Post.create_date.asc(), Post.id.asc())
        if (sort or "").strip().lower() == "oldest"
        else (Post.create_date.desc(), Post.id.desc())
    )
    candidates = query.order_by(*order_clauses).all()
    admin_rank = get_board_admin_rank(db)
    visible: List[tuple[Post, BoardConfig]] = []
    for p in candidates:
        b = board_map.get(p.board_id)
        if not b:
            continue
        if can_view_post(p, user, b, db=db, admin_rank=admin_rank):
            visible.append((p, b))
    return visible


def get_all_boards_unread_posts(
    db: Session,
    user: User,
    board_slug: str = "",
    date_from: str = "",
    date_to: str = "",
    keyword: str = "",
    sort: str = "latest",
    skip: int = 0,
    limit: int = 30,
) -> Dict[str, Any]:
    """전체(또는 선택) 게시판 통합 안 읽은 글 목록 및 게시판별 미열람 건수 조회"""
    all_boards = _get_accessible_boards(db, user, board_slug="")
    all_visible = _query_unread_posts_across_boards(
        db, user, all_boards, date_from=date_from, date_to=date_to, keyword=keyword, sort=sort
    )

    counts_by_slug: Dict[str, Dict[str, Any]] = {}
    for _, b in all_visible:
        if b.slug not in counts_by_slug:
            counts_by_slug[b.slug] = {"slug": b.slug, "name": b.name, "count": 0}
        counts_by_slug[b.slug]["count"] += 1

    slug_clean = (board_slug or "").strip()
    filtered = [
        (p, b) for (p, b) in all_visible
        if not slug_clean or b.slug == slug_clean
    ]
    total = len(filtered)
    sliced = filtered[skip : skip + limit]

    admin_rank = get_board_admin_rank(db)
    items = []
    for p, b in sliced:
        extra = p.extra_data if isinstance(p.extra_data, dict) else {}
        items.append({
            "id": p.id,
            "board_id": b.id,
            "board_slug": b.slug,
            "board_name": b.name,
            "board_seq": p.board_seq,
            "title": p.title,
            "content": p.content or "",
            "summary_line": str(extra.get("summary_line") or "").strip(),
            "category": extra.get("category") or "",
            "require_read_receipt": bool(extra.get("require_read_receipt")),
            "is_pinned": is_post_effectively_pinned(p),
            "user_name": mask_post_author_name(p, user, b, db=db, admin_rank=admin_rank),
            "view_count": p.view_count or 0,
            "create_date": p.create_date,
        })

    return {
        "total": total,
        "all_total": len(all_visible),
        "board_counts": list(counts_by_slug.values()),
        "items": items,
    }


def mark_all_boards_unread_read(
    db: Session,
    user: User,
    board_slug: str = "",
    date_from: str = "",
    date_to: str = "",
) -> Dict[str, int]:
    """전체(또는 선택) 게시판의 미열람 글 일괄 읽음 처리"""
    boards = _get_accessible_boards(db, user, board_slug=board_slug)
    visible = _query_unread_posts_across_boards(
        db, user, boards, date_from=date_from, date_to=date_to
    )
    if not visible:
        return {"marked_count": 0}

    now_dt = datetime.now()
    now_iso = now_dt.isoformat(timespec="seconds")
    for p, _ in visible:
        db.add(_build_read_receipt_entry(p.id, user.id, now_dt, now_iso))
    db.commit()
    return {"marked_count": len(visible)}
