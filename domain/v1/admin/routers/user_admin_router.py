"""
============================================================================
[관리자 사용자 계정 Thin 라우터 (domain/v1/admin/routers/user_admin_router.py)]
============================================================================
- 비즈니스 로직과 DB 처리는 `user_admin_service.py`에 전담 위임합니다.
"""

from typing import List

from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from core.deps import require_app_permission
from database import get_db
from domain.v1.admin import admin_schema, user_admin_service
from models import User

router = APIRouter()

check_user_admin_read = require_app_permission("user_manage", action="read")
check_user_admin_write = require_app_permission("user_manage", action="write")


@router.get("/users", response_model=List[admin_schema.UserAdminSchema])
def list_users(
    db: Session = Depends(get_db),
    admin: User = Depends(check_user_admin_read),
):
    """전체 유저 목록 조회 (관리자용)"""
    return user_admin_service.list_all_users(db)


@router.get("/users/{user_id}", response_model=admin_schema.UserAdminSchema)
def get_user_detail(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(check_user_admin_read),
):
    """유저 상세 정보 조회"""
    return user_admin_service.get_user_by_id(db, user_id)


@router.put("/users/{user_id}/rank")
def update_user_rank(
    user_id: int,
    rank_in: admin_schema.UserRankUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(check_user_admin_write),
):
    """유저의 Rank 등급 수정"""
    return user_admin_service.change_user_rank(db, admin, user_id, rank_in.rank_level)


@router.post("/users", response_model=admin_schema.UserAdminSchema)
def create_user_by_admin(
    user_in: admin_schema.UserCreateByAdmin,
    db: Session = Depends(get_db),
    admin: User = Depends(check_user_admin_write),
):
    """관리자 전용 신규 사원 계정 직접 등록"""
    return user_admin_service.create_user_account(db, admin, user_in)


@router.delete("/users/{user_id}")
def delete_user_by_admin(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(check_user_admin_write),
):
    """관리자 전용 유저 계정 소프트 삭제"""
    return user_admin_service.soft_delete_user_account(db, admin, user_id)


@router.put("/users/{user_id}/restore")
def restore_user_by_admin(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(check_user_admin_write),
):
    """소프트 삭제된 유저 계정 복구"""
    return user_admin_service.restore_user_account(db, admin, user_id)


@router.get("/users/config/register-mode")
def get_admin_register_mode(
    db: Session = Depends(get_db),
    admin: User = Depends(check_user_admin_read),
):
    """가입 모드 설정 조회 (ADMIN_ONLY, APPROVAL, OPEN)"""
    return user_admin_service.get_register_mode(db)


@router.put("/users/config/register-mode")
def update_admin_register_mode(
    mode_in: dict = Body(...),
    db: Session = Depends(get_db),
    admin: User = Depends(check_user_admin_write),
):
    """가입 모드 설정 변경 (ADMIN_ONLY, APPROVAL, OPEN)"""
    return user_admin_service.update_register_mode(db, admin, mode_in.get("register_mode", "ADMIN_ONLY"))
