"""
============================================================================
[블랙박스 비디오 관리 라우터 (domain/v1/custom/blackbox/blackbox_router.py)]
============================================================================

💡 역할:
- 운전기사(현장): 차량별 현재 비디오 위치/본체 스펙 조회, 비디오 교체 요청 및 내 요청 확인
- 관리자(운영): 비디오 장부, 2자리 display_num 중복방지, 차량 본체(led_count 포함) 관리,
  장착/교체/회수 원클릭 처리, 비디오↔차량 사용기간 양방향 역조회
"""

from typing import Optional
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from database import get_db
from core.deps import get_current_user, require_app_permission
from models import User

from . import blackbox_schema as schema
from . import blackbox_crud as crud

router = APIRouter(prefix="/v1/custom/blackbox", tags=["Custom Blackbox"])

check_blackbox_read = require_app_permission("blackbox", action="read")
check_blackbox_write = require_app_permission("blackbox", action="write")


# ============================================================================
# 1. 운전기사(사용자) 전용 엔드포인트 (/v1/custom/blackbox 화면)
# ============================================================================
@router.get("/my-status")
def get_driver_blackbox_status(
    vehicle_no: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """차량 풀 목록, 선택 차량의 현재 장착 비디오 및 본체 스펙을 조회합니다."""
    return crud.get_driver_blackbox_status(db, vehicle_no=vehicle_no)


@router.get("/requests/me")
def list_my_requests(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """로그인한 운전기사의 블랙박스 교체 요청 내역을 조회합니다."""
    return crud.list_my_requests(db, current_user.id)


@router.post("/requests")
def submit_driver_request(
    payload: schema.DriverRequestCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """운전기사가 사무실에 블랙박스 비디오 교체를 요청합니다."""
    return crud.submit_driver_request(db, current_user, payload)


# ============================================================================
# 2. 관리자 관제 엔드포인트 (/v1/admin/blackbox 화면)
# ============================================================================
@router.get("/admin/summary")
def get_admin_summary(
    db: Session = Depends(get_db),
    admin: User = Depends(check_blackbox_read),
):
    return crud.get_admin_summary(db)


@router.get("/admin/videos")
def admin_list_videos(
    location_type: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    include_disposed: bool = Query(True),
    db: Session = Depends(get_db),
    admin: User = Depends(check_blackbox_read),
):
    return {
        "videos": crud.list_videos(
            db,
            location_type=location_type,
            search=search,
            include_disposed=include_disposed,
        )
    }


@router.post("/admin/videos")
def admin_create_video(
    payload: schema.VideoCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(check_blackbox_write),
):
    return crud.admin_create_video(db, payload, admin)


@router.patch("/admin/videos/{video_id}")
def admin_update_video(
    video_id: int,
    payload: schema.VideoUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(check_blackbox_write),
):
    return crud.admin_update_video(db, video_id, payload, admin)


@router.delete("/admin/videos/{video_id}")
def admin_delete_video(
    video_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(check_blackbox_write),
):
    return crud.admin_delete_video(db, video_id, admin)


@router.post("/admin/videos/{video_id}/mount")
def admin_mount_video(
    video_id: int,
    payload: schema.VideoMountReq,
    db: Session = Depends(get_db),
    admin: User = Depends(check_blackbox_write),
):
    return crud.admin_mount_video(db, video_id, payload, admin)


@router.post("/admin/videos/{video_id}/unmount")
def admin_unmount_video(
    video_id: int,
    payload: schema.VideoUnmountReq,
    db: Session = Depends(get_db),
    admin: User = Depends(check_blackbox_write),
):
    return crud.admin_unmount_video(db, video_id, payload, admin)


@router.get("/admin/usages")
def admin_reverse_lookup_usages(
    video_query: Optional[str] = Query(None),
    vehicle_no: Optional[str] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    limit: int = Query(300, ge=1, le=1000),
    db: Session = Depends(get_db),
    admin: User = Depends(check_blackbox_read),
):
    """비디오 번호 또는 차량번호·기간 기준 사용기간 역조회"""
    return crud.admin_reverse_lookup_usages(
        db,
        video_query=video_query,
        vehicle_no=vehicle_no,
        start_date=start_date,
        end_date=end_date,
        limit=limit,
    )


@router.get("/admin/devices")
def admin_list_devices(
    search: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    admin: User = Depends(check_blackbox_read),
):
    return {"devices": crud.list_devices(db, search=search)}


@router.post("/admin/devices")
def admin_create_device(
    payload: schema.DeviceCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(check_blackbox_write),
):
    obj = crud.create_device(db, payload)
    return {"message": "본체 등록 완료", "device": crud.serialize_device(obj)}


@router.patch("/admin/devices/{device_id}")
def admin_update_device(
    device_id: int,
    payload: schema.DeviceUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(check_blackbox_write),
):
    obj = crud.update_device(db, device_id, payload)
    return {"message": "본체 수정 완료", "device": crud.serialize_device(obj)}


@router.delete("/admin/devices/{device_id}")
def admin_delete_device(
    device_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(check_blackbox_write),
):
    crud.delete_device(db, device_id)
    return {"message": "본체 삭제 완료", "id": device_id}


@router.get("/admin/requests")
def admin_list_requests(
    status: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    admin: User = Depends(check_blackbox_read),
):
    return crud.list_admin_requests(db, status=status)


@router.post("/admin/requests/{req_id}/process")
def admin_process_request(
    req_id: int,
    payload: schema.AdminRequestProcess,
    db: Session = Depends(get_db),
    admin: User = Depends(check_blackbox_write),
):
    return crud.admin_process_request(db, req_id, payload, admin)
