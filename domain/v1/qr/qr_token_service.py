"""
============================================================================
[단기 시한부/일회용 QR 토큰 서비스 (domain/v1/qr/qr_token_service.py)]
============================================================================
- Redis 단일 저장소(TTL 자동 만료, 장애 시 Fail-Closed 503) 기반 단기 QR 토큰 발급·검증·폐기
- 1회용 확인(인수인계·본인확인) 및 다중 체크인(교육·회의 출석, 1인 1회 중복방지) 모두 지원
"""

from datetime import datetime
import json
import secrets
from typing import Any, Dict, Optional
from urllib.parse import quote

from fastapi import HTTPException
from sqlalchemy.orm import Session

from core.audit import safe_log_audit
from core.permission import ROOT_RANK, get_user_rank
from core.session_policy import detect_device_category
from models import User
from redis_config import rd

QR_TOKEN_PREFIX = "qr:token:"
MIN_TTL_SECONDS = 30
MAX_TTL_SECONDS = 3600


def _token_key(token: str) -> str:
    return f"{QR_TOKEN_PREFIX}{token.strip()}"


def _load_token_data(token: str) -> tuple[Optional[Dict[str, Any]], int]:
    key = _token_key(token)
    try:
        raw = rd.get(key)
        ttl = rd.ttl(key) if raw is not None else -2
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail="토큰 저장소(Redis)에 연결할 수 없습니다.",
        ) from exc

    if not raw:
        return None, 0
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    try:
        data = json.loads(raw)
    except ValueError:
        return None, 0
    return data, max(0, int(ttl or 0))


def _save_token_data(token: str, data: Dict[str, Any], ttl_seconds: int) -> None:
    key = _token_key(token)
    safe_ttl = max(1, int(ttl_seconds))
    try:
        rd.setex(key, safe_ttl, json.dumps(data, ensure_ascii=False))
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail="토큰 저장소(Redis)에 기록할 수 없습니다.",
        ) from exc


def _sanitize_next_url(raw_url: str) -> str:
    """Open Redirect 방지: 사내 내부 경로(/v1/...)만 이동 대상으로 허용합니다."""
    cleaned = (raw_url or "").strip()
    if not cleaned:
        return ""
    if cleaned.startswith("/v1/") and not cleaned.startswith("//"):
        return cleaned[:200]
    raise HTTPException(status_code=400, detail="이동 경로(next_url)는 사내 경로(/v1/...)만 허용됩니다.")


def issue_qr_token(
    db: Session,
    issuer: User,
    purpose: str = "CHECKIN",
    title: str = "현장 체크인",
    ttl_seconds: int = 180,
    max_uses: int = 1,
    note: str = "",
    require_biometric: bool = False,
    next_url: str = "",
) -> Dict[str, Any]:
    safe_ttl = max(MIN_TTL_SECONDS, min(int(ttl_seconds), MAX_TTL_SECONDS))
    safe_max_uses = max(0, min(int(max_uses), 500))  # 0 = 인당 1회 무제한 체크인
    safe_next_url = _sanitize_next_url(next_url)
    token = secrets.token_urlsafe(18)
    now = datetime.now()

    record: Dict[str, Any] = {
        "token": token,
        "purpose": (purpose or "CHECKIN").strip()[:40],
        "title": (title or "단기 QR 토큰").strip()[:100],
        "note": (note or "").strip()[:200],
        "next_url": safe_next_url,
        "issuer_id": issuer.id,
        "issuer_name": (issuer.real_name or "").strip() or issuer.username,
        "created_at": now.isoformat(),
        "ttl_seconds": safe_ttl,
        "max_uses": safe_max_uses,
        "require_biometric": bool(require_biometric),
        "use_count": 0,
        "status": "ACTIVE",
        "scans": [],
    }
    _save_token_data(token, record, safe_ttl)

    safe_log_audit(
        db=db,
        app_id="qrcode",
        log_type="ACCESS",
        severity="INFO",
        action="QR_TOKEN_ISSUED",
        title=f"단기 QR 토큰 발급: {record['title']} ({safe_ttl}초)",
        user=issuer,
        resource_type="qr_token",
        resource_id=token[:12],
        message=(
            f"목적: {record['purpose']}, 유효시간: {safe_ttl}초, "
            f"최대사용: {'무제한(1인1회)' if safe_max_uses == 0 else f'{safe_max_uses}회'}, "
            f"지문필수: {'예' if require_biometric else '아니오'}"
            + (f", 이동경로: {safe_next_url}" if safe_next_url else "")
        ),
    )

    auto_suffix = "" if require_biometric else "&auto=1"
    next_suffix = f"&next={quote(safe_next_url, safe='')}" if safe_next_url else ""
    return {
        **record,
        "ttl_remaining": safe_ttl,
        "verify_path": f"/v1/pages/qrcode?token={token}{auto_suffix}{next_suffix}",
    }


def get_qr_token_status(token: str) -> Dict[str, Any]:
    data, ttl_remaining = _load_token_data(token)
    if not data:
        return {
            "token": token,
            "status": "EXPIRED",
            "ttl_remaining": 0,
            "use_count": 0,
            "max_uses": 0,
            "scans": [],
        }
    return {
        **data,
        "ttl_remaining": ttl_remaining,
        "verify_path": f"/v1/pages/qrcode?token={token}",
    }


