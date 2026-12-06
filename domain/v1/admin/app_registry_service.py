"""
============================================================================
[앱 레지스트리 관리 비즈니스 서비스 (domain/v1/admin/app_registry_service.py)]
============================================================================
- AppRegistry CRUD, SYSTEM 앱 보호 정책, 변경 Diff 감사로그 기록을 전담합니다.
"""

from typing import Any, Dict, List

from fastapi import HTTPException
from sqlalchemy.orm import Session

from core.audit import safe_log_audit
from domain.v1.admin import admin_schema
from models import AppRegistry, User


def list_apps(db: Session) -> List[AppRegistry]:
    return db.query(AppRegistry).order_by(AppRegistry.app_id).all()


def get_app_by_id(db: Session, app_id: str) -> AppRegistry:
    db_app = db.query(AppRegistry).filter(AppRegistry.app_id == app_id).first()
    if not db_app:
        raise HTTPException(status_code=404, detail="등록되지 않은 앱 엔진입니다.")
    return db_app


def create_app(db: Session, admin: User, app_in: admin_schema.AppRegistryCreate) -> AppRegistry:
    existing = db.query(AppRegistry).filter(AppRegistry.app_id == app_in.app_id).first()
    if existing:
        raise HTTPException(status_code=400, detail="이미 등록된 앱 식별자입니다.")

    db_app = AppRegistry(**app_in.model_dump())
    db.add(db_app)
    db.commit()
    db.refresh(db_app)

    safe_log_audit(
        db=db,
        app_id="apps",
        log_type="SECURITY",
        action="APP_REGISTERED",
        title=f"신규 앱 엔진 등록: {db_app.title or db_app.name} ({db_app.app_id})",
        user=admin,
        resource_type="app_registry",
        resource_id=db_app.app_id,
        message=f"유형: {db_app.app_type}, 진입로: {db_app.frontend_route}, 랭크: R{db_app.min_read_rank}/W{db_app.min_write_rank}",
        metadata={
            "app_id": db_app.app_id,
            "app_type": db_app.app_type,
            "min_read_rank": db_app.min_read_rank,
            "min_write_rank": db_app.min_write_rank,
            "allow_groups": db_app.allow_groups,
            "deny_groups": db_app.deny_groups,
        },
    )
    return db_app


def update_app(
    db: Session,
    admin: User,
    app_id: str,
    app_in: admin_schema.AppRegistryUpdate,
) -> AppRegistry:
    db_app = db.query(AppRegistry).filter(AppRegistry.app_id == app_id).first()
    if not db_app:
        raise HTTPException(status_code=404, detail="앱을 찾을 수 없습니다.")

    update_data = app_in.model_dump(exclude_unset=True)

    if db_app.app_type == "SYSTEM":
        if "app_type" in update_data and update_data["app_type"] != "SYSTEM":
            raise HTTPException(
                status_code=403,
                detail="SYSTEM 앱의 유형(app_type)은 시스템 필수 규격이므로 변경할 수 없습니다.",
            )
        if "is_active" in update_data and update_data["is_active"] is False:
            raise HTTPException(
                status_code=403,
                detail="SYSTEM 앱은 시스템 필수 관제 앱이므로 비활성화할 수 없습니다.",
            )

    diff_list = []
    for key, value in update_data.items():
        old_val = getattr(db_app, key, None)
        if old_val != value:
            diff_list.append({"field": key, "from": old_val, "to": value})
            setattr(db_app, key, value)

    db.commit()
    db.refresh(db_app)

    if diff_list:
        is_security_change = any(
            f["field"]
            in ("min_read_rank", "min_write_rank", "allow_groups", "deny_groups", "is_active", "app_type")
            for f in diff_list
        )
        safe_log_audit(
            db=db,
            app_id="apps",
            log_type="SECURITY" if is_security_change else "SYSTEM",
            action="APP_UPDATED",
            title=f"앱 엔진 메타데이터 수정: {db_app.title or db_app.name} ({db_app.app_id})",
            user=admin,
            resource_type="app_registry",
            resource_id=db_app.app_id,
            message=f"{len(diff_list)}개 항목 변경 완료: " + ", ".join(d["field"] for d in diff_list),
            diff_payload=diff_list,
            metadata={"updated_fields": list(update_data.keys())},
        )
    return db_app


def delete_app(db: Session, admin: User, app_id: str) -> Dict[str, str]:
    db_app = db.query(AppRegistry).filter(AppRegistry.app_id == app_id).first()
    if not db_app:
        raise HTTPException(status_code=404, detail="앱을 찾을 수 없습니다.")
    if db_app.app_type == "SYSTEM":
        raise HTTPException(status_code=403, detail="SYSTEM 앱은 시스템 필수 관제 앱이므로 삭제할 수 없습니다.")

    app_name = db_app.title or db_app.name
    app_type = db_app.app_type

    db.delete(db_app)
    db.commit()

    safe_log_audit(
        db=db,
        app_id="apps",
        log_type="SECURITY",
        action="APP_DELETED",
        title=f"앱 엔진 삭제 완료: {app_name} ({app_id})",
        user=admin,
        severity="WARN",
        resource_type="app_registry",
        resource_id=app_id,
        message=f"유형: {app_type} 앱이 시스템에서 영구 삭제되었습니다.",
        metadata={"app_id": app_id, "app_type": app_type},
    )
    return {"message": "success"}
