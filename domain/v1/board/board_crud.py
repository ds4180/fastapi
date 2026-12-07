from datetime import datetime, timedelta
from sqlalchemy.orm import Session
from sqlalchemy import and_, or_, exists, func, cast, String, text
from models import AppRegistry, Post, BoardConfig, User, Comment, MediaAsset, PostServiceEntry
from domain.v1.board.board_schema import PostCreate, PostUpdate
from core.permission import can_access_board, get_user_rank
from typing import Any, Dict, List, Optional

PRIVILEGED_META_KEYS = {
    "is_pinned",
    "pin_until",
    "bg_tone",
    "title_bold",
    "title_color",
    "new_mode",
    "require_read_receipt",
    "target_groups",
    "push_on_create",
    "publish_at",
    "expire_at",
    "cta_url",
    "cta_label",
}


def _parse_iso_dt(val: Any) -> Optional[datetime]:
    if not val or not isinstance(val, str):
        return None
    s = val.strip()
    if not s:
        return None
    try:
        if len(s) == 10:
            return datetime.strptime(s, "%Y-%m-%d")
        return datetime.fromisoformat(s.replace("Z", "+00:00")).replace(tzinfo=None)
    except Exception:
        return None


def _parse_group_list(raw: Any) -> set[str]:
    if isinstance(raw, (list, set, tuple)):
        return {str(g).strip() for g in raw if str(g).strip()}
    if isinstance(raw, str) and raw.strip():
        return {s.strip() for s in raw.split(",") if s.strip()}
    return set()


def get_board_admin_rank(db: Optional[Session] = None) -> int:
    """상위 앱('board')의 min_write_rank를 게시판 관리자 기준 랭크로 조회합니다 (기본 4)."""
    if db is not None:
        row = db.query(AppRegistry.min_write_rank).filter(AppRegistry.app_id == "board").first()
        if row and row[0] is not None:
            return int(row[0])
        return 4
    try:
        from database import SessionLocal
        with SessionLocal() as tmp_db:
            row = tmp_db.query(AppRegistry.min_write_rank).filter(AppRegistry.app_id == "board").first()
            if row and row[0] is not None:
                return int(row[0])
    except Exception:
        pass
    return 4


def is_board_admin(
    user: Optional[User],
    board: Optional[BoardConfig] = None,
    db: Optional[Session] = None,
    admin_rank: Optional[int] = None,
) -> bool:
    """상위 앱('board')의 쓰기 랭크(min_write_rank) 이상이거나 게시판 admin_groups 소속이면 True."""
    if not user:
        return False
    required_rank = admin_rank if admin_rank is not None else get_board_admin_rank(db)
    if get_user_rank(user) >= required_rank:
        return True
    if not board:
        return False

    user_groups = _get_user_group_codes(user)
    if not user_groups:
        return False

    opts = getattr(board, "options", None) or {}
    admin_groups = _parse_group_list(opts.get("admin_groups"))

    allow_groups = getattr(board, "allow_groups", None)
    if isinstance(allow_groups, dict):
        admin_groups |= _parse_group_list(allow_groups.get("admin"))

    return bool(admin_groups & user_groups)


def sanitize_post_extra_data(
    raw_extra: Optional[Dict[str, Any]],
    user: Optional[User],
    board: Optional[BoardConfig] = None,
    db: Optional[Session] = None,
    admin_rank: Optional[int] = None,
) -> Dict[str, Any]:
    """작성자 권한(또는 게시판 전용 관리자 그룹)에 따라 허용된 게시물 메타데이터만 정제해 반환합니다."""
    if not isinstance(raw_extra, dict):
        return {}
    is_admin = is_board_admin(user, board, db=db, admin_rank=admin_rank)
    cleaned: Dict[str, Any] = {}
    for k, v in raw_extra.items():
        if not is_admin and k in PRIVILEGED_META_KEYS:
            continue
        if isinstance(v, str):
            v = v.strip()
            if v == "":
                continue
        if v is False and k in ("is_pinned", "title_bold", "is_secret", "require_read_receipt", "hide_author", "push_on_create"):
            continue
        if v is None:
            continue
        cleaned[k] = v
    return cleaned


