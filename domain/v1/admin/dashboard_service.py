"""
============================================================================
[관리자 관제탑 접근 인가 & 대시보드 집계 서비스 (domain/v1/admin/dashboard_service.py)]
============================================================================
- DB AppRegistry 기반 동적 /v1/admin/* 경로 인가(SSOT)
- 관리자 경로 차단 SECURITY 감사로그 기록
- 관제탑 대시보드 종합 지표 집계
"""

from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from core.audit import safe_log_audit
from core.permission import (
    ROOT_RANK,
    can_access_app,
    extract_groups_for_action,
    get_user_groups,
    get_user_rank,
)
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

_ADMIN_PATH_ALIASES = {
    "/v1/admin/dashboard": "/v1/admin",
    "/v1/admin/sessions": "/v1/admin/observability",
}


def evaluate_admin_dashboard_access(
    db: Session,
    current_user: User,
    all_apps: Optional[list] = None,
) -> Dict[str, Any]:
    """관리자 관제탑(/v1/admin) 진입 권한 통합 판별 (SSOT)."""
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
) -> Dict[str, Any]:
    """AppRegistry.frontend_route 최장 접두사 매칭 기반 동적 /v1/admin/* 경로 인가 판별."""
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


def evaluate_and_audit_admin_access(
    db: Session,
    current_user: User,
    path: Optional[str] = None,
    audit: bool = False,
) -> Dict[str, Any]:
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


def build_dashboard_summary(db: Session, admin: User) -> Dict[str, Any]:
    now = datetime.now()
    today = now.date()
    yesterday = now - timedelta(hours=24)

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

    security_breach_24h = (
        db.query(AuditLog)
        .filter(AuditLog.log_type == "SECURITY", AuditLog.created_at >= yesterday)
        .count()
    )
    error_log_24h = (
        db.query(AuditLog)
        .filter(AuditLog.log_type == "ERROR", AuditLog.created_at >= yesterday)
        .count()
    )
    active_sessions = db.query(UserSession).filter(UserSession.status == "ACTIVE").count()

    dayoff_count = (
        db.query(DayOff)
        .filter(DayOff.date == today, DayOff.status == "APPROVED", DayOff.is_deleted == False)
        .count()
    )
    active_user_count = db.query(UserProfile).filter(UserProfile.is_active == True).count()
    working_count = max(0, active_user_count - dayoff_count)

    unconfirmed_instructions = (
        db.query(MiniappItem)
        .filter(
            MiniappItem.category == "INSTRUCTION",
            MiniappItem.status.notin_(["CONFIRMED", "COMPLETED"]),
        )
        .count()
    )

    user_count = db.query(User).count()
    board_count = db.query(BoardConfig).count()
    post_count = db.query(Post).count()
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
        "user_count": user_count,
        "board_count": board_count,
        "post_count": post_count,
        "app_count": len(all_registered_apps),
        "system_apps": apps_meta,
    }
