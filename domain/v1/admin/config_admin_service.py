"""
============================================================================
[전사 시스템 환경설정 비즈니스 서비스 (domain/v1/admin/config_admin_service.py)]
============================================================================
- SystemConfig 조회/일괄저장/단건저장 및 수동 GC 실행을 전담합니다.
"""

from typing import Any, Dict, List

from sqlalchemy.orm import Session

from core.audit import safe_log_audit
from domain.v1.admin import admin_schema
from models import SystemConfig, User


def list_all_configs(db: Session) -> List[SystemConfig]:
    return db.query(SystemConfig).order_by(SystemConfig.key).all()


def get_public_config_map(db: Session) -> Dict[str, Any]:
    configs = db.query(SystemConfig).all()
    return {c.key: c.value for c in configs}


def batch_update_configs(db: Session, admin: User, payload: Dict[str, Any]) -> Dict[str, Any]:
    changed_diff: Dict[str, Dict[str, Any]] = {}
    for key, new_val in payload.items():
        config = db.query(SystemConfig).filter(SystemConfig.key == key).first()
        old_val = config.value if config else None
        if not config:
            db.add(SystemConfig(key=key, value=new_val))
            changed_diff[key] = {"old": None, "new": new_val}
        elif config.value != new_val:
            changed_diff[key] = {"old": old_val, "new": new_val}
            config.value = new_val

    if changed_diff:
        db.commit()
        safe_log_audit(
            db=db,
            app_id="config",
            log_type="CHANGE",
            severity="INFO",
            action="CONFIG_BATCH_UPDATED",
            title=f"관리자({admin.username})에 의한 시스템 환경설정 {len(changed_diff)}건 일괄 변경",
            user=admin,
            resource_type="system_config",
            message=f"환경설정 항목 {list(changed_diff.keys())} 변경 완료",
            diff_payload=[
                {"field": k, "from": str(v["old"]), "to": str(v["new"])}
                for k, v in changed_diff.items()
            ],
            metadata={"admin_id": admin.id, "changes": changed_diff},
        )

    return {"message": "success", "updated_count": len(changed_diff), "keys": list(changed_diff.keys())}


def upsert_single_config(
    db: Session,
    admin: User,
    key: str,
    payload: admin_schema.SystemConfigUpdate,
) -> SystemConfig:
    config = db.query(SystemConfig).filter(SystemConfig.key == key).first()
    old_val = config.value if config else None
    if not config:
        config = SystemConfig(key=key, value=payload.value, description=payload.description)
        db.add(config)
    else:
        config.value = payload.value
        if payload.description is not None:
            config.description = payload.description
    db.commit()
    db.refresh(config)

    safe_log_audit(
        db=db,
        app_id="config",
        log_type="CHANGE",
        severity="INFO",
        action="CONFIG_UPDATED",
        title=f"관리자({admin.username})에 의한 환경설정 '{key}' 변경",
        user=admin,
        resource_type="system_config",
        resource_id=key,
        message=f"설정 '{key}' 값이 변경되었습니다: {old_val} -> {payload.value}",
        diff_payload=[{"field": key, "from": str(old_val), "to": str(payload.value)}],
        metadata={"admin_id": admin.id, "key": key, "old_value": old_val, "new_value": payload.value},
    )
    return config


def trigger_manual_gc(db: Session, admin: User) -> Dict[str, Any]:
    from domain.system.retention_service import run_data_retention_gc
    from redis_config import rd

    gc_result = run_data_retention_gc(db, rd)
    safe_log_audit(
        db=db,
        app_id="config",
        log_type="SECURITY",
        severity="WARN",
        action="MANUAL_GC_TRIGGERED",
        title=f"관리자({admin.username})에 의한 전사 수동 가비지 컬렉션(GC) 즉시 실행",
        user=admin,
        resource_type="system_gc",
        message=(
            f"수동 GC 완료: 태스크 {gc_result.get('deleted_tasks', 0)}건, "
            f"세션 {gc_result.get('deleted_sessions', 0)}건, "
            f"감사로그 {gc_result.get('deleted_audit_logs', 0)}건 정리, "
            f"Redis TTL {gc_result.get('redis_ttl_enforced', 0)}건 주입, "
            f"고아키 {gc_result.get('redis_orphans_removed', 0)}건 수거"
        ),
        metadata={"admin_id": admin.id, "gc_result": gc_result},
    )
    return gc_result
