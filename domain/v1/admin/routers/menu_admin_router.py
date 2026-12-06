"""
============================================================================
[메뉴 트리 관리 Thin 라우터 (domain/v1/admin/routers/menu_admin_router.py)]
============================================================================
"""

from typing import List, Optional

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from core.deps import get_current_user_optional, require_app_permission
from database import get_db
from domain.v1.admin import admin_schema, menu_admin_service
from domain.v1.admin.menu_admin_service import (
    API_VERSION_PREFIX,
    MIGRATED_PAGES_MAP,
    filter_menu_tree,
    get_instance_slug,
    resolve_menu_url,
)
from models import User

router = APIRouter()

check_menu_admin_read = require_app_permission("menu", action="read")
check_menu_admin_write = require_app_permission("menu", action="write")


@router.get("/menu/public", response_model=List[admin_schema.MenuSchema])
def get_public_menus(
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional),
):
    """일반 사용자용 공개 메뉴 조회"""
    return menu_admin_service.list_public_menus(db, current_user)


@router.get("/menu", response_model=List[admin_schema.MenuSchema])
def get_all_menus(db: Session = Depends(get_db), admin: User = Depends(check_menu_admin_read)):
    """관리자용 전체 메뉴 트리 조회"""
    return menu_admin_service.list_all_menus(db, admin)


@router.post("/menu", response_model=admin_schema.MenuSchema)
def create_menu(
    menu_in: admin_schema.MenuCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(check_menu_admin_write),
):
    """메뉴 항목 생성"""
    return menu_admin_service.create_menu_item(db, admin, menu_in)


@router.put("/menu/{menu_id}", response_model=admin_schema.MenuSchema)
def update_menu(
    menu_id: int,
    menu_in: admin_schema.MenuUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(check_menu_admin_write),
):
    """메뉴 항목 수정"""
    return menu_admin_service.update_menu_item(db, admin, menu_id, menu_in)


@router.delete("/menu/{menu_id}")
def delete_menu(
    menu_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(check_menu_admin_write),
):
    """메뉴 항목 삭제"""
    return menu_admin_service.delete_menu_item(db, admin, menu_id)
