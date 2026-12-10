from typing import Optional
from urllib.parse import quote
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy.orm import Session

from core.deps import get_current_user, get_current_user_optional
from core.permission import can_access_board
from database import get_db
from domain.v1.board import board_crud
from models import Post, User

router = APIRouter()


def _get_post_or_404(db: Session, post_id: int) -> Post:
    db_post = board_crud.get_post_detail(db, post_id=post_id)
    if not db_post:
        raise HTTPException(status_code=404, detail="게시물을 찾을 수 없습니다.")
    return db_post


def _require_author_or_admin(db: Session, post_id: int, current_user: User, detail: str) -> Post:
    db_post = _get_post_or_404(db, post_id)
    if db_post.user_id != current_user.id and not board_crud.is_board_admin(current_user, db_post.board, db=db):
        raise HTTPException(status_code=403, detail=detail)
    return db_post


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
    _require_author_or_admin(db, post_id, current_user, "작성자 또는 게시판 관리자만 수정 이력을 볼 수 있습니다.")
    return {"post_id": post_id, "revisions": board_crud.list_post_revisions(db, post_id, limit=limit)}


@router.post("/post/{post_id}/revisions/{rev_id}/restore")
def restore_post_revision_api(
    post_id: int,
    rev_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """특정 리비전으로 게시글 1클릭 롤백"""
    db_post = _require_author_or_admin(db, post_id, current_user, "작성자 또는 게시판 관리자만 롤백할 수 있습니다.")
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
    db_post = _get_post_or_404(db, post_id)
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
    db_post = _get_post_or_404(db, post_id)
    if not can_access_board(current_user, db_post.board, action="read") or not board_crud.can_view_post(
        db_post, current_user, db_post.board, db=db
    ):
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
    db_post = _get_post_or_404(db, post_id)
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
    db_post = _get_post_or_404(db, post_id)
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
    db_post = _require_author_or_admin(db, post_id, current_user, "작성자 또는 관리자만 처리 상태를 변경할 수 있습니다.")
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
    db_post = _get_post_or_404(db, post_id)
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
    db_post = _require_author_or_admin(db, post_id, current_user, "작성자 또는 관리자만 연관 링크를 편집할 수 있습니다.")
    links = payload.get("links") or []
    return {"links": board_crud.upsert_post_related_links(db, db_post, links)}
