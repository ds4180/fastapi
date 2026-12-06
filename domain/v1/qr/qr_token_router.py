"""
============================================================================
[단기 시한부/일회용 QR 토큰 Thin 라우터 (domain/v1/qr/qr_token_router.py)]
============================================================================
"""

from typing import Optional

from fastapi import APIRouter, Body, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from core.deps import get_current_user
from database import get_db
from domain.v1.qr import qr_token_service
from models import User

router = APIRouter(prefix="/v1/qr/tokens", tags=["QR Short-Lived Tokens"])


class QrTokenIssueReq(BaseModel):
    purpose: str = Field(default="CHECKIN", max_length=40)
    title: str = Field(default="현장 체크인", max_length=100)
    ttl_seconds: int = Field(default=180, ge=30, le=3600)
    max_uses: int = Field(default=1, ge=0, le=500)
    note: str = Field(default="", max_length=200)
    require_biometric: bool = Field(default=False)
    next_url: str = Field(default="", max_length=200)


class QrTokenVerifyReq(BaseModel):
    biometric_proof: Optional[str] = None


@router.post("")
def issue_token(
    payload: QrTokenIssueReq,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """단기 시한부/일회용 QR 토큰 발급"""
    return qr_token_service.issue_qr_token(
        db=db,
        issuer=current_user,
        purpose=payload.purpose,
        title=payload.title,
        ttl_seconds=payload.ttl_seconds,
        max_uses=payload.max_uses,
        note=payload.note,
        require_biometric=payload.require_biometric,
        next_url=payload.next_url,
    )


@router.get("/{token}")
def get_token_status(
    token: str,
    current_user: User = Depends(get_current_user),
):
    """단기 QR 토큰 실시간 상태 · 잔여 TTL · 체크인 명단 조회"""
    return qr_token_service.get_qr_token_status(token)


@router.post("/{token}/verify")
def verify_token(
    token: str,
    request: Request,
    payload: Optional[QrTokenVerifyReq] = Body(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """단기 QR 토큰 스캔 검증, WebSocket 발급자 즉시 알림 및 화면 이어보기 지원"""
    return qr_token_service.verify_qr_token(
        db=db,
        token=token,
        scanner=current_user,
        biometric_proof=payload.biometric_proof if payload else None,
        user_agent=request.headers.get("user-agent", ""),
    )


@router.delete("/{token}")
def revoke_token(
    token: str,
    current_user: User = Depends(get_current_user),
):
    """단기 QR 토큰 즉시 폐기"""
    return qr_token_service.revoke_qr_token(token=token, actor=current_user)
