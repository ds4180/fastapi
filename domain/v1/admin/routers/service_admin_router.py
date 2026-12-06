from typing import List

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from core.deps import require_any_app_permission, require_app_permission
from database import get_db
from domain.v1.admin import admin_schema, service_admin_service
from models import User

router = APIRouter()

check_service_admin = require_any_app_permission(["services", "board"], action="read")
check_service_admin_write = require_app_permission("services", action="write")


# 1. Service Registry (대분류)
@router.get("/service-registries", response_model=List[admin_schema.ServiceRegistrySchema])
def list_service_registries(db: Session = Depends(get_db), admin: User = Depends(check_service_admin)):
    return service_admin_service.list_registries(db)


@router.post("/service-registries", response_model=admin_schema.ServiceRegistrySchema)
def create_service_registry(
    data: admin_schema.ServiceRegistryCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(check_service_admin_write),
):
    return service_admin_service.create_registry(db, data.model_dump(), admin)


@router.put("/service-registries/{registry_id}", response_model=admin_schema.ServiceRegistrySchema)
def update_service_registry(
    registry_id: str,
    data: admin_schema.ServiceRegistryUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(check_service_admin_write),
):
    return service_admin_service.update_registry(db, registry_id, data.model_dump(exclude_unset=True), admin)


@router.delete("/service-registries/{registry_id}")
def delete_service_registry(
    registry_id: str,
    db: Session = Depends(get_db),
    admin: User = Depends(check_service_admin_write),
):
    service_admin_service.delete_registry(db, registry_id, admin)
    return {"message": "success"}


# 2. Service Engine (컴포넌트 버전)
@router.get("/service-engines", response_model=List[admin_schema.ServiceEngineSchema])
def list_service_engines(db: Session = Depends(get_db), admin: User = Depends(check_service_admin)):
    return service_admin_service.list_engines(db)


@router.post("/service-engines", response_model=admin_schema.ServiceEngineSchema)
def create_service_engine(
    data: admin_schema.ServiceEngineCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(check_service_admin_write),
):
    return service_admin_service.create_engine(db, data.model_dump(), admin)


@router.put("/service-engines/{engine_id}", response_model=admin_schema.ServiceEngineSchema)
def update_service_engine(
    engine_id: str,
    data: admin_schema.ServiceEngineUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(check_service_admin_write),
):
    return service_admin_service.update_engine(db, engine_id, data.model_dump(exclude_unset=True), admin)


@router.delete("/service-engines/{engine_id}")
def delete_service_engine(
    engine_id: str,
    db: Session = Depends(get_db),
    admin: User = Depends(check_service_admin_write),
):
    service_admin_service.delete_engine(db, engine_id, admin)
    return {"message": "success"}


# 3. Service App (원자적 인스턴스)
@router.get("/service-apps", response_model=List[admin_schema.ServiceAppSchema])
def list_service_apps(db: Session = Depends(get_db), admin: User = Depends(check_service_admin)):
    return service_admin_service.list_apps(db)


@router.post("/service-apps", response_model=admin_schema.ServiceAppSchema)
def create_service_app(
    data: admin_schema.ServiceAppCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(check_service_admin_write),
):
    return service_admin_service.create_app(db, data.model_dump(), admin)


@router.put("/service-apps/{app_id}", response_model=admin_schema.ServiceAppSchema)
def update_service_app(
    app_id: int,
    data: admin_schema.ServiceAppUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(check_service_admin_write),
):
    return service_admin_service.update_app(db, app_id, data.model_dump(exclude_unset=True), admin)


@router.delete("/service-apps/{app_id}")
def delete_service_app(
    app_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(check_service_admin_write),
):
    service_admin_service.delete_app(db, app_id, admin)
    return {"message": "success"}


# 4. Service Instance (번들)
@router.get("/service-instances", response_model=List[admin_schema.ServiceInstanceSchema])
def list_service_instances(db: Session = Depends(get_db), admin: User = Depends(check_service_admin)):
    return service_admin_service.list_instances(db)


@router.post("/service-instances", response_model=admin_schema.ServiceInstanceSchema)
def create_service_instance(
    data: admin_schema.ServiceInstanceCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(check_service_admin_write),
):
    return service_admin_service.create_instance(db, data.model_dump(), admin)


@router.put("/service-instances/{instance_id}", response_model=admin_schema.ServiceInstanceSchema)
def update_service_instance(
    instance_id: int,
    data: admin_schema.ServiceInstanceUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(check_service_admin_write),
):
    return service_admin_service.update_instance(db, instance_id, data.model_dump(exclude_unset=True), admin)


@router.delete("/service-instances/{instance_id}")
def delete_service_instance(
    instance_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(check_service_admin_write),
):
    service_admin_service.delete_instance(db, instance_id, admin)
    return {"message": "success"}
