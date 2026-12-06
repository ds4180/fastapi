"""
============================================================================
[생체 인증 / WebAuthn Passkey 비즈니스 서비스 (domain/v1/biometric/biometric_service.py)]
============================================================================
- Passkey 등록/검증/목록/이름변경/해지 및 감사 로그 기록을 담당합니다.
- WebAuthn Challenge는 Redis 단일 저장소(TTL 300초, 원자적 GETDEL)로만 관리합니다.
  (멀티 워커 간 정합성 깨짐을 유발하는 프로세스 내 인메모리 폴백 제거)
"""

from datetime import datetime
import json
import os
import secrets
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from fastapi import HTTPException, Request
from sqlalchemy.orm import Session
import webauthn
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.structs import (
    AuthenticatorAttachment,
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from core.session import get_client_ip
from models import BiometricAuthLog, User, UserPasskey
from redis_config import rd

CHALLENGE_TTL_SEC = 300
DEFAULT_WEBAUTHN_HOSTS = {"jeju.live", "www.jeju.live", "dev.jeju.live", "localhost", "127.0.0.1"}


def _get_allowed_hosts() -> set[str]:
    env_hosts = os.getenv("ALLOWED_WEBAUTHN_HOSTS", "").strip()
    if not env_hosts:
        return DEFAULT_WEBAUTHN_HOSTS
    return {h.strip().lower() for h in env_hosts.split(",") if h.strip()}


def save_challenge(purpose: str, user_id: int, challenge_bytes: bytes) -> None:
    """WebAuthn Challenge를 Redis에 300초 TTL로 저장합니다. Redis 장애 시 Fail-Closed(503)."""
    challenge_b64 = bytes_to_base64url(challenge_bytes)
    key = f"webauthn:challenge:{purpose}:{user_id}"
    try:
        rd.setex(key, CHALLENGE_TTL_SEC, challenge_b64)
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail="인증 세션 저장소(Redis)에 연결할 수 없어 생체 인증을 시작할 수 없습니다.",
        ) from exc


def pop_challenge(purpose: str, user_id: int) -> Optional[bytes]:
    """Redis에서 Challenge를 단일 원자적 GETDEL로 꺼냅니다 (Replay Race Condition 차단)."""
    key = f"webauthn:challenge:{purpose}:{user_id}"
    try:
        val = rd.getdel(key) if hasattr(rd, "getdel") else None
        if val is None and not hasattr(rd, "getdel"):
            val = rd.get(key)
            if val:
                rd.delete(key)
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail="인증 세션 저장소(Redis) 조회에 실패했습니다.",
        ) from exc

    if not val:
        return None
    if isinstance(val, bytes):
        val = val.decode("utf-8")
    return base64url_to_bytes(val)


def resolve_rp_and_origin(request: Request) -> tuple[str, str]:
    """접속 Origin/Host 화이트리스트를 검증하고 (rp_id, expected_origin)을 반환합니다."""
    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    if not origin:
        proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip()
        host = (
            request.headers.get("x-forwarded-host")
            or request.headers.get("host")
            or request.url.netloc
            or "localhost"
        ).split(",")[0].strip()
        origin = f"{proto}://{host}"

    parsed = urlparse(origin)
    hostname = (parsed.hostname or "localhost").lower()
    if hostname not in _get_allowed_hosts():
        raise HTTPException(status_code=400, detail=f"허용되지 않은 WebAuthn Origin 도메인입니다: {hostname}")

    if hostname in ("jeju.live", "www.jeju.live"):
        rp_id = "jeju.live"
    elif hostname == "dev.jeju.live":
        rp_id = "dev.jeju.live"
    else:
        rp_id = "localhost"
    return rp_id, origin


def _add_log(
    db: Session,
    user_id: int,
    action: str,
    status: str,
    request: Request,
    credential_id: Optional[str] = None,
    device_name: Optional[str] = None,
    detail: Optional[str] = None,
) -> None:
    db.add(
        BiometricAuthLog(
            user_id=user_id,
            credential_id=credential_id,
            action=action,
            status=status,
            device_name=device_name,
            ip_address=get_client_ip(request),
            detail=detail[:255] if detail else None,
        )
    )


def list_user_passkeys_and_logs(db: Session, user: User, request: Request) -> Dict[str, Any]:
    rp_id, origin = resolve_rp_and_origin(request)
    passkeys = (
        db.query(UserPasskey)
        .filter(UserPasskey.user_id == user.id, UserPasskey.is_active == True)
        .order_by(UserPasskey.created_at.desc())
        .all()
    )
    logs = (
        db.query(BiometricAuthLog)
        .filter(BiometricAuthLog.user_id == user.id)
        .order_by(BiometricAuthLog.created_at.desc())
        .limit(30)
        .all()
    )
    return {
        "rp_id": rp_id,
        "origin": origin,
        "passkeys": [
            {
                "id": p.id,
                "credential_id": p.credential_id,
                "device_name": p.device_name,
                "sign_count": p.sign_count,
                "transports": p.transports or [],
                "last_used_at": p.last_used_at.isoformat() if p.last_used_at else None,
                "created_at": p.created_at.isoformat() if p.created_at else None,
            }
            for p in passkeys
        ],
        "logs": [
            {
                "id": l.id,
                "action": l.action,
                "status": l.status,
                "device_name": l.device_name,
                "ip_address": l.ip_address,
                "detail": l.detail,
                "created_at": l.created_at.isoformat() if l.created_at else None,
            }
            for l in logs
        ],
    }


