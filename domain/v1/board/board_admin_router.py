"""
[게시판 관리자 라우터 (domain/v1/board/board_admin_router.py)]
"""

from typing import List
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from database import get_db
from core.deps import require_app_permission
from domain.v1.admin import admin_schema
from domain.v1.board import board_admin_service
from models import User

router = APIRouter(tags=["Admin Board"])

check_board_admin = require_app_permission("board", action="read")
check_board_admin_write = require_app_permission("board", action="write")


@router.get("/boards", response_model=List[admin_schema.BoardConfigAdminSchema])
def get_all_boards(db: Session = Depends(get_db), admin: User = Depends(check_board_admin)):
    return board_admin_service.get_all_boards(db)


@router.post("/boards", response_model=admin_schema.BoardConfigAdminSchema)
def create_board_config(
    board_in: admin_schema.BoardConfigCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(check_board_admin_write),
):
    return board_admin_service.create_board_config(db, board_in)


@router.put("/boards/{board_id}", response_model=admin_schema.BoardConfigAdminSchema)
def update_board_config(
    board_id: int,
    board_in: admin_schema.BoardConfigUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(check_board_admin_write),
):
    return board_admin_service.update_board_config(db, board_id, board_in)


@router.delete("/boards/{board_id}")
def delete_board_config(
    board_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(check_board_admin_write),
):
    return board_admin_service.delete_board_config(db, board_id)


@router.get("/boards/list", response_model=List[admin_schema.BoardSimpleSchema])
def list_boards_for_selection(db: Session = Depends(get_db), admin: User = Depends(check_board_admin)):
    return board_admin_service.list_boards_for_selection(db)


@router.get("/posts/list", response_model=List[admin_schema.PostSimpleAdminSchema])
def list_posts_for_selection(db: Session = Depends(get_db), admin: User = Depends(check_board_admin)):
    return board_admin_service.list_posts_for_selection(db)
