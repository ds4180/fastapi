from datetime import datetime
from typing import Any, Dict, List, Optional
from sqlalchemy import and_, exists, func, or_, cast, String, text
from sqlalchemy.orm import Session

from domain.v1.board.board_export import (
    build_post_attachments_zip,
    bulk_operate_posts,
    export_posts_csv,
)
from domain.v1.board.board_permissions import (
    PRIVILEGED_META_KEYS,
    _get_user_group_codes,
    _parse_group_list,
    _parse_iso_dt,
    can_view_post,
    get_board_admin_rank,
    is_board_admin,
    is_board_pin_enabled,
    is_post_effectively_pinned,
    mask_post_author_name,
    sanitize_post_extra_data,
)
from domain.v1.board.board_revision_service import (
    duplicate_post,
    list_post_revisions,
    restore_post_revision,
    save_post_revision,
)
from domain.v1.board.board_schema import PostCreate, PostUpdate
from domain.v1.board.board_tracker_service import (
    get_post_related_links,
    get_post_tracker,
    upsert_post_related_links,
    upsert_post_tracker,
)
from domain.v1.board.board_unread_service import (
    _get_accessible_boards,
    _query_unread_posts_across_boards,
    get_all_boards_unread_posts,
    mark_all_boards_unread_read,
    mark_board_recent_posts_read,
)
from models import BoardConfig, Comment, MediaAsset, Post, PostServiceEntry, User


def get_post_list(
    db: Session,
    board_id: int,
    skip: int = 0,
    limit: int = 10,
    user: User = None,
    keyword: str = "",
    sort: str = "latest",
    category: str = "",
    use_pin: bool = True,
    board: Optional[BoardConfig] = None,
    status_filter: str = "",
    unread_only: bool = False,
    mine_only: bool = False,
    date_from: str = "",
    date_to: str = "",
):
    if board is None:
        board = db.query(BoardConfig).filter(BoardConfig.id == board_id).first()
    query = db.query(Post).filter(
        Post.board_id == board_id,
        Post.is_deleted == False,
    )

    if keyword:
        search = f"%{keyword}%"
        kw_clean = keyword.strip()
        conds = [
            Post.title.ilike(search),
            Post.content.ilike(search),
            User.username.ilike(search),
            User.real_name.ilike(search),
            cast(Post.extra_data, String).ilike(search),
        ]
        if kw_clean.isdigit():
            conds.append(Post.board_seq == int(kw_clean))
        query = query.outerjoin(User).filter(or_(*conds)).distinct()

    cat_filter = (category or "").strip()
    st_filter = (status_filter or "").strip().lower()
    df_dt = _parse_iso_dt(date_from)
    dt_dt = _parse_iso_dt(date_to)
    if dt_dt and len((date_to or "").strip()) == 10:
        dt_dt = dt_dt.replace(hour=23, minute=59, second=59)

    is_pg = bool(db.bind and db.bind.dialect.name == "postgresql")

    # SQL 레벨 필터 푸시다운 (대량 게시글 조회 시 메모리·응답속도 최적화)
    if mine_only and user:
        query = query.filter(Post.user_id == user.id)

    if df_dt:
        query = query.filter(Post.create_date >= df_dt)
    if dt_dt:
        query = query.filter(Post.create_date <= dt_dt)

    if unread_only and user:
        read_exists = exists().where(
            and_(
                PostServiceEntry.post_id == Post.id,
                PostServiceEntry.service_id == "read_receipt",
                PostServiceEntry.user_id == user.id,
            )
        )
        query = query.filter(~read_exists)

    if st_filter == "draft":
        query = query.filter(func.lower(func.coalesce(Post.status, "")) == "draft")
    elif st_filter == "scheduled" and is_pg:
        from sqlalchemy.dialects.postgresql import JSONB

        pub_text = func.jsonb_extract_path_text(cast(Post.extra_data, JSONB), "publish_at")
        query = query.filter(pub_text.isnot(None), func.btrim(pub_text) != "")

    if cat_filter and cat_filter != "전체" and is_pg:
        from sqlalchemy.dialects.postgresql import JSONB

        cat_text = func.jsonb_extract_path_text(cast(Post.extra_data, JSONB), "category")
        query = query.filter(func.btrim(func.coalesce(cat_text, "")) == cat_filter)

    if sort == "views":
        order_clause = Post.view_count.desc()
    elif sort == "oldest":
        order_clause = Post.create_date.asc()
    else:
        order_clause = Post.create_date.desc()

    all_posts = query.order_by(order_clause, Post.id.desc()).all()

    now_dt = datetime.now()
    admin_rank = get_board_admin_rank(db)
    visible_posts: List[Post] = []
    for p in all_posts:
        if not can_view_post(p, user, board, db=db, admin_rank=admin_rank):
            continue
        p_extra = p.extra_data if isinstance(p.extra_data, dict) else {}
        if cat_filter and cat_filter != "전체" and not is_pg:
            if str(p_extra.get("category") or "").strip() != cat_filter:
                continue
        if st_filter == "scheduled":
            pub_dt = _parse_iso_dt(p_extra.get("publish_at"))
            if not pub_dt or pub_dt <= now_dt:
                continue
        visible_posts.append(p)

    if use_pin:
        today_str = datetime.now().strftime("%Y-%m-%d")
        visible_posts.sort(key=lambda p: 0 if is_post_effectively_pinned(p, today_str) else 1)

    total = len(visible_posts)
    posts = visible_posts[skip : skip + limit]

    post_ids = [p.id for p in posts]
    like_count_map: Dict[int, int] = {}
    read_post_ids: set[int] = set()

    if post_ids:
        # 통합 원장(post_service_entry) 단일 배치 집계로 Split-Brain 및 N+1 쿼리 해소
        like_rows = (
            db.query(PostServiceEntry.post_id, func.count(PostServiceEntry.id))
            .filter(
                PostServiceEntry.post_id.in_(post_ids),
                PostServiceEntry.service_id == "reaction",
                PostServiceEntry.value_str == "like",
            )
            .group_by(PostServiceEntry.post_id)
            .all()
        )
        like_count_map = {int(pid): int(cnt) for pid, cnt in like_rows if pid is not None}

        if user:
            read_rows = (
                db.query(PostServiceEntry.post_id)
                .filter(
                    PostServiceEntry.post_id.in_(post_ids),
                    PostServiceEntry.service_id == "read_receipt",
                    PostServiceEntry.user_id == user.id,
                )
                .all()
            )
            read_post_ids = {int(pid) for (pid,) in read_rows if pid is not None}

    result_posts = []
    for post in posts:
        result_posts.append({
            "id": post.id,
            "board_seq": post.board_seq,
            "title": post.title,
            "content": post.content,
            "content_json": post.content_json,
            "extra_data": post.extra_data or {},
            "status": post.status,
            "view_count": post.view_count,
            "create_date": post.create_date,
            "user_name": mask_post_author_name(post, user, board, db=db, admin_rank=admin_rank),
            "is_read": post.id in read_post_ids,
            "like_count": like_count_map.get(post.id, 0),
            "comment_count": len(post.comments),
        })

    return total, result_posts


