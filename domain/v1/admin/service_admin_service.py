"""
============================================================================
[서비스 앱 관리자 비즈니스 레이어 (domain/v1/admin/service_admin_service.py)]
============================================================================
- ServiceRegistry / ServiceEngine / ServiceApp / ServiceInstance CRUD와
  감사로그(safe_log_audit) 기록을 라우터에서 분리하여 단일 책임으로 관리합니다.
"""

from typing import Any, Dict, List

from fastapi import HTTPException
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from core.audit import safe_log_audit
from models import ServiceApp, ServiceEngine, ServiceInstance, ServiceRegistry, User


# 1. Service Registry
def list_registries(db: Session) -> List[ServiceRegistry]:
    return db.query(ServiceRegistry).all()


def create_registry(db: Session, data: Dict[str, Any], admin: User) -> ServiceRegistry:
    db_obj = ServiceRegistry(**data)
    db.add(db_obj)
    db.commit()
    db.refresh(db_obj)
    safe_log_audit(
        db=db,
        app_id="services",
        log_type="CHANGE",
        action="SERVICE_REGISTRY_CREATE",
        title=f"서비스 분류 생성: {db_obj.name} ({db_obj.id})",
        user=admin,
        resource_type="service_registry",
        resource_id=str(db_obj.id),
    )
    return db_obj


def update_registry(db: Session, registry_id: str, patch: Dict[str, Any], admin: User) -> ServiceRegistry:
    db_obj = db.query(ServiceRegistry).filter(ServiceRegistry.id == registry_id).first()
    if not db_obj:
        raise HTTPException(status_code=404, detail="레지스트리를 찾을 수 없습니다.")
    for k, v in patch.items():
        setattr(db_obj, k, v)
    db.commit()
    db.refresh(db_obj)
    safe_log_audit(
        db=db,
        app_id="services",
        log_type="CHANGE",
        action="SERVICE_REGISTRY_UPDATE",
        title=f"서비스 분류 수정: {db_obj.name} ({db_obj.id})",
        user=admin,
        resource_type="service_registry",
        resource_id=str(db_obj.id),
    )
    return db_obj


def delete_registry(db: Session, registry_id: str, admin: User) -> None:
    db_obj = db.query(ServiceRegistry).filter(ServiceRegistry.id == registry_id).first()
    if not db_obj:
        raise HTTPException(status_code=404, detail="레지스트리를 찾을 수 없습니다.")
    name_snap = db_obj.name
    db.delete(db_obj)
    db.commit()
    safe_log_audit(
        db=db,
        app_id="services",
        log_type="CHANGE",
        action="SERVICE_REGISTRY_DELETE",
        title=f"서비스 분류 삭제: {name_snap} ({registry_id})",
        user=admin,
        resource_type="service_registry",
        resource_id=str(registry_id),
    )


# 2. Service Engine
def list_engines(db: Session) -> List[ServiceEngine]:
    return db.query(ServiceEngine).all()


def create_engine(db: Session, data: Dict[str, Any], admin: User) -> ServiceEngine:
    db_obj = ServiceEngine(**data)
    db.add(db_obj)
    db.commit()
    db.refresh(db_obj)
    safe_log_audit(
        db=db,
        app_id="services",
        log_type="CHANGE",
        action="SERVICE_ENGINE_CREATE",
        title=f"서비스 엔진 생성: {db_obj.id} ({db_obj.frontend_plugin})",
        user=admin,
        resource_type="service_engine",
        resource_id=str(db_obj.id),
    )
    return db_obj


def update_engine(db: Session, engine_id: str, patch: Dict[str, Any], admin: User) -> ServiceEngine:
    db_obj = db.query(ServiceEngine).filter(ServiceEngine.id == engine_id).first()
    if not db_obj:
        raise HTTPException(status_code=404, detail="구현 엔진을 찾을 수 없습니다.")
    for k, v in patch.items():
        setattr(db_obj, k, v)
        if k == "config_schema":
            flag_modified(db_obj, "config_schema")
    db.commit()
    db.refresh(db_obj)
    safe_log_audit(
        db=db,
        app_id="services",
        log_type="CHANGE",
        action="SERVICE_ENGINE_UPDATE",
        title=f"서비스 엔진 수정: {db_obj.id}",
        user=admin,
        resource_type="service_engine",
        resource_id=str(db_obj.id),
    )
    return db_obj


def delete_engine(db: Session, engine_id: str, admin: User) -> None:
    db_obj = db.query(ServiceEngine).filter(ServiceEngine.id == engine_id).first()
    if not db_obj:
        raise HTTPException(status_code=404, detail="구현 엔진을 찾을 수 없습니다.")
    db.delete(db_obj)
    db.commit()
    safe_log_audit(
        db=db,
        app_id="services",
        log_type="CHANGE",
        action="SERVICE_ENGINE_DELETE",
        title=f"서비스 엔진 삭제: {engine_id}",
        user=admin,
        resource_type="service_engine",
        resource_id=str(engine_id),
    )


