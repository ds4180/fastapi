"""
============================================================================
[관리자 관제탑 접근 인가 & 대시보드 Thin 라우터 (domain/v1/admin/routers/dashboard_router.py)]
============================================================================
"""

from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from core.deps import get_current_user
from core.exceptions import AccessDeniedError
from database import get_db
from domain.v1.admin import dashboard_service
from domain.v1.admin.dashboard_service import (
    evaluate_admin_dashboard_access,
    evaluate_admin_path_access,
)
from models import User

router = APIRouter()


def check_admin(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    result = evaluate_admin_dashboard_access(db, current_user)
    if not result["can_access_admin"]:
        raise AccessDeniedError(
            message="'매니져 페이지' 시스템 앱 접근 권한이 없습니다.",
            resource="dashboard",
            resource_id=current_user.id,
        )
    return current_user


@router.get("/access")
def get_admin_access(
    path: Optional[str] = Query(default=None, description="검증할 /v1/admin 하위 경로"),
    audit: bool = Query(default=False, description="실제 라우트 진입 차단 시 SECURITY 감사로그 기록 여부"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """현재 로그인 사용자의 /v1/admin 관제탑 및 특정 하위 경로 접근 권한을 DB AppRegistry 기준으로 실시간 판별"""
    return dashboard_service.evaluate_and_audit_admin_access(db, current_user, path=path, audit=audit)


@router.get("/dashboard")
def get_dashboard_summary(
    db: Session = Depends(get_db),
    admin: User = Depends(check_admin),
):
    """코어 통합 관제탑 대시보드 요약 정보"""
    return dashboard_service.build_dashboard_summary(db, admin)
