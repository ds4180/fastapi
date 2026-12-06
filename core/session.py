"""
============================================================================
[백엔드 실시간 세션 생명주기 엔진 (core/session.py)]
============================================================================
- 정책/쿠키/IP/Rate-Limit은 `core/session_policy.py`
- Redis 캐시/자가치유 저장소는 `core/session_store.py`
- 이 모듈은 세션 발급(create), 검증(validate), 종료(terminate), 만료 동기화(sync)
  생명주기 오케스트레이션에 집중합니다.
"""

from datetime import datetime
import logging
from typing import Iterable, Optional, Tuple
import uuid

from fastapi import Request
from redis.exceptions import RedisError
from sqlalchemy.orm import Session, joinedload

from core.audit import safe_log_audit
from core.session_policy import (
    ACTIVITY_UPDATE_INTERVAL_SECONDS,
    SESSION_CACHE_PREFIX,
    SESSION_EXPIRE_DAYS,
    SESSION_EXPIRE_SECONDS,
    check_login_rate_limit as _check_login_rate_limit,
    clear_login_failures as _clear_login_failures,
    clear_session_cookie,
    detect_device_category,
    get_client_ip,
    is_browser_user_agent,
    is_cookie_secure,
    is_session_inactive_expired,
    record_login_failure as _record_login_failure,
    set_session_cookie,
)
from core.session_store import (
    ensure_redis_session,
    hydrate_cached_user,
    invalidate_session_cache as _invalidate_session_cache,
    invalidate_user_session_caches as _invalidate_user_session_caches,
    load_session_cache,
    remove_redis_session_key,
    save_session_cache,
    session_set_key,
)
from models import User, UserSession
from redis_config import rd

logger = logging.getLogger("core.session")


def invalidate_session_cache(session_ids: Iterable[str]) -> None:
    _invalidate_session_cache(session_ids, rd_client=rd)


def invalidate_user_session_caches(db: Session, user_id: Optional[int] = None) -> None:
    _invalidate_user_session_caches(db, user_id=user_id, rd_client=rd)


def check_login_rate_limit(username: str, ip_address: str) -> Optional[int]:
    return _check_login_rate_limit(username, ip_address, rd_client=rd)


def record_login_failure(
    db: Session,
    username: str,
    ip_address: str,
    user: Optional[User] = None,
    user_agent: str = "",
) -> Tuple[int, Optional[int]]:
    return _record_login_failure(
        db=db,
        username=username,
        ip_address=ip_address,
        user=user,
        user_agent=user_agent,
        rd_client=rd,
        audit_fn=safe_log_audit,
    )


def clear_login_failures(username: str, ip_address: str) -> None:
    _clear_login_failures(username, ip_address, rd_client=rd)


def _close_ws_sessions(session_ids: Iterable[str]) -> None:
    try:
        from domain.ws.ws_service import manager

        manager.schedule_close_by_session_ids(session_ids, code=1008)
    except Exception:
        pass


