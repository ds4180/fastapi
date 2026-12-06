"""
============================================================================
[통합 서비스 원장 정책 상수 및 공용 도메인 헬퍼 (domain/v1/service_entry/service_entry_config.py)]
============================================================================
- 생체인증 유효 창(120초), 결재/신고/명단 관리자 최소 랭크 등 보안·정책 상수 단일화(SSOT)
- WebAuthn 최근 인증 교차 검증 및 활성 대상자(미서명/미열람 모수) 산출 공용 헬퍼
"""

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Set

from fastapi import HTTPException
from sqlalchemy.orm import Session, joinedload

from core.permission import can_access_board, can_access_page
from models import BiometricAuthLog, User, UserProfile

# 정책 상수 (SSOT)
BIOMETRIC_VERIFY_WINDOW_SEC = 120
DEFAULT_APPROVE_MIN_RANK = 4
REPORT_ADMIN_MIN_RANK = 4
CONFIRMER_ADMIN_MIN_RANK = 8
MAX_ENTRY_KEY_LENGTH = 120

SUPPORTED_POST_SERVICE_IDS: Set[str] = {
    "reaction",
    "read_receipt",
    "signature",
    "attendance",
    "vote",
    "approval",
    "rating",
    "checklist",
    "bookmark",
    "subscribe",
    "share",
    "report",
}

SUPPORTED_PAGE_WIDGET_SERVICES: Set[str] = {
    "confirm",
    "approval",
    "reaction",
    "attendance",
    "vote",
    "rating",
    "bookmark",
    "subscribe",
    "share",
    "report",
}


def verify_recent_biometric_auth(
    db: Session,
    user_id: int,
    requested_device_name: Optional[str] = None,
    window_sec: int = BIOMETRIC_VERIFY_WINDOW_SEC,
) -> Optional[str]:
    """최근 window_sec 이내 WebAuthn 지문 서명 SUCCESS 이력을 서버측에서 교차 검증합니다."""
    cutoff = datetime.now() - timedelta(seconds=window_sec)
    recent_bio = (
        db.query(BiometricAuthLog)
        .filter(
            BiometricAuthLog.user_id == user_id,
            BiometricAuthLog.status == "SUCCESS",
            BiometricAuthLog.created_at >= cutoff,
        )
        .order_by(BiometricAuthLog.created_at.desc())
        .first()
    )
    if not recent_bio:
        raise HTTPException(
            status_code=403,
            detail="유효한 지문인식 서명 기록이 확인되지 않았습니다. 지문 인증을 다시 진행해 주세요.",
        )
    device_name = (requested_device_name or "").strip() or None
    if not device_name and recent_bio.device_name:
        device_name = recent_bio.device_name
    return device_name


def get_eligible_target_users(
    db: Session,
    exclude_user_ids: Set[int],
    host_obj: Any = None,
    host_type: str = "post",
) -> List[Dict[str, Any]]:
    """
    미서명자 / 미열람자 모수 산출 공용 헬퍼:
    - 활성(is_active=True) 및 정회원(rank_level >= 1) 계정만 포함
    - 호스트(BoardConfig / Page)가 전달된 경우 해당 호스트 읽기 권한이 있는 사용자만 포함
    """
    q = (
        db.query(User)
        .join(UserProfile, User.id == UserProfile.user_id)
        .options(joinedload(User.profile))
        .filter(
            UserProfile.is_active == True,
            UserProfile.rank_level >= 1,
        )
    )
    if exclude_user_ids:
        q = q.filter(~User.id.in_(exclude_user_ids))

    candidates = q.order_by(User.id.asc()).all()
    results: List[Dict[str, Any]] = []
    for u in candidates:
        if host_obj is not None:
            if host_type == "post" and not can_access_board(u, host_obj, action="read"):
                continue
            if host_type == "page" and not can_access_page(u, host_obj, action="read"):
                continue
        results.append(
            {
                "user_id": u.id,
                "username": u.username,
                "real_name": u.real_name,
                "display_name": u.real_name or u.username,
            }
        )
    return results
