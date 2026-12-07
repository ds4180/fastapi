from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session
from database import get_db
from models import User
from domain.v1.board import board_schema, board_crud
from core.deps import get_current_user, get_current_user_optional
from core.permission import can_access_app_by_id, can_access_board
from core.view_counter import should_count_view
from typing import Optional

router = APIRouter(
    prefix="/v1/board",
    tags=["board_v1"]
)


# --- API Endpoints ---

@router.get("/list/{slug}", response_model=board_schema.PostListSchema)
def get_board_posts(
    slug: str, 
    page: int = 0,
    size: int = 10,
    keyword: str = "",
    sort: str = "latest",
    category: str = "",
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional)
):
    """게시판 목록 조회 (4단계 권한 체크 + 페이징 + 검색)"""
    board = board_crud.get_board_by_slug(db, slug)
    if not board:
        raise HTTPException(status_code=404, detail="존재하지 않는 게시판입니다.")
    
    # 🛡️ [정책재정의.md 4단계 권한 입구 검문: 1.root ➔ 2.deny ➔ 3.allow ➔ 4.min_read_rank]
    if not can_access_board(current_user, board, action="read"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"'{board.name}' 게시판 목록 열람 권한이 없습니다."
        )
    
    # 기능 활성화 체크 (List)
    if not board.options.get("use_list", True):
        if not can_access_app_by_id(db, current_user, "board", action="write"):
            raise HTTPException(status_code=403, detail="이 게시판은 목록 조회가 비활성화되어 있습니다.")
        
    total, posts = board_crud.get_post_list(
        db,
        board_id=board.id,
        skip=page * size,
        limit=size,
        user=current_user,
        keyword=keyword,
        sort=sort,
        category=category,
        use_pin=board_crud.is_board_pin_enabled(board.options),
    )
    
    return {"total": total, "posts": posts, "board": board}

@router.get("/post/{post_id}")
def get_post_detail(
    post_id: int,
    request: Request,
    count_view: bool = True,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional)
):
    """게시물 상세 조회 (보안 체크 + 조회수 증가)"""
    # 1. 게시물 및 게시판 정보 조회
    post = board_crud.get_post_detail(db, post_id=post_id)
    if not post:
        raise HTTPException(status_code=404, detail="게시물을 찾을 수 없습니다.")
    
    # 🛡️ [정책재정의.md 4단계 권한 입구 검문: 1.root ➔ 2.deny ➔ 3.allow ➔ 4.min_read_rank]
    if not can_access_board(current_user, post.board, action="read"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"'{post.board.name}' 게시물 열람 권한이 없습니다."
        )
    
    # 2. 상세 보기 비활성화 및 게시물 메타(비밀글/예약/만료/그룹) 체크
    if not post.board.options.get("use_view", True):
        if not can_access_app_by_id(db, current_user, "board", action="write"):
            raise HTTPException(status_code=403, detail="이 게시판은 상세 보기가 비활성화되어 있습니다.")

    if not board_crud.can_view_post(post, current_user, post.board, db=db):
        raise HTTPException(status_code=403, detail="이 게시물을 열람할 권한이 없거나 게시 기간이 아닙니다.")

    # 3. 조회수 증가 (Redis 24시간 TTL 중복 방지 + 원자적 증가)
    if count_view and should_count_view("post", post.id, request, current_user):
        board_crud.increment_post_view_count(db, post)
    
    # 4. 읽음 처리 (통합 원장 post_service_entry 단일화 - 동시 요청 중복 INSERT 방어)
    if current_user:
        from domain.v1.read_receipt import read_receipt_service
        read_receipt_service.ensure_post_read_recorded(db, post.id, current_user.id)

    setattr(post, "user_name", board_crud.mask_post_author_name(post, current_user, post.board, db=db))
    adj = board_crud.get_adjacent_posts(db, post, current_user)
    setattr(post, "prev_post", adj["prev_post"])
    setattr(post, "next_post", adj["next_post"])

    return post