def _consume_biometric_proof(user_id: int, proof: str) -> bool:
    """WebAuthn 지문 검증 직후 Redis에 발급된 60초 1회용 생체 증명을 원자 소비합니다."""
    if not proof or not proof.strip():
        return False
    key = f"biometric:proof:{user_id}"
    try:
        stored = rd.get(key)
        if not stored:
            return False
        if isinstance(stored, bytes):
            stored = stored.decode("utf-8")
        if secrets.compare_digest(str(stored), proof.strip()):
            rd.delete(key)
            return True
    except Exception:
        return False
    return False


def verify_qr_token(
    db: Session,
    token: str,
    scanner: User,
    biometric_proof: Optional[str] = None,
    user_agent: str = "",
) -> Dict[str, Any]:
    data, ttl_remaining = _load_token_data(token)
    if not data or ttl_remaining <= 0:
        raise HTTPException(status_code=410, detail="만료되었거나 존재하지 않는 단기 QR 토큰입니다.")

    if data.get("status") == "CONSUMED":
        raise HTTPException(status_code=409, detail="이미 사용 완료(소진)된 1회용 QR 토큰입니다.")

    scans = list(data.get("scans") or [])
    if any(int(s.get("user_id", -1)) == scanner.id for s in scans):
        raise HTTPException(status_code=409, detail="이미 이 QR 토큰으로 체크인(인증)을 완료했습니다.")

    max_uses = int(data.get("max_uses") or 0)
    use_count = int(data.get("use_count") or 0)
    if max_uses > 0 and use_count >= max_uses:
        raise HTTPException(status_code=409, detail="허용된 최대 사용 횟수에 도달한 QR 토큰입니다.")

    require_bio = bool(data.get("require_biometric"))
    bio_verified = False
    if require_bio:
        if not _consume_biometric_proof(scanner.id, biometric_proof or ""):
            raise HTTPException(
                status_code=403,
                detail="이 QR 토큰은 지문(Passkey) 본인 서명 검증이 필수입니다. 지문 인증 후 다시 시도해 주세요.",
            )
        bio_verified = True

    now_iso = datetime.now().isoformat()
    device_category = detect_device_category(user_agent)
    scanner_entry = {
        "user_id": scanner.id,
        "username": scanner.username,
        "real_name": (scanner.real_name or "").strip() or scanner.username,
        "scanned_at": now_iso,
        "biometric_verified": bio_verified,
        "device_category": device_category,
    }
    scans.insert(0, scanner_entry)
    use_count += 1

    data["scans"] = scans[:200]
    data["use_count"] = use_count
    if max_uses > 0 and use_count >= max_uses:
        data["status"] = "CONSUMED"
        _save_token_data(token, data, max(60, min(ttl_remaining, 120)))
    else:
        _save_token_data(token, data, ttl_remaining)

    token_status = {
        **data,
        "ttl_remaining": ttl_remaining,
    }

    # 🌐 발급자(데스크톱/태블릿)에게 WebSocket으로 실시간 스캔·화면이동 신호 즉시 푸시 (0.1초)
    issuer_id = data.get("issuer_id")
    if issuer_id is not None:
        try:
            from domain.ws.ws_service import manager

            manager.send_to_users_sync(
                [int(issuer_id)],
                {
                    "type": "QR_TOKEN_SCANNED",
                    "token": token,
                    "purpose": data.get("purpose"),
                    "title": data.get("title"),
                    "next_url": data.get("next_url") or "",
                    "scanner": scanner_entry,
                    "token_status": token_status,
                },
            )
        except Exception:
            pass

    safe_log_audit(
        db=db,
        app_id="qrcode",
        log_type="ACCESS",
        severity="INFO",
        action="QR_TOKEN_VERIFIED",
        title=f"단기 QR 토큰 체크인 완료: {data.get('title')}",
        user=scanner,
        resource_type="qr_token",
        resource_id=token[:12],
        message=f"'{scanner_entry['real_name']}'({scanner.username}, {device_category}) 체크인 완료 ({use_count}/{max_uses or '∞'})",
    )

    return {
        "verified": True,
        "message": f"'{data.get('title')}' 인증·체크인이 완료되었습니다.",
        "next_url": data.get("next_url") or "",
        "scanner": scanner_entry,
        "token_status": token_status,
    }


def revoke_qr_token(token: str, actor: User) -> Dict[str, Any]:
    data, _ = _load_token_data(token)
    if not data:
        return {"revoked": True, "already_expired": True}

    if int(data.get("issuer_id", -1)) != actor.id and get_user_rank(actor) < ROOT_RANK:
        raise HTTPException(status_code=403, detail="발급자 본인 또는 최고 관리자만 토큰을 폐기할 수 있습니다.")

    try:
        rd.delete(_token_key(token))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="토큰 폐기 중 Redis 오류가 발생했습니다.") from exc

    return {"revoked": True, "already_expired": False}
