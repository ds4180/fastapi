from datetime import datetime, timedelta
from typing import Optional
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from core.audit import safe_log_audit
from core.deps import get_current_user
from core.exceptions import AccessDeniedError
from core.permission import (
    ROOT_RANK,
    can_access_app,
    extract_groups_for_action,
    get_user_groups,
    get_user_rank,
)
from database import get_db
from models import (
    AppRegistry,
    AuditLog,
    BoardConfig,
    DayOff,
    MiniappItem,
    Post,
    SystemTask,
    User,
    UserProfile,
    UserSession,
)

router = APIRouter()

_ADMIN_PATH_ALIASES = {
    "/v1/admin/dashboard": "/v1/admin",
    "/v1/admin/boards": "/v1/admin/board",
    "/v1/admin/sessions": "/v1/admin/observability",
}


def evaluate_admin_dashboard_access(
    db: Session,
    current_user: User,
    all_apps: Optional[list] = None,
) -> dict:
    """
    [관리자 관제탑(/v1/admin) 진입 권한 통합 판별 (SSOT)]
    - root(Lv.9): 무조건 허용
    - dashboard 비활성화(Kill-Switch) 또는 dashboard.deny_groups 소속: 즉시 차단 (Deny-Wins)
    - dashboard 자체 권한 충족 OR 하위 /v1/admin/* 앱 중 1개 이상 읽기 권한 보유(예: Lv.3 위임 앱): 허용
    """
    if all_apps is None:
        all_apps = db.query(AppRegistry).all()

    config_app = next((a for a in all_apps if a.app_id == "config"), None)
    can_manage_system = (
        get_user_rank(current_user) == ROOT_RANK
        or (config_app is not None and can_access_app(current_user, config_app, action="write"))
    )

    if get_user_rank(current_user) == ROOT_RANK:
        return {
            "can_access_admin": True,
            "reason": "root",
            "accessible_apps": ["*"],
            "can_manage_system": True,
        }

    dashboard_app = next((a for a in all_apps if a.app_id == "dashboard"), None)

    if dashboard_app:
        if getattr(dashboard_app, "is_active", True) is False:
            return {
                "can_access_admin": False,
                "reason": "inactive",
                "accessible_apps": [],
                "can_manage_system": can_manage_system,
            }
        user_groups = get_user_groups(current_user)
        deny_groups = extract_groups_for_action(getattr(dashboard_app, "deny_groups", None), "read")
        if user_groups & deny_groups:
            return {
                "can_access_admin": False,
                "reason": "denied",
                "accessible_apps": [],
                "can_manage_system": can_manage_system,
            }

    accessible_apps = [
        a.app_id
        for a in all_apps
        if a.app_id != "dashboard"
        and (a.frontend_route or "").startswith("/v1/admin/")
        and can_access_app(current_user, a, action="read")
    ]

    if dashboard_app and can_access_app(current_user, dashboard_app, action="read"):
        return {
            "can_access_admin": True,
            "reason": "dashboard",
            "accessible_apps": accessible_apps,
            "can_manage_system": can_manage_system,
        }

    if accessible_apps:
        return {
            "can_access_admin": True,
            "reason": "delegated_app",
            "accessible_apps": accessible_apps,
            "can_manage_system": can_manage_system,
        }

    return {
        "can_access_admin": False,
        "reason": "insufficient",
        "accessible_apps": [],
        "can_manage_system": can_manage_system,
    }


