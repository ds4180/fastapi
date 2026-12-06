"""
============================================================================
[관리자 물리적 백업 프린트 Thin 라우터 (domain/v1/admin/backup_router.py)]
============================================================================
- 비즈니스 로직·쿼리·XLSX 생성은 `backup_service.py`에 전담 위임합니다.
"""

from typing import List, Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from core.deps import require_app_permission
from database import get_db
from domain.v1.admin import backup_service
from models import User

router = APIRouter(prefix="/v1/admin/backup", tags=["Admin Backup"])

require_backup_read = require_app_permission("backup", action="read")
require_backup_write = require_app_permission("backup", action="write")


class PrintDataReq(BaseModel):
    app_id: str
    fields: List[str] = Field(default_factory=list)
    mode: str = "CUSTOM"
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    limit: int = Field(default=1000, ge=1, le=5000)


class PrintLogCreateReq(BaseModel):
    app_id: str
    app_name: Optional[str] = None
    mode: str
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    last_record_id: Optional[int] = None
    last_seq_no: int = 0
    record_count: int = 0
    fields: List[str] = Field(default_factory=list)
    checksum: Optional[str] = None


@router.get("/apps")
def get_backup_apps(
    db: Session = Depends(get_db),
    admin: User = Depends(require_backup_read),
):
    """설치된 앱 중 백업 출력 가능한 앱과 DB 필드 목록, 최근 출력 이력 반환"""
    return backup_service.list_backupable_apps(db)


@router.post("/print-data")
def fetch_backup_print_data(
    payload: PrintDataReq,
    db: Session = Depends(get_db),
    admin: User = Depends(require_backup_read),
):
    """선택한 앱·필드·기간/증분 조건에 맞춘 대장 출력 표 데이터 조회"""
    return backup_service.build_print_data(
        db=db,
        app_id=payload.app_id,
        fields=payload.fields,
        mode=payload.mode,
        start_date=payload.start_date,
        end_date=payload.end_date,
        limit=payload.limit,
    )


@router.post("/print-xlsx")
def export_backup_print_xlsx(
    payload: PrintDataReq,
    db: Session = Depends(get_db),
    admin: User = Depends(require_backup_read),
):
    """서식이 적용된 .xlsx 백업 대장 파일 스트리밍 다운로드"""
    return backup_service.export_print_xlsx_response(
        db=db,
        admin=admin,
        app_id=payload.app_id,
        fields=payload.fields,
        mode=payload.mode,
        start_date=payload.start_date,
        end_date=payload.end_date,
        limit=payload.limit,
    )


@router.get("/print-logs")
def list_backup_print_logs(
    app_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    admin: User = Depends(require_backup_read),
):
    return {"logs": backup_service.load_print_logs(db, app_id=app_id)}


@router.post("/print-logs")
def create_backup_print_log(
    payload: PrintLogCreateReq,
    db: Session = Depends(get_db),
    admin: User = Depends(require_backup_write),
):
    return backup_service.save_print_log(
        db=db,
        admin=admin,
        app_id=payload.app_id,
        app_name=payload.app_name,
        mode=payload.mode,
        start_date=payload.start_date,
        end_date=payload.end_date,
        last_record_id=payload.last_record_id,
        last_seq_no=payload.last_seq_no,
        record_count=payload.record_count,
        fields=payload.fields,
        checksum=payload.checksum,
    )


@router.delete("/print-logs/{log_id}")
def delete_backup_print_log(
    log_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_backup_write),
):
    """저장된 출력 이력(체크포인트) 삭제"""
    return backup_service.remove_print_log(db, admin, log_id)
