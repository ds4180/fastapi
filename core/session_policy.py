"""
============================================================================
[세션 정책 · IP · 쿠키 · 무차별 대입 방어 (core/session_policy.py)]
============================================================================
- 세션 유효 기간, 쿠키 보안 속성, 클라이언트 IP 추출, 기기 판별,
  Redis 기반 로그인 실패 횟수 제한(Brute-Force Lockout) 정책을 담당합니다.
"""

from datetime import datetime, timedelta
import logging
from typing import Callable, Optional, Tuple

from fastapi import Request, Response
from redis.exceptions import RedisError
from sqlalchemy.orm import Session

from core.audit import safe_log_audit
from core.config import settings
from models import User, UserSession
from redis_config import rd as default_rd

logger = logging.getLogger("core.session.policy")

SESSION_EXPIRE_DAYS = settings.REFRESH_TOKEN_EXPIRE_DAYS
SESSION_EXPIRE_SECONDS = 60 * 60 * 24 * SESSION_EXPIRE_DAYS
ACTIVITY_UPDATE_INTERVAL_SECONDS = 300
SESSION_CACHE_PREFIX = "session:cache:"


def get_client_ip(request: Optional[Request]) -> str:
    """프록시(Cloudflare Tunnel / Nginx / SSR) 투과 실제 클라이언트 IP 추출."""
    if request is None:
        return "unknown"

    cf_ip = request.headers.get("cf-connecting-ip")
    if cf_ip and cf_ip.strip():
        return cf_ip.strip()

    x_real_ip = request.headers.get("x-real-ip")
    if x_real_ip and x_real_ip.strip():
        return x_real_ip.strip()

    xff = request.headers.get("x-forwarded-for")
    if xff:
        first_ip = xff.split(",")[0].strip()
        if first_ip:
            return first_ip

    if request.client and request.client.host:
        return request.client.host

    return "unknown"


def is_cookie_secure(request: Optional[Request] = None) -> bool:
    """session_id 쿠키 Secure 플래그 부여 여부 판별."""
    if settings.COOKIE_SECURE:
        return True
    if request is None:
        return False
    proto_header = request.headers.get("x-forwarded-proto", "")
    if proto_header:
        first_proto = proto_header.split(",")[0].strip().lower()
        if first_proto == "https":
            return True
    scheme = getattr(getattr(request, "url", None), "scheme", "") or ""
    return scheme.lower() == "https"


def set_session_cookie(
    response: Response,
    session_id: str,
    request: Optional[Request] = None,
    max_age: int = SESSION_EXPIRE_SECONDS,
) -> None:
    """로그인 및 슬라이딩 윈도우 공통 session_id 쿠키 발급."""
    response.set_cookie(
        key="session_id",
        value=session_id,
        httponly=True,
        max_age=max_age,
        samesite="lax",
        secure=is_cookie_secure(request),
        path="/",
    )


def clear_session_cookie(response: Response, request: Optional[Request] = None) -> None:
    """발급 당시와 동일한 속성으로 session_id 쿠키 삭제."""
    response.delete_cookie(
        key="session_id",
        path="/",
        secure=is_cookie_secure(request),
        httponly=True,
        samesite="lax",
    )


def detect_device_category(user_agent: str) -> str:
    """User-Agent 기반 기기 카테고리(MOBILE / DESKTOP) 판별."""
    ua = (user_agent or "").lower()
    if any(keyword in ua for keyword in ("mobi", "android", "iphone", "ipad")):
        return "MOBILE"
    return "DESKTOP"


def is_browser_user_agent(user_agent: str) -> bool:
    """기기 바인딩 검증 대상인 실제 브라우저 User-Agent 여부 판별."""
    ua = (user_agent or "").lower()
    return bool(ua and any(tok in ua for tok in ("mozilla/", "mobi", "iphone", "android")))


def is_session_inactive_expired(db_session: UserSession, now: datetime) -> bool:
    """최근 활동 시각(없으면 로그인 시각) 기준 비활동 만료 초과 여부."""
    ref_time = db_session.last_activity or db_session.login_at
    return bool(ref_time and (now - ref_time) > timedelta(days=SESSION_EXPIRE_DAYS))


def _get_login_fail_keys(username: str, ip_address: str) -> Tuple[str, str]:
    normalized_user = (username or "anonymous").strip().lower()
    normalized_ip = (ip_address or "unknown").strip()
    return (
        f"login_fail:user:{normalized_user}:{normalized_ip}",
        f"login_fail:ip:{normalized_ip}",
    )


