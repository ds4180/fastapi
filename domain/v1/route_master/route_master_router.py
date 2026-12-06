"""
[노선 마스터 및 구간 관리 라우터 (domain/v1/route_master/route_master_router.py)]
"""

from typing import List, Optional

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from database import get_db
from core.deps import require_app_permission
from domain.v1.admin import admin_schema
from models import User

from . import route_master_service as service

router = APIRouter(tags=["Admin Route Master"])

check_route_master_admin = require_app_permission("route_master", action="read")
check_route_master_admin_write = require_app_permission("route_master", action="write")


@router.get("/route-masters")
def list_route_masters(
    db: Session = Depends(get_db),
    admin: User = Depends(check_route_master_admin),
):
    """모든 노선 마스터 및 소속 버전별 시간표 상세 정보를 조회합니다."""
    return service.list_route_masters(db)


@router.post("/route-masters")
def create_route_master(
    payload: admin_schema.RouteMasterCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(check_route_master_admin_write),
):
    """새로운 노선 마스터 및 관련 상세 시간표를 일괄 등록합니다."""
    return service.create_route_master(db, payload)


@router.put("/route-masters/{master_id}")
def update_route_master(
    master_id: int,
    payload: admin_schema.RouteMasterUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(check_route_master_admin_write),
):
    """노선 마스터 및 상세 시간표를 수정합니다."""
    return service.update_route_master(db, master_id, payload)


@router.delete("/route-masters/{master_id}")
def delete_route_master(
    master_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(check_route_master_admin_write),
):
    """미래 적용 예정(start_date > 오늘)인 노선 마스터만 영구 삭제할 수 있습니다."""
    return service.delete_route_master(db, master_id)


@router.post("/route-masters/append-roster")
def append_route_roster(
    payload: admin_schema.RouteRosterAppend,
    db: Session = Depends(get_db),
    admin: User = Depends(check_route_master_admin_write),
):
    """[Append-Only] 노선의 날짜별 로번(시간표 버전)을 덮어쓰기 없이 추가합니다."""
    return service.append_route_roster(db, payload)


@router.get("/route-segments", response_model=List[admin_schema.RouteSegmentSchema])
def list_route_segments(
    route_name: Optional[str] = None,
    db: Session = Depends(get_db),
    admin: User = Depends(check_route_master_admin),
):
    return service.list_route_segments(db, route_name=route_name)


@router.put("/route-segments", response_model=List[admin_schema.RouteSegmentSchema])
def save_route_segments(
    payload: admin_schema.RouteSegmentBulkSave,
    db: Session = Depends(get_db),
    admin: User = Depends(check_route_master_admin_write),
):
    return service.save_route_segments(db, payload)