def create_user_session(db: Session, user: User, request: Request) -> str:
    """신규 세션 발급 (Session Fixation 방어 + 동일 기기 기존 세션 강제 종료 + DB/Redis 이중 저장)."""
    user_agent = request.headers.get("user-agent", "") if request else ""
    ip_address = get_client_ip(request)
    device_category = detect_device_category(user_agent)

    prior_session_id = request.cookies.get("session_id") if request and hasattr(request, "cookies") else None
    if prior_session_id:
        try:
            terminate_session(db=db, session_id=prior_session_id)
        except Exception as term_err:
            logger.warning(f"⚠️ [Session Fixation Guard] 기존 세션 정리 중 오류: {term_err}")

    rkey = session_set_key(user.id, device_category)
    now = datetime.now()

    db_active_sessions = (
        db.query(UserSession)
        .filter(
            UserSession.user_id == user.id,
            UserSession.device_category == device_category,
            UserSession.status == "ACTIVE",
        )
        .all()
    )
    kicked_jtis = set()
    for old_sess in db_active_sessions:
        old_sess.status = "KICKED_OUT"
        old_sess.logout_at = now
        if old_sess.session_key:
            kicked_jtis.add(str(old_sess.session_key))

    try:
        existing_jtis = rd.smembers(rkey)
        for jti_item in existing_jtis:
            old_jti = jti_item.decode("utf-8") if isinstance(jti_item, bytes) else str(jti_item)
            if old_jti not in kicked_jtis:
                updated = (
                    db.query(UserSession)
                    .filter(
                        UserSession.session_key == old_jti,
                        UserSession.status == "ACTIVE",
                    )
                    .update({"status": "KICKED_OUT", "logout_at": now})
                )
                if updated:
                    kicked_jtis.add(old_jti)
        rd.delete(rkey)
    except RedisError as redis_err:
        logger.warning(f"⚠️ [Session Create] 기존 Redis 세션 정리 실패 (DB 기준 진행): {redis_err}")

    for old_jti in kicked_jtis:
        safe_log_audit(
            db=db,
            app_id="auth",
            log_type="ACCESS",
            severity="WARN",
            action="KICKED_OUT",
            title=f"중복 로그인으로 이전 {device_category} 세션 강제 종료 (KICKED_OUT)",
            user=user,
            ip_address=ip_address,
            metadata={"device": device_category, "session_key": old_jti[:8] + "..."},
            commit=False,
        )
    if kicked_jtis:
        db.commit()
        invalidate_session_cache(kicked_jtis)
        _close_ws_sessions(kicked_jtis)

    new_jti = str(uuid.uuid4())
    try:
        rd.sadd(rkey, new_jti)
        rd.expire(rkey, SESSION_EXPIRE_SECONDS)
    except RedisError as redis_err:
        logger.warning(f"⚠️ [Session Create] 신규 세션 Redis 적재 실패 (자가치유 대상): {redis_err}")

    db.add(
        UserSession(
            user_id=user.id,
            session_key=new_jti,
            device_category=device_category,
            status="ACTIVE",
            device_name=user_agent[:200],
            ip_address=ip_address,
            login_at=now,
            last_activity=now,
        )
    )
    safe_log_audit(
        db=db,
        app_id="auth",
        log_type="ACCESS",
        severity="INFO",
        action="LOGIN_SUCCESS",
        title=f"{user.username} 로그인 성공 ({device_category})",
        user=user,
        ip_address=ip_address,
        metadata={"device": device_category, "user_agent": user_agent[:200]},
        commit=False,
    )
    db.commit()
    save_session_cache(new_jti, user, device_category, ACTIVITY_UPDATE_INTERVAL_SECONDS, rd_client=rd)
    return new_jti


def validate_session(
    db: Session,
    session_id: Optional[str],
    request: Optional[Request] = None,
) -> Optional[User]:
    """세션 유효성 검증 (Redis-First 캐시 → DB SSOT 검증 → 비활성/기기불일치/만료 차단 → 슬라이딩 갱신)."""
    if not session_id:
        return None

    cached = load_session_cache(session_id, rd_client=rd)
    if cached is not None:
        if cached.get("is_active") is False:
            invalidate_session_cache([session_id])
        else:
            device_ok = True
            if request is not None:
                req_ua = request.headers.get("user-agent", "")
                if is_browser_user_agent(req_ua):
                    expected_dev = cached.get("device_category")
                    if expected_dev and detect_device_category(req_ua) != expected_dev:
                        device_ok = False
                        invalidate_session_cache([session_id])
            if device_ok:
                return hydrate_cached_user(db, cached)

    db_session = (
        db.query(UserSession)
        .options(joinedload(UserSession.user).joinedload(User.profile))
        .filter(UserSession.session_key == session_id, UserSession.status == "ACTIVE")
        .first()
    )
    if not db_session or not db_session.user:
        return None

    user = db_session.user
    now = datetime.now()

    if getattr(user, "profile", None) is not None and getattr(user.profile, "is_active", True) is False:
        db_session.status = "KICKED_OUT"
        db_session.logout_at = now
        remove_redis_session_key(db_session.user_id, db_session.device_category, session_id, rd_client=rd)
        db.commit()
        _close_ws_sessions([session_id])
        logger.warning(
            f"🚫 [Session Security] 비활성 계정 활성 세션 즉시 차단 "
            f"(User: {user.username}, Device: {db_session.device_category}, Session: {session_id[:8]}...)"
        )
        return None

    if request is not None:
        req_ua = request.headers.get("user-agent", "")
        if is_browser_user_agent(req_ua):
            current_device = detect_device_category(req_ua)
            if db_session.device_category and current_device != db_session.device_category:
                db_session.status = "KICKED_OUT"
                db_session.logout_at = now
                remove_redis_session_key(db_session.user_id, db_session.device_category, session_id, rd_client=rd)
                safe_log_audit(
                    db=db,
                    app_id="auth",
                    log_type="SECURITY",
                    severity="WARN",
                    action="SESSION_DEVICE_MISMATCH",
                    title=f"세션 기기 불일치 감지 및 차단 ({db_session.device_category} -> {current_device})",
                    user=user,
                    ip_address=get_client_ip(request),
                    message="발급 당시 기기 카테고리와 다른 환경에서 세션 쿠키가 사용되어 세션을 즉시 폐기했습니다.",
                    metadata={
                        "expected_device": db_session.device_category,
                        "actual_device": current_device,
                        "session_key": session_id[:8] + "...",
                        "user_agent": req_ua[:200],
                    },
                    commit=False,
                )
                db.commit()
                return None

    if is_session_inactive_expired(db_session, now):
        db_session.status = "EXPIRED"
        db_session.logout_at = now
        remove_redis_session_key(db_session.user_id, db_session.device_category, session_id, rd_client=rd)
        db.commit()
        logger.info(
            f"⌛ [Session] 비활동 만료 처리 "
            f"(User: {user.username}, Device: {db_session.device_category}, Session: {session_id[:8]}...)"
        )
        return None

    ensure_redis_session(
        db_session,
        session_id,
        username=user.username,
        log_context="Session Self-Healing",
        rd_client=rd,
    )

    elapsed_sec = (
        (now - db_session.last_activity).total_seconds()
        if db_session.last_activity
        else ACTIVITY_UPDATE_INTERVAL_SECONDS
    )
    if not db_session.last_activity or elapsed_sec >= ACTIVITY_UPDATE_INTERVAL_SECONDS:
        db_session.last_activity = now
        db.commit()
        if request is not None:
            request.state.renew_session_id = session_id
        cache_ttl = ACTIVITY_UPDATE_INTERVAL_SECONDS
    else:
        cache_ttl = max(15, int(ACTIVITY_UPDATE_INTERVAL_SECONDS - elapsed_sec))

    save_session_cache(session_id, user, db_session.device_category, cache_ttl, rd_client=rd)
    return user