def create_registration_options(db: Session, user: User, request: Request) -> Dict[str, Any]:
    rp_id, _ = resolve_rp_and_origin(request)
    existing = (
        db.query(UserPasskey)
        .filter(UserPasskey.user_id == user.id, UserPasskey.is_active == True)
        .all()
    )
    exclude_credentials: List[PublicKeyCredentialDescriptor] = []
    for item in existing:
        try:
            exclude_credentials.append(
                PublicKeyCredentialDescriptor(id=base64url_to_bytes(item.credential_id))
            )
        except Exception:
            continue

    options = webauthn.generate_registration_options(
        rp_id=rp_id,
        rp_name="Jeju.live 통합 관제",
        user_id=str(user.id).encode("utf-8"),
        user_name=user.username,
        user_display_name=user.real_name or user.username,
        exclude_credentials=exclude_credentials,
        authenticator_selection=AuthenticatorSelectionCriteria(
            authenticator_attachment=AuthenticatorAttachment.PLATFORM,
            resident_key=ResidentKeyRequirement.PREFERRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
    )
    save_challenge("register", user.id, options.challenge)
    return json.loads(webauthn.options_to_json(options))


def verify_and_save_registration(
    db: Session,
    user: User,
    request: Request,
    credential: dict,
    device_name_raw: Optional[str] = None,
) -> Dict[str, Any]:
    rp_id, origin = resolve_rp_and_origin(request)
    expected_challenge = pop_challenge("register", user.id)
    if not expected_challenge:
        raise HTTPException(status_code=400, detail="등록 세션(Challenge)이 만료되었습니다. 다시 시도해 주세요.")

    try:
        verification = webauthn.verify_registration_response(
            credential=credential,
            expected_challenge=expected_challenge,
            expected_origin=origin,
            expected_rp_id=rp_id,
            require_user_verification=True,
        )
    except Exception as e:
        _add_log(db, user.id, "REGISTER", "FAILED", request, detail=f"등록 검증 실패: {e}")
        db.commit()
        raise HTTPException(status_code=400, detail=f"지문 등록 검증 실패: {e}")

    cred_id_b64 = bytes_to_base64url(verification.credential_id)
    pub_key_b64 = bytes_to_base64url(verification.credential_public_key)
    transports = credential.get("response", {}).get("transports") or ["internal"]
    device_name = (device_name_raw or "").strip() or "내 생체인증 기기"

    existing = db.query(UserPasskey).filter(UserPasskey.credential_id == cred_id_b64).first()
    if existing:
        if existing.user_id != user.id:
            raise HTTPException(status_code=409, detail="이미 다른 계정에 등록된 보안 열쇠입니다.")
        existing.public_key = pub_key_b64
        existing.sign_count = verification.sign_count
        existing.device_name = device_name
        existing.transports = transports
        existing.is_active = True
        passkey = existing
    else:
        passkey = UserPasskey(
            user_id=user.id,
            credential_id=cred_id_b64,
            public_key=pub_key_b64,
            sign_count=verification.sign_count,
            device_name=device_name,
            transports=transports,
            aaguid=str(verification.aaguid) if getattr(verification, "aaguid", None) else None,
        )
        db.add(passkey)

    _add_log(
        db,
        user.id,
        "REGISTER",
        "SUCCESS",
        request,
        credential_id=cred_id_b64,
        device_name=device_name,
        detail=f"Passkey 등록 완료 ({rp_id})",
    )
    db.commit()
    db.refresh(passkey)

    return {
        "verified": True,
        "passkey": {
            "id": passkey.id,
            "credential_id": passkey.credential_id,
            "device_name": passkey.device_name,
            "sign_count": passkey.sign_count,
            "created_at": passkey.created_at.isoformat() if passkey.created_at else None,
        },
    }


def create_authentication_options(db: Session, user: User, request: Request) -> Dict[str, Any]:
    rp_id, _ = resolve_rp_and_origin(request)
    passkeys = (
        db.query(UserPasskey)
        .filter(UserPasskey.user_id == user.id, UserPasskey.is_active == True)
        .all()
    )
    if not passkeys:
        raise HTTPException(status_code=404, detail="등록된 Passkey 기기가 없습니다. 먼저 기기를 등록해 주세요.")

    allow_credentials: List[PublicKeyCredentialDescriptor] = []
    for pk in passkeys:
        try:
            transports = []
            for t in (pk.transports or []):
                try:
                    transports.append(AuthenticatorTransport(t))
                except Exception:
                    continue
            allow_credentials.append(
                PublicKeyCredentialDescriptor(
                    id=base64url_to_bytes(pk.credential_id),
                    transports=transports or None,
                )
            )
        except Exception:
            continue

    options = webauthn.generate_authentication_options(
        rp_id=rp_id,
        allow_credentials=allow_credentials,
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    save_challenge("auth", user.id, options.challenge)
    return json.loads(webauthn.options_to_json(options))


def verify_authentication_credential(
    db: Session,
    user: User,
    request: Request,
    credential: dict,
    action: Optional[str] = "VERIFY",
    detail: Optional[str] = None,
) -> Dict[str, Any]:
    rp_id, origin = resolve_rp_and_origin(request)
    expected_challenge = pop_challenge("auth", user.id)
    if not expected_challenge:
        raise HTTPException(status_code=400, detail="인증 세션(Challenge)이 만료되었습니다. 다시 시도해 주세요.")

    raw_id = credential.get("id") or credential.get("rawId")
    passkey = (
        db.query(UserPasskey)
        .filter(
            UserPasskey.user_id == user.id,
            UserPasskey.credential_id == raw_id,
            UserPasskey.is_active == True,
        )
        .first()
    )
    action_name = action or "VERIFY"
    if not passkey:
        _add_log(db, user.id, action_name, "FAILED", request, detail="등록되지 않은 보안 열쇠")
        db.commit()
        raise HTTPException(status_code=404, detail="현재 계정에 등록된 Passkey를 찾을 수 없습니다.")

    try:
        verification = webauthn.verify_authentication_response(
            credential=credential,
            expected_challenge=expected_challenge,
            expected_rp_id=rp_id,
            expected_origin=origin,
            credential_public_key=base64url_to_bytes(passkey.public_key),
            credential_current_sign_count=passkey.sign_count,
            require_user_verification=True,
        )
    except Exception as e:
        _add_log(
            db,
            user.id,
            action_name,
            "FAILED",
            request,
            credential_id=passkey.credential_id,
            device_name=passkey.device_name,
            detail=f"서명 검증 실패: {e}",
        )
        db.commit()
        raise HTTPException(status_code=400, detail=f"지문 서명 검증 실패: {e}")

    passkey.sign_count = verification.new_sign_count
    passkey.last_used_at = datetime.now()

    _add_log(
        db,
        user.id,
        action_name,
        "SUCCESS",
        request,
        credential_id=passkey.credential_id,
        device_name=passkey.device_name,
        detail=detail or f"Passkey 서명 검증 통과 (누적 {passkey.sign_count}회)",
    )
    db.commit()

    # 🛡️ 단기 QR + 지문 2중 승인 연동용 60초 1회용 생체 증명 토큰 발급 (Redis)
    biometric_proof = secrets.token_urlsafe(18)
    try:
        rd.setex(f"biometric:proof:{user.id}", 60, biometric_proof)
    except Exception:
        biometric_proof = ""

    return {
        "verified": True,
        "device_name": passkey.device_name,
        "sign_count": passkey.sign_count,
        "credential_id": passkey.credential_id,
        "biometric_proof": biometric_proof,
    }


def rename_passkey(db: Session, user: User, passkey_id: int, device_name_raw: str) -> Dict[str, Any]:
    passkey = (
        db.query(UserPasskey)
        .filter(UserPasskey.id == passkey_id, UserPasskey.user_id == user.id, UserPasskey.is_active == True)
        .first()
    )
    if not passkey:
        raise HTTPException(status_code=404, detail="등록된 기기를 찾을 수 없습니다.")

    new_name = device_name_raw.strip()
    if not new_name:
        raise HTTPException(status_code=400, detail="기기 이름을 입력해 주세요.")
    passkey.device_name = new_name[:120]
    db.commit()
    return {"id": passkey.id, "device_name": passkey.device_name}


def delete_passkey(db: Session, user: User, request: Request, passkey_id: int) -> Dict[str, Any]:
    passkey = (
        db.query(UserPasskey)
        .filter(UserPasskey.id == passkey_id, UserPasskey.user_id == user.id, UserPasskey.is_active == True)
        .first()
    )
    if not passkey:
        raise HTTPException(status_code=404, detail="등록된 기기를 찾을 수 없습니다.")

    device_name = passkey.device_name
    cred_id = passkey.credential_id
    db.delete(passkey)
    _add_log(
        db,
        user.id,
        "REVOKE",
        "SUCCESS",
        request,
        credential_id=cred_id,
        device_name=device_name,
        detail="보안 기기 해지 및 삭제",
    )
    db.commit()
    return {"deleted": True}


def record_coop_log(
    db: Session,
    user: User,
    request: Request,
    action: str,
    status: str,
    device_name: Optional[str] = None,
    detail: Optional[str] = None,
) -> Dict[str, Any]:
    _add_log(
        db,
        user.id,
        action[:30],
        status[:20],
        request,
        device_name=device_name,
        detail=detail,
    )
    db.commit()
    return {"logged": True}