@router.post("/create/{slug}")
def post_create(
    slug: str,
    post_in: board_schema.PostCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """게시물 생성 (4단계 권한 체크 + 에디터 타입 검증)"""
    # 1. 게시판 설정 조회
    board = board_crud.get_board_by_slug(db, slug)
    if not board:
        raise HTTPException(status_code=404, detail="게시판을 찾을 수 없습니다.")

    # 🛡️ [정책재정의.md 4단계 권한 입구 검문: 1.root ➔ 2.deny ➔ 3.allow ➔ 4.min_write_rank]
    if not can_access_board(current_user, board, action="write"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"'{board.name}' 게시판 글 작성 권한이 없습니다."
        )
        
    # 2. 글쓰기 허용 여부 체크
    if board.options.get("editor_type") == "none":
        raise HTTPException(status_code=403, detail="이 게시판은 글쓰기가 허용되지 않습니다.")

    if not board.options.get("use_write", True):
        if not can_access_app_by_id(db, current_user, "board", action="write"):
            raise HTTPException(status_code=403, detail="이 게시판은 글 작성이 비활성화되어 있습니다.")
        
    # 3. 메타데이터 권한 필터링 및 생성 실행
    post_in.extra_data = board_crud.sanitize_post_extra_data(post_in.extra_data, current_user, board=board, db=db)
    created = board_crud.create_post(db, board_id=board.id, user_id=current_user.id, post_in=post_in)
    from core.audit import safe_log_audit
    safe_log_audit(
        db=db,
        app_id="board",
        log_type="CHANGE",
        action="POST_CREATE",
        title=f"[{board.name}] 게시글 작성: {post_in.title}",
        user=current_user,
        resource_type="board_post",
        resource_id=str(getattr(created, "id", "")),
    )

    # 5. 🔔 [통합 알림] 게시판 푸시 옵션(push_on_post) 활성화 시 열람 권한자 대상 알림함 + 푸시 발송
    from core.notify import safe_notify
    from domain.push.push_service import is_push_option_enabled

    should_push = is_push_option_enabled(board.options, "push_on_post") or bool(
        board_crud.is_board_admin(current_user, board, db=db) and (created.extra_data or {}).get("push_on_create")
    )
    if should_push:
        author_name = current_user.real_name or current_user.username
        safe_notify(
            db=db,
            category="NOTIFICATION",
            title=f"[{board.name}] 새 게시글",
            message=f"{post_in.title} · {author_name}",
            sender=current_user,
            target_board_id=board.id,
            exclude_user_id=current_user.id,
            level=1,
            link=f"/v1/app/board/{slug}/{created.id}",
            extra_payload={"send_web_push": True},
        )

    return created

@router.put("/update/{post_id}")
def post_update(
    post_id: int,
    post_in: board_schema.PostUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """게시물 수정 (작성자 또는 관리자 확인)"""
    db_post = board_crud.get_post_detail(db, post_id=post_id)
    if not db_post:
        raise HTTPException(status_code=404, detail="게시물을 찾을 수 없습니다.")
    
    # 🛡️ [정책재정의.md 4단계 권한 입구 검문: 1.root ➔ 2.deny ➔ 3.allow ➔ 4.min_write_rank]
    if not can_access_board(current_user, db_post.board, action="write"):
        raise HTTPException(status_code=403, detail="이 게시판에 대한 글 수정 권한이 없습니다.")

    # 권한 체크: 작성자 본인이거나 운영/게시판 전용 관리자
    if db_post.user_id != current_user.id and not board_crud.is_board_admin(current_user, db_post.board, db=db):
        raise HTTPException(status_code=403, detail="본인이 작성한 글만 수정할 수 있습니다.")

    if post_in.extra_data is not None:
        post_in.extra_data = board_crud.sanitize_post_extra_data(post_in.extra_data, current_user, board=db_post.board, db=db)

    board_crud.save_post_revision(db, db_post, actor=current_user, reason="UPDATE")
    updated = board_crud.update_post(db, db_post=db_post, post_in=post_in)
    from core.audit import safe_log_audit
    safe_log_audit(
        db=db,
        app_id="board",
        log_type="CHANGE",
        action="POST_UPDATE",
        title=f"게시글 수정 (#{post_id})",
        user=current_user,
        resource_type="board_post",
        resource_id=str(post_id),
    )
    return updated

@router.delete("/delete/{post_id}")
def post_delete(
    post_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """게시물 삭제 (작성자 또는 관리자 확인)"""
    db_post = board_crud.get_post_detail(db, post_id=post_id)
    if not db_post:
        raise HTTPException(status_code=404, detail="게시물을 찾을 수 없습니다.")
    
    # 🛡️ [정책재정의.md 4단계 권한 입구 검문]
    if not can_access_board(current_user, db_post.board, action="write"):
        raise HTTPException(status_code=403, detail="이 게시판에 대한 글 삭제 권한이 없습니다.")

    # 권한 체크: 작성자 본인이거나 운영/게시판 전용 관리자
    if db_post.user_id != current_user.id and not board_crud.is_board_admin(current_user, db_post.board, db=db):
        raise HTTPException(status_code=403, detail="본인이 작성한 글만 삭제할 수 있습니다.")
        
    board_crud.delete_post(db, db_post=db_post)
    from core.audit import safe_log_audit
    safe_log_audit(
        db=db,
        app_id="board",
        log_type="CHANGE",
        action="POST_DELETE",
        title=f"게시글 삭제 (#{post_id})",
        user=current_user,
        resource_type="board_post",
        resource_id=str(post_id),
    )
    return {"message": "success"}


@router.post("/bulk/{slug}")
def post_bulk_action(
    slug: str,
    payload: dict,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """게시판 관리자 일괄 작업 (delete / pin / unpin / move)"""
    board = board_crud.get_board_by_slug(db, slug)
    if not board:
        raise HTTPException(status_code=404, detail="게시판을 찾을 수 없습니다.")
    if not board_crud.is_board_admin(current_user, board, db=db):
        raise HTTPException(status_code=403, detail="게시판 관리자만 일괄 작업을 수행할 수 있습니다.")

    action = str(payload.get("action") or "").strip().lower()
    post_ids = payload.get("post_ids") or []
    target_board_slug = payload.get("target_board_slug")

    try:
        result = board_crud.bulk_operate_posts(
            db=db,
            board=board,
            post_ids=post_ids,
            action=action,
            target_board_slug=target_board_slug,
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))

    from core.audit import safe_log_audit
    safe_log_audit(
        db=db,
        app_id="board",
        log_type="CHANGE",
        action=f"POST_BULK_{action.upper()}",
        title=f"게시글 일괄 {action} ({result.get('affected', 0)}건)",
        user=current_user,
        resource_type="board",
        resource_id=slug,
        message=f"대상 ID: {post_ids[:20]}",
    )
    return result


@router.get("/export/{slug}")
def export_board_csv(
    slug: str,
    keyword: str = "",
    category: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional),
):
    """게시판 목록 엑셀(CSV UTF-8 BOM) 내보내기 (게시판 관리자 전용)"""
    from fastapi.responses import Response
    from urllib.parse import quote

    board = board_crud.get_board_by_slug(db, slug)
    if not board:
        raise HTTPException(status_code=404, detail="게시판을 찾을 수 없습니다.")
    if not current_user or not board_crud.is_board_admin(current_user, board, db=db):
        raise HTTPException(status_code=403, detail="게시판 관리자만 CSV 목록을 내보낼 수 있습니다.")

    csv_bytes = board_crud.export_posts_csv(
        db=db,
        board=board,
        current_user=current_user,
        keyword=keyword,
        category=category,
    )
    filename = quote(f"{board.slug}_posts.csv")
    return Response(
        content=csv_bytes,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


@router.get("/unread/all")
def get_all_unread_posts(
    board_slug: str = "",
    date_from: str = "",
    date_to: str = "",
    keyword: str = "",
    sort: str = "latest",
    page: int = 0,
    size: int = 30,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """전체 게시판 인스턴스 통합 안 읽은 글 목록 조회"""
    return board_crud.get_all_boards_unread_posts(
        db=db,
        user=current_user,
        board_slug=board_slug,
        date_from=date_from,
        date_to=date_to,
        keyword=keyword,
        sort=sort,
        skip=max(0, page) * max(1, min(size, 100)),
        limit=max(1, min(size, 100)),
    )


@router.post("/unread/mark-read")
def mark_all_unread_posts_read(
    payload: Optional[dict] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """전체(또는 선택) 게시판의 미열람 글 일괄 읽음 처리"""
    body = payload if isinstance(payload, dict) else {}
    return board_crud.mark_all_boards_unread_read(
        db=db,
        user=current_user,
        board_slug=str(body.get("board_slug") or ""),
        date_from=str(body.get("date_from") or ""),
        date_to=str(body.get("date_to") or ""),
    )


@router.post("/mark-read-recent/{slug}")
def mark_recent_posts_read(
    slug: str,
    payload: Optional[dict] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """지정 기간(또는 전체) 내 미열람 게시글 일괄 읽음 처리"""
    board = board_crud.get_board_by_slug(db, slug)
    if not board:
        raise HTTPException(status_code=404, detail="게시판을 찾을 수 없습니다.")
    if not can_access_board(current_user, board, action="read"):
        raise HTTPException(status_code=403, detail="이 게시판에 접근할 권한이 없습니다.")
    body = payload if isinstance(payload, dict) else {}
    return board_crud.mark_board_recent_posts_read(
        db=db,
        board=board,
        user=current_user,
        date_from=str(body.get("date_from") or ""),
        date_to=str(body.get("date_to") or ""),
    )


@router.get("/post/{post_id}/revisions")
def get_post_revisions(
    post_id: int,
    limit: int = 20,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """게시글 수정 이력(버전 스냅샷) 목록 조회 (작성자 또는 게시판 관리자)"""
    db_post = board_crud.get_post_detail(db, post_id=post_id)
    if not db_post:
        raise HTTPException(status_code=404, detail="게시물을 찾을 수 없습니다.")
    if db_post.user_id != current_user.id and not board_crud.is_board_admin(current_user, db_post.board, db=db):
        raise HTTPException(status_code=403, detail="작성자 또는 게시판 관리자만 수정 이력을 볼 수 있습니다.")
    return {"post_id": post_id, "revisions": board_crud.list_post_revisions(db, post_id, limit=limit)}


@router.post("/post/{post_id}/revisions/{rev_id}/restore")
def restore_post_revision_api(
    post_id: int,
    rev_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """특정 리비전으로 게시글 1클릭 롤백"""
    db_post = board_crud.get_post_detail(db, post_id=post_id)
    if not db_post:
        raise HTTPException(status_code=404, detail="게시물을 찾을 수 없습니다.")
    if db_post.user_id != current_user.id and not board_crud.is_board_admin(current_user, db_post.board, db=db):
        raise HTTPException(status_code=403, detail="작성자 또는 게시판 관리자만 롤백할 수 있습니다.")
    restored = board_crud.restore_post_revision(db, db_post, rev_id, actor=current_user)
    if not restored:
        raise HTTPException(status_code=404, detail="복원할 리비전을 찾을 수 없습니다.")
    return restored


@router.post("/post/{post_id}/duplicate")
def duplicate_post_api(
    post_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """기존 게시글을 DRAFT 복사본으로 1클릭 복제"""
    db_post = board_crud.get_post_detail(db, post_id=post_id)
    if not db_post:
        raise HTTPException(status_code=404, detail="게시물을 찾을 수 없습니다.")
    if not can_access_board(current_user, db_post.board, action="write"):
        raise HTTPException(status_code=403, detail="이 게시판에 글 작성 권한이 없습니다.")
    return board_crud.duplicate_post(db, db_post, user_id=current_user.id)


@router.get("/post/{post_id}/attachments/zip")
def download_post_attachments_zip(
    post_id: int,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional),
):
    """게시글 소속 첨부파일 일괄 ZIP 다운로드"""
    from fastapi.responses import Response
    from urllib.parse import quote

    db_post = board_crud.get_post_detail(db, post_id=post_id)
    if not db_post:
        raise HTTPException(status_code=404, detail="게시물을 찾을 수 없습니다.")
    if not can_access_board(current_user, db_post.board, action="read") or not board_crud.can_view_post(db_post, current_user, db_post.board, db=db):
        raise HTTPException(status_code=403, detail="열람 권한이 없습니다.")
    zip_bytes, count = board_crud.build_post_attachments_zip(db, db_post)
    if count == 0:
        raise HTTPException(status_code=404, detail="다운로드할 첨부파일이 없습니다.")
    filename = quote(f"post_{post_id}_attachments.zip")
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


@router.post("/post/{post_id}/comment-meta")
def update_post_comment_meta_api(
    post_id: int,
    payload: dict,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """댓글 상단 고정(관리자) 및 Q&A 답변 채택(작성자/관리자)"""
    db_post = board_crud.get_post_detail(db, post_id=post_id)
    if not db_post:
        raise HTTPException(status_code=404, detail="게시물을 찾을 수 없습니다.")
    is_admin = board_crud.is_board_admin(current_user, db_post.board, db=db)
    is_author = db_post.user_id == current_user.id

    extra = dict(db_post.extra_data or {})
    if "pinned_comment_id" in payload:
        if not is_admin:
            raise HTTPException(status_code=403, detail="게시판 관리자만 댓글을 고정할 수 있습니다.")
        val = payload.get("pinned_comment_id")
        if val is None:
            extra.pop("pinned_comment_id", None)
        else:
            extra["pinned_comment_id"] = int(val)
    if "accepted_comment_id" in payload:
        if not (is_admin or is_author):
            raise HTTPException(status_code=403, detail="게시글 작성자 또는 관리자만 답변을 채택할 수 있습니다.")
        val = payload.get("accepted_comment_id")
        if val is None:
            extra.pop("accepted_comment_id", None)
        else:
            extra["accepted_comment_id"] = int(val)

    db_post.extra_data = extra
    db.commit()
    return {
        "pinned_comment_id": extra.get("pinned_comment_id"),
        "accepted_comment_id": extra.get("accepted_comment_id"),
    }


@router.get("/post/{post_id}/tracker")
def get_post_tracker_api(
    post_id: int,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional),
):
    db_post = board_crud.get_post_detail(db, post_id=post_id)
    if not db_post:
        raise HTTPException(status_code=404, detail="게시물을 찾을 수 없습니다.")
    if not can_access_board(current_user, db_post.board, action="read"):
        raise HTTPException(status_code=403, detail="열람 권한이 없습니다.")
    return board_crud.get_post_tracker(db, post_id)


@router.post("/post/{post_id}/tracker")
def upsert_post_tracker_api(
    post_id: int,
    payload: dict,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    db_post = board_crud.get_post_detail(db, post_id=post_id)
    if not db_post:
        raise HTTPException(status_code=404, detail="게시물을 찾을 수 없습니다.")
    if db_post.user_id != current_user.id and not board_crud.is_board_admin(current_user, db_post.board, db=db):
        raise HTTPException(status_code=403, detail="작성자 또는 관리자만 처리 상태를 변경할 수 있습니다.")
    return board_crud.upsert_post_tracker(
        db,
        post=db_post,
        actor=current_user,
        status_val=str(payload.get("status") or "OPEN"),
        assignee=str(payload.get("assignee") or ""),
        due_date=str(payload.get("due_date") or ""),
        memo=str(payload.get("memo") or ""),
    )


@router.get("/post/{post_id}/related-links")
def get_post_related_links_api(
    post_id: int,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional),
):
    db_post = board_crud.get_post_detail(db, post_id=post_id)
    if not db_post:
        raise HTTPException(status_code=404, detail="게시물을 찾을 수 없습니다.")
    if not can_access_board(current_user, db_post.board, action="read"):
        raise HTTPException(status_code=403, detail="열람 권한이 없습니다.")
    return {"links": board_crud.get_post_related_links(db, post_id)}


@router.post("/post/{post_id}/related-links")
def upsert_post_related_links_api(
    post_id: int,
    payload: dict,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    db_post = board_crud.get_post_detail(db, post_id=post_id)
    if not db_post:
        raise HTTPException(status_code=404, detail="게시물을 찾을 수 없습니다.")
    if db_post.user_id != current_user.id and not board_crud.is_board_admin(current_user, db_post.board, db=db):
        raise HTTPException(status_code=403, detail="작성자 또는 관리자만 연관 링크를 편집할 수 있습니다.")
    links = payload.get("links") or []
    return {"links": board_crud.upsert_post_related_links(db, db_post, links)}

@router.get("/landing", response_model=board_schema.LandingPageResponse)
def get_landing_info(
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional)
):
    """랜딩 페이지 정보"""
    landing_config = board_crud.get_board_by_slug(db, "landing")
    if not landing_config:
        return {"message": "landing config not found"}

    if not can_access_board(current_user, landing_config, action="read"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="랜딩 게시판 열람 권한이 없습니다."
        )

    landing_post = board_crud.get_latest_published_post(db, landing_config.id)

    return {"config": landing_config, "post": landing_post, "message": "success"}