def evaluate_admin_path_access(
    db: Session,
    current_user: User,
    path: Optional[str] = None,
) -> dict:
    """
    [DB 기반 동적 관리자 경로 인가 판별 (PATH_TO_APP_ID 하드코딩 완전 대체)]
    - AppRegistry.frontend_route 최장 접두사 매칭으로 하위 경로(/v1/admin/apps/board/instances 등)까지 자동 보호
    """
    all_apps = db.query(AppRegistry).all()
    dash = evaluate_admin_dashboard_access(db, current_user, all_apps=all_apps)

    if not path:
        return {
            **dash,
            "can_access_path": dash["can_access_admin"],
            "target_app_id": "dashboard",
            "path_reason": dash["reason"],
            "current_app": None,
        }

    norm_path = path.rstrip("/") or "/v1/admin"
    norm_path = _ADMIN_PATH_ALIASES.get(norm_path, norm_path)

    if norm_path == "/v1/admin":
        return {
            **dash,
            "can_access_path": dash["can_access_admin"],
            "target_app_id": "dashboard",
            "path_reason": dash["reason"],
            "current_app": None,
        }

    # AppRegistry.frontend_route 최장 접두사 매칭
    matched_app = None
    matched_len = -1
    for app in all_apps:
        route = (app.frontend_route or "").rstrip("/")
        if not route.startswith("/v1/admin/"):
            continue
        if norm_path == route or norm_path.startswith(route + "/"):
            if len(route) > matched_len:
                matched_app = app
                matched_len = len(route)

    if matched_app is None:
        return {
            **dash,
            "can_access_path": dash["can_access_admin"],
            "target_app_id": None,
            "path_reason": dash["reason"] if not dash["can_access_admin"] else "unmapped_admin_path",
            "current_app": None,
        }

    app_payload = {
        "app_id": matched_app.app_id,
        "name": matched_app.name,
        "title": matched_app.title,
        "frontend_route": matched_app.frontend_route,
        "min_read_rank": matched_app.min_read_rank,
        "min_write_rank": matched_app.min_write_rank,
        "is_active": matched_app.is_active,
    }

    if get_user_rank(current_user) == ROOT_RANK:
        return {
            **dash,
            "can_access_path": True,
            "target_app_id": matched_app.app_id,
            "path_reason": "root",
            "current_app": app_payload,
        }

    if getattr(matched_app, "is_active", True) is False:
        return {
            **dash,
            "can_access_path": False,
            "target_app_id": matched_app.app_id,
            "path_reason": "inactive",
            "current_app": app_payload,
        }

    user_groups = get_user_groups(current_user)
    deny_groups = extract_groups_for_action(getattr(matched_app, "deny_groups", None), "read")
    if user_groups & deny_groups:
        return {
            **dash,
            "can_access_path": False,
            "target_app_id": matched_app.app_id,
            "path_reason": "denied",
            "current_app": app_payload,
        }

    if can_access_app(current_user, matched_app, action="read"):
        return {
            **dash,
            "can_access_path": True,
            "target_app_id": matched_app.app_id,
            "path_reason": "allowed",
            "current_app": app_payload,
        }

    return {
        **dash,
        "can_access_path": False,
        "target_app_id": matched_app.app_id,
        "path_reason": "insufficient",
        "current_app": app_payload,
    }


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
    result = evaluate_admin_path_access(db, current_user, path=path)
    if audit and not result.get("can_access_path"):
        target_app_id = result.get("target_app_id") or "dashboard"
        reason = result.get("path_reason") or result.get("reason") or "insufficient"
        req_path = path or "/v1/admin"
        safe_log_audit(
            db=db,
            app_id=target_app_id,
            log_type="SECURITY",
            severity="WARN",
            action="ACCESS_DENIED",
            title=f"관리자 경로 접근 차단: {req_path}",
            user=current_user,
            resource_type="admin_route",
            resource_id=req_path,
            message=f"사용자 '{current_user.username}'(Lv.{get_user_rank(current_user)})의 '{req_path}' 진입이 차단되었습니다. (사유: {reason})",
            metadata={
                "path": req_path,
                "target_app_id": target_app_id,
                "reason": reason,
                "user_rank": get_user_rank(current_user),
            },
        )
    return result