def terminate_session(db: Session, session_id: Optional[str]) -> bool:
    """로그아웃 시 세션 종료 (Redis 제거 + DB LOGOUT + 감사로그 + WS 종료)."""
    if not session_id:
        return False

    invalidate_session_cache([session_id])
    db_session = db.query(UserSession).filter(UserSession.session_key == session_id).first()
    if not db_session:
        return False

    remove_redis_session_key(db_session.user_id, db_session.device_category, session_id, rd_client=rd)
    db_session.status = "LOGOUT"
    db_session.logout_at = datetime.now()

    user_obj = db.query(User).filter(User.id == db_session.user_id).first()
    safe_log_audit(
        db=db,
        app_id="auth",
        log_type="ACCESS",
        severity="INFO",
        action="LOGOUT",
        title=f"{user_obj.username if user_obj else f'UID {db_session.user_id}'} 로그아웃 ({db_session.device_category})",
        user=user_obj,
        ip_address=db_session.ip_address,
        metadata={"device": db_session.device_category, "session_key": session_id[:8] + "..."},
        commit=False,
    )
    db.commit()
    _close_ws_sessions([session_id])
    return True


def sync_expired_sessions(db: Session) -> int:
    """DB SSOT 기반 비활동 만료 처리 및 유효 ACTIVE 세션 Redis 자가치유 동기화."""
    active_sessions = db.query(UserSession).filter(UserSession.status == "ACTIVE").all()
    valid_count = 0
    now = datetime.now()
    modified = False

    for s in active_sessions:
        if is_session_inactive_expired(s, now):
            s.status = "EXPIRED"
            s.logout_at = now
            remove_redis_session_key(s.user_id, s.device_category, s.session_key, rd_client=rd)
            modified = True
            continue

        ensure_redis_session(s, s.session_key, log_context="Session Sync", rd_client=rd)
        valid_count += 1

    if modified:
        db.commit()

    return valid_count


__all__ = [
    "ACTIVITY_UPDATE_INTERVAL_SECONDS",
    "SESSION_CACHE_PREFIX",
    "SESSION_EXPIRE_DAYS",
    "SESSION_EXPIRE_SECONDS",
    "check_login_rate_limit",
    "clear_login_failures",
    "clear_session_cookie",
    "create_user_session",
    "detect_device_category",
    "get_client_ip",
    "invalidate_session_cache",
    "invalidate_user_session_caches",
    "is_cookie_secure",
    "record_login_failure",
    "set_session_cookie",
    "sync_expired_sessions",
    "terminate_session",
    "validate_session",
]