def _get_user_group_codes(user: Optional[User]) -> set[str]:
    if not user or not getattr(user, "profile", None):
        return set()
    codes: set[str] = set()
    if user.profile.primary_group:
        codes.add(str(user.profile.primary_group).strip())
    if isinstance(user.profile.secondary_groups, list):
        for g in user.profile.secondary_groups:
            if g:
                codes.add(str(g).strip())
    return codes


def can_view_post(
    post: Post,
    user: Optional[User],
    board: Optional[BoardConfig] = None,
    db: Optional[Session] = None,
    admin_rank: Optional[int] = None,
) -> bool:
    """비밀글, 예약게시, 만료일, 대상 그룹 메타데이터 기반 열람 권한을 판별합니다."""
    target_board = board or getattr(post, "board", None)
    if user and (post.user_id == user.id or is_board_admin(user, target_board, db=db, admin_rank=admin_rank)):
        return True

    extra = post.extra_data if isinstance(post.extra_data, dict) else {}
    if extra.get("is_secret"):
        return False

    now = datetime.now()
    publish_dt = _parse_iso_dt(extra.get("publish_at"))
    if publish_dt and now < publish_dt:
        return False

    expire_raw = extra.get("expire_at")
    expire_dt = _parse_iso_dt(expire_raw)
    if expire_dt:
        if isinstance(expire_raw, str) and len(expire_raw.strip()) == 10:
            expire_dt = expire_dt.replace(hour=23, minute=59, second=59)
        if now > expire_dt:
            return False

    target_groups = extra.get("target_groups")
    if isinstance(target_groups, list):
        normalized = {str(g).strip() for g in target_groups if str(g).strip()}
        if normalized:
            user_groups = _get_user_group_codes(user)
            if not (normalized & user_groups):
                return False

    return True


def is_post_effectively_pinned(post: Post, today_str: Optional[str] = None) -> bool:
    """상단 고정 및 고정 만료일(pin_until) 유효 여부를 판별합니다."""
    extra = post.extra_data if isinstance(post.extra_data, dict) else {}
    if not extra.get("is_pinned"):
        return False
    pin_until = str(extra.get("pin_until") or "").strip()
    if pin_until:
        today_s = today_str or datetime.now().strftime("%Y-%m-%d")
        if pin_until[:10] < today_s:
            return False
    return True


def mask_post_author_name(
    post: Post,
    user: Optional[User],
    board: Optional[BoardConfig] = None,
    db: Optional[Session] = None,
    admin_rank: Optional[int] = None,
) -> str:
    """작성자 비공개(hide_author) 메타 적용 시 작성자명을 마스킹합니다."""
    real_name = (post.user.real_name or post.user.username) if post.user else "탈퇴한 사용자"
    extra = post.extra_data if isinstance(post.extra_data, dict) else {}
    target_board = board or getattr(post, "board", None)
    if extra.get("hide_author"):
        if not user or (post.user_id != user.id and not is_board_admin(user, target_board, db=db, admin_rank=admin_rank)):
            return "비공개"
    return real_name