def check_login_rate_limit(
    username: str,
    ip_address: str,
    rd_client=None,
) -> Optional[int]:
    """로그인 시도 전 계정+IP 또는 단일 IP 잠금 여부 검사. 잠금 시 잔여 초 반환."""
    client = rd_client if rd_client is not None else default_rd
    user_key, ip_key = _get_login_fail_keys(username, ip_address)
    try:
        ip_fails_raw = client.get(ip_key)
        if ip_fails_raw and int(ip_fails_raw) >= settings.LOGIN_IP_MAX_ATTEMPTS:
            ttl = client.ttl(ip_key)
            return ttl if ttl and ttl > 0 else settings.LOGIN_IP_LOCKOUT_SECONDS

        user_fails_raw = client.get(user_key)
        if user_fails_raw and int(user_fails_raw) >= settings.LOGIN_MAX_ATTEMPTS:
            ttl = client.ttl(user_key)
            return ttl if ttl and ttl > 0 else settings.LOGIN_LOCKOUT_SECONDS
    except RedisError as redis_err:
        logger.warning(f"⚠️ [Login RateLimit] Redis 조회 실패, 잠금 검사 안전 우회: {redis_err}")

    return None


def record_login_failure(
    db: Session,
    username: str,
    ip_address: str,
    user: Optional[User] = None,
    user_agent: str = "",
    rd_client=None,
    audit_fn: Callable = safe_log_audit,
) -> Tuple[int, Optional[int]]:
    """로그인 실패 카운터 증가 및 임계치 도달 시 SECURITY 감사로그 발행."""
    client = rd_client if rd_client is not None else default_rd
    user_key, ip_key = _get_login_fail_keys(username, ip_address)
    user_attempts = 1
    ip_attempts = 1
    lockout_seconds: Optional[int] = None

    try:
        user_attempts = int(client.incr(user_key))
        if user_attempts == 1:
            client.expire(user_key, settings.LOGIN_LOCKOUT_SECONDS)

        ip_attempts = int(client.incr(ip_key))
        if ip_attempts == 1:
            client.expire(ip_key, settings.LOGIN_IP_LOCKOUT_SECONDS)

        if ip_attempts >= settings.LOGIN_IP_MAX_ATTEMPTS:
            ttl = client.ttl(ip_key)
            lockout_seconds = ttl if ttl and ttl > 0 else settings.LOGIN_IP_LOCKOUT_SECONDS
        elif user_attempts >= settings.LOGIN_MAX_ATTEMPTS:
            ttl = client.ttl(user_key)
            lockout_seconds = ttl if ttl and ttl > 0 else settings.LOGIN_LOCKOUT_SECONDS
    except RedisError as redis_err:
        logger.warning(f"⚠️ [Login RateLimit] Redis 실패 카운터 기록 오류: {redis_err}")

    if user_attempts == settings.LOGIN_MAX_ATTEMPTS or ip_attempts == settings.LOGIN_IP_MAX_ATTEMPTS:
        audit_fn(
            db=db,
            app_id="auth",
            log_type="SECURITY",
            severity="CRITICAL",
            action="LOGIN_LOCKOUT",
            title=f"무차별 로그인 시도 차단 (계정: {username}, IP: {ip_address})",
            user=user,
            message=(
                f"연속 로그인 실패 임계치 도달(계정 {user_attempts}회 / IP {ip_attempts}회)로 "
                f"{lockout_seconds or settings.LOGIN_LOCKOUT_SECONDS}초간 로그인이 일시 차단되었습니다."
            ),
            ip_address=ip_address,
            metadata={
                "attempted_username": username,
                "user_attempts": user_attempts,
                "ip_attempts": ip_attempts,
                "lockout_seconds": lockout_seconds or settings.LOGIN_LOCKOUT_SECONDS,
                "user_agent": (user_agent or "")[:200],
            },
        )
    elif user_attempts < settings.LOGIN_MAX_ATTEMPTS:
        audit_fn(
            db=db,
            app_id="auth",
            log_type="ACCESS",
            severity="WARN",
            action="LOGIN_FAILED",
            title=f"로그인 실패 ({user_attempts}/{settings.LOGIN_MAX_ATTEMPTS}): {username}",
            user=user,
            message="비밀번호가 일치하지 않거나 존재하지 않는 계정입니다.",
            ip_address=ip_address,
            metadata={
                "attempted_username": username,
                "attempt_count": user_attempts,
                "max_attempts": settings.LOGIN_MAX_ATTEMPTS,
                "user_agent": (user_agent or "")[:200],
            },
        )

    return user_attempts, lockout_seconds


def clear_login_failures(username: str, ip_address: str, rd_client=None) -> None:
    """정상 로그인 성공 시 계정+IP 실패 카운터 초기화 (IP 전역 카운터는 유지)."""
    client = rd_client if rd_client is not None else default_rd
    user_key, _ = _get_login_fail_keys(username, ip_address)
    try:
        client.delete(user_key)
    except RedisError as redis_err:
        logger.warning(f"⚠️ [Login RateLimit] Redis 실패 카운터 초기화 오류: {redis_err}")
