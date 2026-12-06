"""
[결근·휴무 관리자 라우터 (domain/dayoff/dayoff_admin_router.py)]
"""

from typing import Optional

from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from database import get_db
from core.audit import safe_log_audit
from core.deps import require_app_permission
from domain.dayoff import dayoff_admin_service as service
from domain.dayoff.dayoff_policy_service import get_dayoff_policy
from domain.dayoff.dayoff_schema import DayOffDateOverrideReq, DayOffPolicySchema
from models import User

router = APIRouter(tags=["Admin Dayoff"])

check_dayoff_admin = require_app_permission("dayoff", action="read")
check_dayoff_admin_write = require_app_permission("dayoff", action="write")


@router.get("/dayoffs")
def admin_get_all_dayoffs(db: Session = Depends(get_db), admin: User = Depends(check_dayoff_admin)):
    """모든 사용자의 휴무 신청 내역 조회 (관리자용 - 신청 일자 기준 유효 정책 판별)"""
    return service.get_all_dayoffs(db)


@router.put("/dayoffs/{dayoff_id}/status")
def admin_update_dayoff_status(
    dayoff_id: int,
    status_update: dict = Body(...),
    db: Session = Depends(get_db),
    admin: User = Depends(check_dayoff_admin_write),
):
    """휴무 신청 상태 변경 (승인/반려 등 - 허용 상태값 검증·감사로그·알림 토글 연동)"""
    return service.update_dayoff_status(
        db,
        dayoff_id,
        status_update,
        admin,
        audit_fn=safe_log_audit,
        policy_fn=get_dayoff_policy,
    )


@router.get("/dayoff-policy")
def admin_get_dayoff_policy(
    year: Optional[int] = None,
    month: Optional[int] = None,
    db: Session = Depends(get_db),
    admin: User = Depends(check_dayoff_admin),
):
    """결근/휴무 정책 이력, 기준일 유효 정책 및 월간 일별 정원 현황 조회"""
    return service.get_admin_dayoff_policy(db, admin, year=year, month=month)


@router.put("/dayoff-policy")
def admin_update_dayoff_policy(
    payload: DayOffPolicySchema,
    db: Session = Depends(get_db),
    admin: User = Depends(check_dayoff_admin_write),
):
    """Append-Only: 적용날짜 기준 새 결근/휴무 정책 레코드를 추가(INSERT)합니다."""
    return service.update_dayoff_policy(db, payload, admin, audit_fn=safe_log_audit)


@router.put("/dayoff-policy/date-override")
def admin_update_dayoff_date_override(
    payload: DayOffDateOverrideReq,
    db: Session = Depends(get_db),
    admin: User = Depends(check_dayoff_admin_write),
):
    """특정 날짜(단일 또는 복수 일자)의 선착순 예외 정원을 정책 이력과 분리하여 저장합니다."""
    return service.update_dayoff_date_override(db, payload)


@router.delete("/dayoff-policy/{policy_id}")
def admin_delete_dayoff_policy_row(
    policy_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(check_dayoff_admin_write),
):
    """특정 정책 레코드(#id)를 논리 삭제합니다."""
    return service.delete_dayoff_policy(db, policy_id, admin, audit_fn=safe_log_audit)