def is_board_pin_enabled(board_options: Optional[Dict[str, Any]]) -> bool:
    """게시판 options에서 상단 고정 기능(use_pin) 활성화 여부를 반환합니다."""
    if not isinstance(board_options, dict) or "use_pin" not in board_options:
        return True
    raw = board_options.get("use_pin")
    if isinstance(raw, dict) and "value" in raw:
        return bool(raw.get("value"))
    return bool(raw)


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
        Post.is_deleted == False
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
        post_data = {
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
            "comment_count": len(post.comments)
        }

        result_posts.append(post_data)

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
        create_date=datetime.now()
    )
    db.add(db_post)
    db.commit()
    db.refresh(db_post)

    # ⚠️ 업로드된 미디어 자산 연동 (MediaAsset.target_id 업데이트 + 본문 참조 자산 바인딩)
    from domain.media import media_service

    if post_in.media_ids:
        db.query(MediaAsset).filter(
            MediaAsset.id.in_(post_in.media_ids),
            MediaAsset.user_id == user_id
        ).update({
            "app_id": "board",
            "target_id": str(db_post.id)
        }, synchronize_session=False)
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
    update_data = post_in.dict(exclude_unset=True)
    media_ids = update_data.pop("media_ids", None)

    for key, value in update_data.items():
        setattr(db_post, key, value)
    
    db_post.modify_date = datetime.now()

    # ⚠️ 수정 시 추가된 미디어 자산 연동
    if media_ids:
        db.query(MediaAsset).filter(
            MediaAsset.id.in_(media_ids),
            MediaAsset.user_id == db_post.user_id
        ).update({
            "app_id": "board",
            "target_id": str(db_post.id)
        }, synchronize_session=False)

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
            MediaAsset.is_deleted == False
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


def bulk_operate_posts(
    db: Session,
    board: BoardConfig,
    post_ids: List[int],
    action: str,
    target_board_slug: Optional[str] = None,
) -> Dict[str, Any]:
    """게시판 관리자 일괄 작업 (delete / pin / unpin / move)"""
    clean_ids = [int(pid) for pid in post_ids if isinstance(pid, int) or str(pid).isdigit()]
    if not clean_ids:
        return {"affected": 0, "action": action}

    posts = (
        db.query(Post)
        .filter(
            Post.board_id == board.id,
            Post.id.in_(clean_ids),
            Post.is_deleted == False,
        )
        .all()
    )
    if not posts:
        return {"affected": 0, "action": action}

    if action == "delete":
        for p in posts:
            delete_post(db, p)
        return {"affected": len(posts), "action": "delete"}

    if action == "pin":
        for p in posts:
            extra = dict(p.extra_data or {})
            extra["is_pinned"] = True
            p.extra_data = extra
        db.commit()
        return {"affected": len(posts), "action": "pin"}

    if action == "unpin":
        for p in posts:
            extra = dict(p.extra_data or {})
            extra["is_pinned"] = False
            p.extra_data = extra
        db.commit()
        return {"affected": len(posts), "action": "unpin"}

    if action == "move":
        if not target_board_slug:
            raise ValueError("이동할 대상 게시판 슬러그를 선택해 주세요.")
        target_board = get_board_by_slug(db, target_board_slug)
        if not target_board:
            raise ValueError("이동 대상 게시판을 찾을 수 없습니다.")
        if target_board.id == board.id:
            raise ValueError("현재 게시판과 동일한 게시판으로는 이동할 수 없습니다.")
        for p in posts:
            p.board_id = target_board.id
            p.board_seq = _allocate_next_board_seq(db, target_board.id)
        db.commit()
        return {
            "affected": len(posts),
            "action": "move",
            "target_board_slug": target_board.slug,
            "target_board_name": target_board.name,
        }

    raise ValueError(f"지원하지 않는 일괄 작업입니다: {action}")