@router.get("/dashboard")
def get_dashboard_summary(
    db: Session = Depends(get_db),
    admin: User = Depends(check_admin),
):
    """
    [코어 통합 관제탑 대시보드 요약 정보]
    시스템 코어 엔진(자율신경계 태스크, 관제/감사로그, 세션/근무, 지시사항 인지율) 종합 지표
    """
    now = datetime.now()
    today = now.date()
    yesterday = now - timedelta(hours=24)

    # 1. 자율신경계 태스크 상태
    task_pending = db.query(SystemTask).filter(SystemTask.status == "PENDING").count()
    task_running = db.query(SystemTask).filter(SystemTask.status == "RUNNING").count()
    task_failed = db.query(SystemTask).filter(SystemTask.status == "FAILED").count()
    next_task = (
        db.query(SystemTask.scheduled_at)
        .filter(SystemTask.status == "PENDING")
        .order_by(SystemTask.scheduled_at.asc())
        .first()
    )
    next_task_str = next_task[0].strftime("%Y-%m-%d %H:%M") if next_task and next_task[0] else None

    # 2. 통합 관제 & 감사로그 (최근 24시간 보안 침해 및 시스템 에러)
    security_breach_24h = (
        db.query(AuditLog)
        .filter(
            AuditLog.log_type == "SECURITY",
            AuditLog.created_at >= yesterday,
        )
        .count()
    )
    error_log_24h = (
        db.query(AuditLog)
        .filter(
            AuditLog.log_type == "ERROR",
            AuditLog.created_at >= yesterday,
        )
        .count()
    )

    # 실시간 활성 세션 (Active Sessions)
    active_sessions = db.query(UserSession).filter(UserSession.status == "ACTIVE").count()

    # 3. 오늘 근무 및 휴무 비율
    dayoff_count = (
        db.query(DayOff)
        .filter(
            DayOff.date == today,
            DayOff.status == "APPROVED",
            DayOff.is_deleted == False,
        )
        .count()
    )
    active_user_count = db.query(UserProfile).filter(UserProfile.is_active == True).count()
    working_count = max(0, active_user_count - dayoff_count)

    # 4. 현장 지시사항 미확인 인지율 감시
    unconfirmed_instructions = (
        db.query(MiniappItem)
        .filter(
            MiniappItem.category == "INSTRUCTION",
            MiniappItem.status.notin_(["CONFIRMED", "COMPLETED"]),
        )
        .count()
    )

    # 5. 기존 기본 메타 카운트 (하위 호환성 100% 유지)
    user_count = db.query(User).count()
    board_count = db.query(BoardConfig).count()
    post_count = db.query(Post).count()
    app_count = db.query(AppRegistry).count()

    # 6. 실시간 시스템/비즈니스 앱 권한 메타데이터 (AppRegistry 실시간 연동)
    all_registered_apps = db.query(AppRegistry).order_by(AppRegistry.app_id.asc()).all()
    apps_meta = [
        {
            "app_id": a.app_id,
            "name": a.name,
            "title": a.title,
            "description": a.description,
            "app_type": a.app_type or "CUSTOM",
            "icon_default": a.icon_default,
            "frontend_route": a.frontend_route,
            "min_read_rank": a.min_read_rank if a.min_read_rank is not None else 4,
            "min_write_rank": a.min_write_rank if a.min_write_rank is not None else 4,
            "allow_groups": a.allow_groups or [],
            "deny_groups": a.deny_groups or [],
            "is_active": a.is_active,
        }
        for a in all_registered_apps
    ]

    return {
        "admin_name": admin.real_name or admin.username,
        "task_engine": {
            "is_healthy": task_failed == 0,
            "pending_count": task_pending,
            "running_count": task_running,
            "failed_count": task_failed,
            "next_scheduled_task": next_task_str,
        },
        "observability": {
            "security_breach_24h": security_breach_24h,
            "error_log_24h": error_log_24h,
            "active_sessions": active_sessions,
        },
        "duty_status": {
            "working_count": working_count,
            "dayoff_count": dayoff_count,
            "active_user_count": active_user_count,
        },
        "instruction_watchdog": {
            "unconfirmed_count": unconfirmed_instructions,
        },
        "watchdog_status": {
            "enabled": True,
            "fail_threshold": 3,
            "security_alert": True,
        },
        # 하위 호환 필드
        "user_count": user_count,
        "board_count": board_count,
        "post_count": post_count,
        "app_count": app_count,
        # 실시간 앱 권한 명부
        "system_apps": apps_meta,
    }