def _allocate_next_board_seq(db: Session, board_id: int) -> int:
    """게시판별 독립 문서번호 원자적 채번 (next_seq가 실제 MAX(board_seq)보다 뒤처진 경우 자가 치유)"""
    seq_row = db.execute(
        text(
            "UPDATE board_config "
            "SET next_seq = GREATEST("
            "    COALESCE(next_seq, 1), "
            "    COALESCE((SELECT MAX(board_seq) FROM post WHERE board_id = :board_id), 0) + 1"
            ") + 1 "
            "WHERE id = :board_id "
            "RETURNING next_seq - 1"
        ),
        {"board_id": board_id},
    ).first()
    if seq_row and seq_row[0] is not None:
        return int(seq_row[0])
    max_seq = db.query(func.coalesce(func.max(Post.board_seq), 0)).filter(Post.board_id == board_id).scalar()
    return int(max_seq or 0) + 1


def create_post(db: Session, board_id: int, user_id: int, post_in: PostCreate):
    """새 게시물 생성 (게시판별 독립 문서번호 채번 + MediaAsset 연동 포함)"""
    board_seq = _allocate_next_board_seq(db, board_id)

    db_post = Post(
        board_id=board_id,
        board_seq=board_seq,
        user_id=user_id,
        title=post_in.title,
        content=post_in.content,
        content_json=post_in.content_json,
        extra_data=post_in.extra_data,
        status=post_in.status,
        create_date=datetime.now(),
    )
    db.add(db_post)
    db.commit()
    db.refresh(db_post)

    # ⚠️ 업로드된 미디어 자산 연동 (MediaAsset.target_id 업데이트 + 본문 참조 자산 바인딩)
    from domain.media import media_service

    if post_in.media_ids:
        db.query(MediaAsset).filter(
            MediaAsset.id.in_(post_in.media_ids),
            MediaAsset.user_id == user_id,
        ).update(
            {"app_id": "board", "target_id": str(db_post.id)},
            synchronize_session=False,
        )
    media_service.sync_document_media_on_save(
        db=db,
        app_id="board",
        primary_target_id=str(db_post.id),
        new_content=db_post.content,
        old_content=None,
    )
    db.commit()

    return db_post


