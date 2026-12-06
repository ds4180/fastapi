"""
============================================================================
[전사 시스템 환경설정 Thin 라우터 (domain/v1/admin/routers/config_admin_router.py)]
============================================================================
"""

from typing import List

from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from core.deps import require_app_permission
from database import get_db
from domain.v1.admin import admin_schema, config_admin_service
from models import User

router = APIRouter()

check_config_admin_read = require_app_permission("config", action="read")
check_config_admin_write = require_app_permission("config", action="write")


@router.get("/config", response_model=List[admin_schema.SystemConfigSchema])
def get_all_configs(db: Session = Depends(get_db), admin: User = Depends(check_config_admin_read)):
    """전사 시스템 환경 설정 조회"""
    return config_admin_service.list_all_configs(db)


@router.put("/config/batch")
def update_configs_batch(
    payload: dict = Body(..., description="키-값 딕셔너리"),
    db: Session = Depends(get_db),
    admin: User = Depends(check_config_admin_write),
):
    """전사 시스템 환경 설정 일괄 저장"""
    return config_admin_service.batch_update_configs(db, admin, payload)


@router.put("/config/{key}", response_model=admin_schema.SystemConfigSchema)
def update_config(
    key: str,
    payload: admin_schema.SystemConfigUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(check_config_admin_write),
):
    """단일 시스템 환경 설정 갱신"""
    return config_admin_service.upsert_single_config(db, admin, key, payload)


@router.get("/config/public")
def get_public_configs(db: Session = Depends(get_db)):
    return config_admin_service.get_public_config_map(db)


@router.post("/system/gc/run")
def run_manual_gc(db: Session = Depends(get_db), admin: User = Depends(check_config_admin_write)):
    """데이터 보존 기간 초과 이력 및 Redis 메모리 수동 GC 즉시 실행"""
    return config_admin_service.trigger_manual_gc(db, admin)
