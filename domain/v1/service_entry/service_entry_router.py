"""
============================================================================
[통합 서비스 앱 공용 라우터 (domain/v1/service_entry/service_entry_router.py)]
============================================================================
- GET    /v1/service-entry/{service_id}/{post_id}
- POST   /v1/service-entry/{service_id}/{post_id}
- DELETE /v1/service-entry/{service_id}/{post_id}
"""

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from core.deps import get_current_user, get_current_user_optional
from database import get_db
from domain.v1.service_entry import service_entry_service
from models import User

router = APIRouter(
    prefix="/v1/service-entry",
    tags=["service_entry"],
)


class ServiceEntryPayload(BaseModel):
    value_str: Optional[str] = None
    value_num: Optional[int] = None
    payload: Optional[Dict[str, Any]] = None


@router.get("/{service_id}/{post_id}")
def get_service_entry(
    service_id: str,
    post_id: int,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional),
):
    return service_entry_service.get_service_entry_summary(
        db=db,
        service_id=service_id,
        post_id=post_id,
        current_user=current_user,
    )


@router.post("/{service_id}/{post_id}")
def upsert_service_entry(
    service_id: str,
    post_id: int,
    body: Optional[ServiceEntryPayload] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return service_entry_service.upsert_service_entry(
        db=db,
        service_id=service_id,
        post_id=post_id,
        current_user=current_user,
        value_str=body.value_str if body else None,
        value_num=body.value_num if body else None,
        payload=body.payload if body else None,
    )


@router.delete("/{service_id}/{post_id}")
def delete_service_entry(
    service_id: str,
    post_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return service_entry_service.delete_service_entry(
        db=db,
        service_id=service_id,
        post_id=post_id,
        current_user=current_user,
    )
