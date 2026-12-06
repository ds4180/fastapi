"""
============================================================================
[v1 관리자 라우터 통합 진입점 (domain/v1/admin/admin_router.py)]
============================================================================
- 플랫폼 코어 관리자 라우터 및 독립 비즈니스 도메인 관리자 라우터를 조합합니다.
"""

from fastapi import APIRouter

from domain.dayoff import dayoff_admin_router
from domain.push import push_admin_router
from domain.v1.admin.routers import (
    app_registry_router,
    config_admin_router,
    dashboard_router,
    menu_admin_router,
    service_admin_router,
    user_admin_router,
    widget_admin_router,
)
from domain.v1.board import board_admin_router
from domain.v1.dispatch import dispatch_daily_router
from domain.v1.route_master import route_master_router

router = APIRouter(
    prefix="/admin",
    tags=["admin_v1"],
)

# 1. 플랫폼 코어 관리자 라우터
router.include_router(dashboard_router.router)
router.include_router(user_admin_router.router)
router.include_router(app_registry_router.router)
router.include_router(menu_admin_router.router)
router.include_router(config_admin_router.router)
router.include_router(service_admin_router.router)
router.include_router(widget_admin_router.router)

# 2. 독립 비즈니스 도메인 관리자 라우터
router.include_router(board_admin_router.router)
router.include_router(push_admin_router.router)
router.include_router(dayoff_admin_router.router)
router.include_router(route_master_router.router)
router.include_router(dispatch_daily_router.router)
