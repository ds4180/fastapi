"""
============================================================================
[세션 Redis 캐시 · 자가치유 저장소 (core/session_store.py)]
============================================================================
- 세션 스냅샷 Redis 캐싱(무쿼리 고속 응답), ORM 무쿼리 복원(hydration),
  세션 캐시 무효화 및 Redis Set 자가치유(Self-Healing) 로직을 캡슐화합니다.
"""

import json
import logging
from typing import Any, Dict, Iterable, Optional

import redis
from redis.exceptions import RedisError
from sqlalchemy.orm import Session, make_transient_to_detached

from core.session_policy import (
    ACTIVITY_UPDATE_INTERVAL_SECONDS,
    SESSION_CACHE_PREFIX,
    SESSION_EXPIRE_SECONDS,
)
from models import User, UserProfile, UserSession
from redis_config import rd as default_rd

logger = logging.getLogger("core.session.store")


def session_cache_key(session_id: str) -> str:
    return f"{SESSION_CACHE_PREFIX}{session_id}"


def session_set_key(user_id: int, device_category: str) -> str:
    return f"session:{user_id}:{device_category}"


def invalidate_session_cache(session_ids: Iterable[str], rd_client=None) -> None:
    """특정 세션 키(JTI)들의 Redis 유저 캐시를 즉시 무효화합니다."""
    client = rd_client if rd_client is not None else default_rd
    keys = [session_cache_key(str(s)) for s in session_ids if s]
    if not keys:
        return
    try:
        client.delete(*keys)
    except RedisError:
        pass


def invalidate_user_session_caches(
    db: Session,
    user_id: Optional[int] = None,
    rd_client=None,
) -> None:
    """사용자 권한(랭크·그룹·활성상태) 변경 시 활성 세션 캐시를 즉시 파기합니다."""
    try:
        q = db.query(UserSession.session_key).filter(UserSession.status == "ACTIVE")
        if user_id is not None:
            q = q.filter(UserSession.user_id == int(user_id))
        jtis = [row[0] for row in q.all() if row and row[0]]
        if jtis:
            invalidate_session_cache(jtis, rd_client=rd_client)
    except Exception:
        pass


def save_session_cache(
    session_id: str,
    user: User,
    device_category: str,
    ttl_seconds: int = ACTIVITY_UPDATE_INTERVAL_SECONDS,
    rd_client=None,
) -> None:
    """검증된 세션·유저·프로필 스냅샷을 Redis에 단기 캐싱합니다."""
    if not session_id or not user:
        return
    client = rd_client if rd_client is not None else default_rd
    profile = getattr(user, "profile", None)
    payload = {
        "user_id": user.id,
        "username": user.username,
        "email": getattr(user, "email", "") or "",
        "real_name": getattr(user, "real_name", None),
        "phone": getattr(user, "phone", None),
        "has_profile": profile is not None,
        "rank_level": int(getattr(profile, "rank_level", 0) or 0) if profile else 0,
        "primary_group": getattr(profile, "primary_group", None) if profile else None,
        "secondary_groups": list(getattr(profile, "secondary_groups", None) or []) if profile else [],
        "is_active": bool(getattr(profile, "is_active", True)) if profile is not None else True,
        "device_category": device_category,
    }
    safe_ttl = max(15, min(int(ttl_seconds), ACTIVITY_UPDATE_INTERVAL_SECONDS))
    try:
        client.setex(session_cache_key(session_id), safe_ttl, json.dumps(payload, ensure_ascii=False))
    except RedisError:
        pass


def load_session_cache(session_id: str, rd_client=None) -> Optional[Dict[str, Any]]:
    """Redis 세션 스냅샷 조회 (미스 또는 장애 시 None)."""
    client = rd_client if rd_client is not None else default_rd
    try:
        raw = client.get(session_cache_key(session_id))
        if not raw or not isinstance(raw, (str, bytes)):
            return None
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        data = json.loads(raw)
        return data if isinstance(data, dict) and "user_id" in data else None
    except (RedisError, ValueError, TypeError):
        return None


def hydrate_cached_user(db: Session, data: Dict[str, Any]) -> User:
    """캐시 스냅샷으로부터 SQLAlchemy 세션 호환 User+UserProfile을 무쿼리 복원합니다."""
    user = User(
        id=int(data["user_id"]),
        username=data.get("username") or "",
        email=data.get("email") or "",
        password="",
        real_name=data.get("real_name"),
        phone=data.get("phone"),
    )
    profile = None
    if data.get("has_profile", True):
        profile = UserProfile(
            user_id=int(data["user_id"]),
            rank_level=int(data.get("rank_level", 0) or 0),
            primary_group=data.get("primary_group"),
            secondary_groups=list(data.get("secondary_groups") or []),
            is_active=bool(data.get("is_active", True)),
        )

    if isinstance(db, Session):
        make_transient_to_detached(user)
        user = db.merge(user, load=False)
        if profile is not None:
            make_transient_to_detached(profile)
            profile = db.merge(profile, load=False)
        user.__dict__["profile"] = profile
    else:
        user.profile = profile

    return user


def ensure_redis_session(
    db_session: UserSession,
    session_id: str,
    username: Optional[str] = None,
    log_context: str = "Session Self-Healing",
    rd_client=None,
) -> None:
    """Redis Set 생존 확인, 휘발 시 자가치유 복구 및 슬라이딩 TTL 연장."""
    client = rd_client if rd_client is not None else default_rd
    rkey = session_set_key(db_session.user_id, db_session.device_category)
    try:
        if isinstance(client, redis.Redis):
            pipe = client.pipeline(transaction=False)
            pipe.sismember(rkey, session_id)
            pipe.expire(rkey, SESSION_EXPIRE_SECONDS)
            is_member, _ = pipe.execute()
            if not is_member:
                heal_pipe = client.pipeline(transaction=False)
                heal_pipe.sadd(rkey, session_id)
                heal_pipe.expire(rkey, SESSION_EXPIRE_SECONDS)
                heal_pipe.execute()
                actor = f"User: {username}" if username else f"UID={db_session.user_id}"
                logger.info(
                    f"✨ [{log_context}] Redis 세션 복구 완료 "
                    f"({actor}, Device: {db_session.device_category}, Session: {session_id[:8]}...)"
                )
        elif not client.sismember(rkey, session_id):
            client.sadd(rkey, session_id)
            client.expire(rkey, SESSION_EXPIRE_SECONDS)
            actor = f"User: {username}" if username else f"UID={db_session.user_id}"
            logger.info(
                f"✨ [{log_context}] Redis 세션 복구 완료 "
                f"({actor}, Device: {db_session.device_category}, Session: {session_id[:8]}...)"
            )
        else:
            client.expire(rkey, SESSION_EXPIRE_SECONDS)
    except RedisError as redis_err:
        logger.warning(f"⚠️ [{log_context}] Redis 일시 통신 장애, DB 세션으로 안전 폴백: {redis_err}")


def remove_redis_session_key(
    user_id: int,
    device_category: str,
    session_id: str,
    rd_client=None,
) -> None:
    """Redis Set에서 특정 세션 키(JTI)를 안전하게 제거합니다."""
    client = rd_client if rd_client is not None else default_rd
    try:
        client.srem(session_set_key(user_id, device_category), session_id)
    except RedisError:
        pass