def get_board_by_slug(db: Session, slug: str) -> Optional[BoardConfig]:
    """슬러그로 게시판 설정 조회"""
    return db.query(BoardConfig).filter(BoardConfig.slug == slug).first()


def increment_post_view_count(db: Session, post: Post) -> Post:
    """게시물 조회수 원자적 1 증가"""
    db.query(Post).filter(Post.id == post.id).update({Post.view_count: Post.view_count + 1})
    db.commit()
    db.refresh(post)
    return post


def get_latest_published_post(db: Session, board_id: int) -> Optional[Post]:
    """특정 게시판의 최신 발행 게시물 1건 조회"""
    return (
        db.query(Post)
        .filter(
            Post.board_id == board_id,
            Post.status == "published",
            Post.is_deleted == False,
        )
        .order_by(Post.create_date.desc())
        .first()
    )


def get_post_detail(db: Session, post_id: int):
    """게시물 상세 조회"""
    return db.query(Post).filter(Post.id == post_id, Post.is_deleted == False).first()


def update_post(db: Session, db_post: Post, post_in: PostUpdate):
    """게시물 수정 (MediaAsset 연동 + 본문에서 제거된 소속 미디어 즉시 정리)"""
    from domain.media import media_service

    old_content = db_post.content or ""
    update_data = post_in.model_dump(exclude_unset=True)
    media_ids = update_data.pop("media_ids", None)

    for key, value in update_data.items():
        setattr(db_post, key, value)

    db_post.modify_date = datetime.now()

    if media_ids:
        db.query(MediaAsset).filter(
            MediaAsset.id.in_(media_ids),
            MediaAsset.user_id == db_post.user_id,
        ).update(
            {"app_id": "board", "target_id": str(db_post.id)},
            synchronize_session=False,
        )

    if "content" in update_data:
        media_service.sync_document_media_on_save(
            db=db,
            app_id="board",
            primary_target_id=str(db_post.id),
            new_content=db_post.content,
            old_content=old_content,
        )

    db.commit()
    db.refresh(db_post)
    return db_post


def delete_post(db: Session, db_post: Post):
    """게시물 삭제 (Soft Delete + 게시물 및 소속 댓글의 MediaAsset 일괄 정리)"""
    from domain.media import media_service

    db_post.is_deleted = True
    db_post.delete_date = datetime.now()

    media_service.delete_document_media(
        db=db,
        app_id="board",
        target_ids=[str(db_post.id)],
        content=db_post.content,
    )

    comment_ids = [
        str(cid) for (cid,) in db.query(Comment.id).filter(Comment.post_id == db_post.id).all()
    ]
    if comment_ids:
        comment_assets = db.query(MediaAsset).filter(
            MediaAsset.app_id == "comment",
            MediaAsset.target_id.in_(comment_ids),
            MediaAsset.is_deleted == False,
        ).all()
        for asset in comment_assets:
            media_service.delete_asset(db, asset.id)

    db.commit()
    return True


def get_adjacent_posts(
    db: Session,
    post: Post,
    current_user: Optional[User],
) -> Dict[str, Optional[Dict[str, Any]]]:
    """현재 게시물 기준 이전글(더 오래된 글) / 다음글(더 최신 글) 조회 (열람 권한 필터 반영)"""
    board = post.board
    base_q = (
        db.query(Post)
        .filter(
            Post.board_id == post.board_id,
            Post.is_deleted == False,
            func.lower(Post.status) == "published",
        )
    )
    prev_candidates = (
        base_q.filter(Post.id < post.id)
        .order_by(Post.id.desc())
        .limit(15)
        .all()
    )
    next_candidates = (
        base_q.filter(Post.id > post.id)
        .order_by(Post.id.asc())
        .limit(15)
        .all()
    )

    prev_post = None
    for cand in prev_candidates:
        if can_view_post(cand, current_user, board, db=db):
            prev_post = {"id": cand.id, "title": cand.title}
            break

    next_post = None
    for cand in next_candidates:
        if can_view_post(cand, current_user, board, db=db):
            next_post = {"id": cand.id, "title": cand.title}
            break

    return {"prev_post": prev_post, "next_post": next_post}
