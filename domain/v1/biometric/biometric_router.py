"""
============================================================================
[생체 인증 / WebAuthn Passkey Thin 라우터 (domain/v1/biometric/biometric_router.py)]
============================================================================
- 비즈니스 로직 및 DB 처리는 `biometric_service.py`에 전담 위임합니다.
"""

from typing import Optional

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from core.deps import get_current_user
from database import get_db
from domain.v1.biometric import biometric_service
from models import User

router = APIRouter(
    prefix="/v1/biometric",
    tags=["Biometric"],
)


class RegisterVerifyPayload(BaseModel):
    credential: dict
    device_name: Optional[str] = None


class AuthVerifyPayload(BaseModel):
    credential: dict
    action: Optional[str] = "VERIFY"
    detail: Optional[str] = None


class PasskeyUpdatePayload(BaseModel):
    device_name: str


class CoopLogPayload(BaseModel):
    action: str
    status: str
    detail: Optional[str] = None
    device_name: Optional[str] = None


@router.get("/passkeys")
def get_my_passkeys(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return biometric_service.list_user_passkeys_and_logs(db, current_user, request)


@router.post("/register/options")
def get_registration_options(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return biometric_service.create_registration_options(db, current_user, request)


@router.post("/register/verify")
def verify_registration(
    payload: RegisterVerifyPayload,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return biometric_service.verify_and_save_registration(
        db=db,
        user=current_user,
        request=request,
        credential=payload.credential,
        device_name_raw=payload.device_name,
    )


@router.post("/authenticate/options")
def get_authentication_options(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return biometric_service.create_authentication_options(db, current_user, request)


@router.post("/authenticate/verify")
def verify_authentication(
    payload: AuthVerifyPayload,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return biometric_service.verify_authentication_credential(
        db=db,
        user=current_user,
        request=request,
        credential=payload.credential,
        action=payload.action,
        detail=payload.detail,
    )


@router.patch("/passkeys/{passkey_id}")
def update_passkey_name(
    passkey_id: int,
    payload: PasskeyUpdatePayload,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return biometric_service.rename_passkey(db, current_user, passkey_id, payload.device_name)


@router.delete("/passkeys/{passkey_id}")
def revoke_passkey(
    passkey_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return biometric_service.delete_passkey(db, current_user, request, passkey_id)


@router.post("/coop/log")
def log_coop_event(
    payload: CoopLogPayload,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return biometric_service.record_coop_log(
        db=db,
        user=current_user,
        request=request,
        action=payload.action,
        status=payload.status,
        device_name=payload.device_name,
        detail=payload.detail,
    )