def export_posts_csv(
    db: Session,
    board: BoardConfig,
    current_user: Optional[User],
    keyword: str = "",
    category: Optional[str] = None,
) -> bytes:
    """게시판 목록 UTF-8 BOM CSV 내보내기 (Excel 한글 호환)"""
    import csv
    import io

    _, posts = get_post_list(
        db,
        board_id=board.id,
        skip=0,
        limit=2000,
        user=current_user,
        keyword=keyword,
        board=board,
        category=category or "",
        use_pin=is_board_pin_enabled(board.options),
    )

    # 동적 커스텀 필드(fields_def) 컬럼 자동 추출
    custom_fields: List[tuple[str, str]] = []
    raw_fields_def = board.fields_def if isinstance(board.fields_def, list) else []
    for fdef in raw_fields_def:
        if not isinstance(fdef, dict):
            continue
        fkey = str(fdef.get("key") or "").strip()
        if not fkey:
            continue
        flabel = str(fdef.get("label") or fkey).strip()
        custom_fields.append((fkey, flabel))

    def _fmt_custom_val(val: Any) -> str:
        if val is None:
            return ""
        if isinstance(val, bool):
            return "Y" if val else "N"
        if isinstance(val, list):
            return ", ".join(str(v) for v in val)
        return str(val)

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        ["번호", "카테고리", "제목", "작성자", "고정공지", "조회수", "작성일", "상태"]
        + [flabel for _, flabel in custom_fields]
    )
    for p in posts:
        if isinstance(p, dict):
            extra = p.get("extra_data") if isinstance(p.get("extra_data"), dict) else {}
            create_dt = p.get("create_date")
            dt_str = create_dt.strftime("%Y-%m-%d %H:%M") if hasattr(create_dt, "strftime") else str(create_dt or "")
            writer.writerow(
                [
                    p.get("board_seq") or p.get("id"),
                    extra.get("category") or "",
                    p.get("title") or "",
                    p.get("user_name") or "",
                    "Y" if (p.get("is_pinned") or extra.get("is_pinned")) else "N",
                    p.get("view_count") or 0,
                    dt_str,
                    p.get("status") or "published",
                ]
                + [_fmt_custom_val(extra.get(fkey)) for fkey, _ in custom_fields]
            )
        else:
            extra = p.extra_data if isinstance(p.extra_data, dict) else {}
            writer.writerow(
                [
                    p.board_seq or p.id,
                    extra.get("category") or "",
                    p.title or "",
                    getattr(p, "user_name", None) or mask_post_author_name(p, current_user, board, db=db),
                    "Y" if is_post_effectively_pinned(p) else "N",
                    p.view_count or 0,
                    p.create_date.strftime("%Y-%m-%d %H:%M") if p.create_date else "",
                    p.status or "published",
                ]
                + [_fmt_custom_val(extra.get(fkey)) for fkey, _ in custom_fields]
            )

    return ("\ufeff" + buf.getvalue()).encode("utf-8")


# ============================================================================
# [게시글 수정 이력(버전 롤백) · 복제 · 첨부 ZIP · 댓글 고정/채택 · 상태 트래커 · 연관 링크]
# ============================================================================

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
    import re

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


def build_post_attachments_zip(db: Session, post: Post) -> tuple[bytes, int]:
    """게시글 소속 첨부 미디어 파일 전체를 ZIP으로 일괄 패키징"""
    import io
    import os
    import zipfile
    from sqlalchemy import and_
    from domain.media import media_service

    html_ids = media_service.extract_media_asset_ids_from_html(post.content)
    assets = (
        db.query(MediaAsset)
        .filter(
            MediaAsset.is_deleted == False,
            or_(
                and_(MediaAsset.app_id == "board", MediaAsset.target_id == str(post.id)),
                MediaAsset.id.in_(html_ids) if html_ids else False,
            ),
        )
        .all()
    )
    buf = io.BytesIO()
    count = 0
    used_names: set[str] = set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for asset in assets:
            file_path = getattr(asset, "file_path", None) or getattr(asset, "storage_path", None)
            if not file_path or not os.path.isfile(file_path):
                continue
            base_name = getattr(asset, "original_name", None) or os.path.basename(file_path) or f"file_{asset.id}"
            arc_name = base_name
            idx = 2
            while arc_name in used_names:
                stem, ext = os.path.splitext(base_name)
                arc_name = f"{stem}_{idx}{ext}"
                idx += 1
            used_names.add(arc_name)
            zf.write(file_path, arcname=arc_name)
            count += 1
    return buf.getvalue(), count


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
        db.add(
            PostServiceEntry(
                host_type="post",
                host_key=str(pid),
                post_id=pid,
                service_id="read_receipt",
                user_id=user.id,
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
        )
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
        db.add(
            PostServiceEntry(
                host_type="post",
                host_key=str(p.id),
                post_id=p.id,
                service_id="read_receipt",
                user_id=user.id,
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
        )
    db.commit()
    return {"marked_count": len(visible)}
