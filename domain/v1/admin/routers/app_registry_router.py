"""
============================================================================
[앱 레지스트리 Thin 라우터 (domain/v1/admin/routers/app_registry_router.py)]
============================================================================
"""

from typing import List

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from core.deps import get_current_user, require_any_app_permission, require_app_permission
from database import get_db
from domain.v1.admin import admin_schema, app_registry_service
from models import User

router = APIRouter()

check_app_admin = require_app_permission("apps")
check_app_admin_read = require_any_app_permission(["apps", "menu"], action="read")


@router.get("/apps", response_model=List[admin_schema.AppRegistrySchema])
def get_all_apps(db: Session = Depends(get_db), admin: User = Depends(check_app_admin_read)):
    """시스템에 등록된 모든 App 엔진 목록 조회 (관리자용)"""
    return app_registry_service.list_apps(db)


@router.get("/apps/{app_id}", response_model=admin_schema.AppRegistrySchema)
def get_app_detail(
    app_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """특정 앱의 메타데이터 및 권한 정보 상세 조회"""
    return app_registry_service.get_app_by_id(db, app_id)


@router.post("/apps", response_model=admin_schema.AppRegistrySchema)
def create_app_registry(
    app_in: admin_schema.AppRegistryCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(check_app_admin),
):
    """신규 App 엔진 및 메타데이터 등록"""
    return app_registry_service.create_app(db, admin, app_in)


@router.patch("/apps/{app_id}", response_model=admin_schema.AppRegistrySchema)
def update_app_registry(
    app_id: str,
    app_in: admin_schema.AppRegistryUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(check_app_admin),
):
    """App 엔진 메타데이터 수정"""
    return app_registry_service.update_app(db, admin, app_id, app_in)


@router.delete("/apps/{app_id}")
def delete_app(app_id: str, db: Session = Depends(get_db), admin: User = Depends(check_app_admin)):
    """앱 등록 해제 및 제거"""
    return app_registry_service.delete_app(db, admin, app_id)