# 3. Service App
def list_apps(db: Session) -> List[ServiceApp]:
    return db.query(ServiceApp).all()


def create_app(db: Session, data: Dict[str, Any], admin: User) -> ServiceApp:
    db_obj = ServiceApp(**data)
    db.add(db_obj)
    db.commit()
    db.refresh(db_obj)
    safe_log_audit(
        db=db,
        app_id="services",
        log_type="CHANGE",
        action="SERVICE_APP_CREATE",
        title=f"서비스 앱 생성: {db_obj.name} (#{db_obj.id})",
        user=admin,
        resource_type="service_app",
        resource_id=str(db_obj.id),
    )
    return db_obj


def update_app(db: Session, app_id: int, patch: Dict[str, Any], admin: User) -> ServiceApp:
    db_obj = db.query(ServiceApp).filter(ServiceApp.id == app_id).first()
    if not db_obj:
        raise HTTPException(status_code=404, detail="서비스 앱을 찾을 수 없습니다.")
    for k, v in patch.items():
        setattr(db_obj, k, v)
        if k == "config":
            flag_modified(db_obj, "config")
    db.commit()
    db.refresh(db_obj)
    safe_log_audit(
        db=db,
        app_id="services",
        log_type="CHANGE",
        action="SERVICE_APP_UPDATE",
        title=f"서비스 앱 수정: {db_obj.name} (#{db_obj.id})",
        user=admin,
        resource_type="service_app",
        resource_id=str(db_obj.id),
    )
    return db_obj


def delete_app(db: Session, app_id: int, admin: User) -> None:
    db_obj = db.query(ServiceApp).filter(ServiceApp.id == app_id).first()
    if not db_obj:
        raise HTTPException(status_code=404, detail="서비스 앱을 찾을 수 없습니다.")
    name_snap = db_obj.name
    db.delete(db_obj)
    db.commit()
    safe_log_audit(
        db=db,
        app_id="services",
        log_type="CHANGE",
        action="SERVICE_APP_DELETE",
        title=f"서비스 앱 삭제: {name_snap} (#{app_id})",
        user=admin,
        resource_type="service_app",
        resource_id=str(app_id),
    )


# 4. Service Instance (Bundle)
def list_instances(db: Session) -> List[ServiceInstance]:
    return db.query(ServiceInstance).all()


def create_instance(db: Session, data: Dict[str, Any], admin: User) -> ServiceInstance:
    db_obj = ServiceInstance(**data)
    db.add(db_obj)
    db.commit()
    db.refresh(db_obj)
    safe_log_audit(
        db=db,
        app_id="services",
        log_type="CHANGE",
        action="SERVICE_INSTANCE_CREATE",
        title=f"서비스 번들 생성: {db_obj.name} (#{db_obj.id})",
        user=admin,
        resource_type="service_instance",
        resource_id=str(db_obj.id),
    )
    return db_obj


def update_instance(db: Session, instance_id: int, patch: Dict[str, Any], admin: User) -> ServiceInstance:
    db_obj = db.query(ServiceInstance).filter(ServiceInstance.id == instance_id).first()
    if not db_obj:
        raise HTTPException(status_code=404, detail="서비스 번들을 찾을 수 없습니다.")
    for k, v in patch.items():
        setattr(db_obj, k, v)
        if k == "service_app_ids":
            flag_modified(db_obj, "service_app_ids")
    db.commit()
    db.refresh(db_obj)
    safe_log_audit(
        db=db,
        app_id="services",
        log_type="CHANGE",
        action="SERVICE_INSTANCE_UPDATE",
        title=f"서비스 번들 수정: {db_obj.name} (#{db_obj.id})",
        user=admin,
        resource_type="service_instance",
        resource_id=str(db_obj.id),
    )
    return db_obj


def delete_instance(db: Session, instance_id: int, admin: User) -> None:
    db_obj = db.query(ServiceInstance).filter(ServiceInstance.id == instance_id).first()
    if not db_obj:
        raise HTTPException(status_code=404, detail="서비스 번들을 찾을 수 없습니다.")
    name_snap = db_obj.name
    db.delete(db_obj)
    db.commit()
    safe_log_audit(
        db=db,
        app_id="services",
        log_type="CHANGE",
        action="SERVICE_INSTANCE_DELETE",
        title=f"서비스 번들 삭제: {name_snap} (#{instance_id})",
        user=admin,
        resource_type="service_instance",
        resource_id=str(instance_id),
    )
