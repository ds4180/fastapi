"""
[게시판 관리자 서비스 (domain/v1/board/board_admin_service.py)]
"""

from typing import List, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from domain.v1.admin import admin_schema
from models import BoardConfig, Post

DEFAULT_BOARD_META_KEYS = [
    "category", "is_pinned", "pin_until", "bg_tone", "title_bold",
    "title_color", "new_mode", "icon", "require_read_receipt", "publish_at",
    "expire_at", "target_groups", "push_on_create", "cta_label", "cta_url",
    "summary_line", "effective_date", "route_no", "vehicle_no",
    "is_secret", "hide_author", "allow_comment",
]


def _ensure_default_board_options(raw_options: Optional[dict]) -> dict:
    opts = dict(raw_options or {})
    if "use_pin" not in opts:
        opts["use_pin"] = {
            "label": "상단 고정 사용",
            "type": "toggle",
            "description": "공지글 상단 고정 기능 활성화",
            "value": True,
        }
    if "new_hours" not in opts:
        opts["new_hours"] = 24
    if "categories" not in opts:
        opts["categories"] = ["공지", "긴급", "필독", "안전", "정비", "일반"]
    if "view_meta_keys" not in opts:
        opts["view_meta_keys"] = list(DEFAULT_BOARD_META_KEYS)
    if "write_meta_keys" not in opts:
        opts["write_meta_keys"] = list(DEFAULT_BOARD_META_KEYS)
    return opts


def get_all_boards(db: Session) -> List[BoardConfig]:
    return db.query(BoardConfig).order_by(BoardConfig.id).all()


def create_board_config(db: Session, board_in: admin_schema.BoardConfigCreate) -> BoardConfig:
    if db.query(BoardConfig).filter(BoardConfig.slug == board_in.slug).first():
        raise HTTPException(status_code=400, detail="이미 존재하는 슬러그입니다.")
    payload = board_in.model_dump()
    payload["options"] = _ensure_default_board_options(payload.get("options"))
    db_board = BoardConfig(**payload)
    db.add(db_board)
    db.commit()
    db.refresh(db_board)
    return db_board


def update_board_config(
    db: Session,
    board_id: int,
    board_in: admin_schema.BoardConfigUpdate,
) -> BoardConfig:
    db_board = db.query(BoardConfig).filter(BoardConfig.id == board_id).first()
    if not db_board:
        raise HTTPException(status_code=404, detail="게시판 설정을 찾을 수 없습니다.")
    for key, value in board_in.model_dump(exclude_unset=True).items():
        setattr(db_board, key, value)
    db.commit()
    db.refresh(db_board)
    return db_board


def delete_board_config(db: Session, board_id: int) -> dict:
    db_board = db.query(BoardConfig).filter(BoardConfig.id == board_id).first()
    if not db_board:
        raise HTTPException(status_code=404, detail="게시판 설정을 찾을 수 없습니다.")
    active_post_count = (
        db.query(Post)
        .filter(Post.board_id == board_id, Post.is_deleted == False)
        .count()
    )
    if active_post_count > 0:
        raise HTTPException(
            status_code=400,
            detail=(
                f"게시글이 {active_post_count}건 남아 있어 게시판을 삭제할 수 없습니다. "
                "대신 '게시판 활성화'를 해제(비활성화)하거나 게시글을 먼저 정리해 주세요."
            ),
        )
    db.delete(db_board)
    db.commit()
    return {"message": "success"}


def list_boards_for_selection(db: Session) -> List[BoardConfig]:
    return db.query(BoardConfig).filter(BoardConfig.is_active == True).order_by(BoardConfig.name).all()


def list_posts_for_selection(db: Session) -> List[Post]:
    return db.query(Post).order_by(Post.create_date.desc()).limit(100).all()
