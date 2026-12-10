from typing import Any, Callable, Iterable, Optional
from sqlalchemy.orm import Session, joinedload

from database import SessionLocal
from models import PushSubscription, User

PUSH_DOMAIN_OPTIONS_KEY = "PUSH_DOMAIN_OPTIONS"
DEFAULT_PUSH_DOMAIN_OPTIONS = {
    "dispatch_confirmed": True,
    "dayoff_request": True,
    "dayoff_result": True,
    "blackbox_request": True,
    "alert_instruction": True,
    "survey_request": True,
}


def is_push_option_enabled(options: Any, key: str, default: bool = False) -> bool:
    """
    [공용 옵션 플래그 판독기]
    BoardConfig.options / AppRegistry.config_schema 등의 JSON 옵션에서
    단순 bool 또는 { "value": bool } 형태를 일관되게 판별합니다.
    """
    if not isinstance(options, dict) or key not in options:
        return default
    raw = options.get(key)
    if isinstance(raw, dict):
        return bool(raw.get("value", default))
    return bool(raw)


def _filter_allowed_subscriptions(
    db: Session,
    predicate: Callable[[User], bool],
    exclude_user_id: Optional[int] = None,
) -> list:
    """활성 사용자 중 predicate(user)를 만족하는 구독 목록만 필터링합니다."""
    q = db.query(PushSubscription)
    if exclude_user_id is not None:
        q = q.filter(PushSubscription.user_id != int(exclude_user_id))
    subs = q.all()
    if not subs:
        return []

    user_ids = {s.user_id for s in subs if s.user_id is not None}
    if not user_ids:
        return []

    users = (
        db.query(User)
        .options(joinedload(User.profile))
        .filter(User.id.in_(user_ids))
        .all()
    )
    allowed_user_ids = {
        u.id
        for u in users
        if (u.profile is None or u.profile.is_active is not False) and predicate(u)
    }
    return [s for s in subs if s.user_id in allowed_user_ids]


def send_push_to_groups(
    groups: Iterable[str],
    title: str,
    body: str,
    url: str = "/",
    exclude_user_id: Optional[int] = None,
    db: Session = None,
):
    """[특정 그룹(주그룹/부그룹) 소속 구독자 대상 Web Push 발송]"""
    from core.permission import get_user_groups
    from domain.push.push_service import _dispatch_push

    target_groups = {str(g) for g in groups if g}
    if not target_groups:
        return _dispatch_push(db, [], title, body, url)

    own_session = False
    if db is None:
        db = SessionLocal()
        own_session = True

    try:
        target_subs = _filter_allowed_subscriptions(
            db,
            lambda u: bool(get_user_groups(u) & target_groups),
            exclude_user_id=exclude_user_id,
        )
        return _dispatch_push(db, target_subs, title, body, url)
    finally:
        if own_session:
            db.close()


def send_push_to_app_users(
    app_id: str,
    title: str,
    body: str,
    url: str = "/",
    action: str = "read",
    exclude_user_id: Optional[int] = None,
    db: Session = None,
):
    """[AppRegistry 4단계 권한(can_access_app) 충족 구독자 대상 범용 푸시 발송]"""
    from core.permission import can_access_app
    from domain.push.push_service import _dispatch_push
    from models import AppRegistry

    own_session = False
    if db is None:
        db = SessionLocal()
        own_session = True

    try:
        app_obj = db.query(AppRegistry).filter(AppRegistry.app_id == app_id).first()
        if not app_obj:
            return _dispatch_push(db, [], title, body, url)

        target_subs = _filter_allowed_subscriptions(
            db,
            lambda u: can_access_app(user=u, app_obj=app_obj, action=action),
            exclude_user_id=exclude_user_id,
        )
        return _dispatch_push(db, target_subs, title, body, url)
    finally:
        if own_session:
            db.close()


def send_push_to_board_readers(
    board_id: int,
    title: str,
    body: str,
    url: str = "/",
    exclude_user_id: Optional[int] = None,
    db: Session = None,
):
    """[게시판 4단계 열람 권한(can_access_board) 충족 구독자 대상 비동기 푸시 발송]"""
    from core.permission import can_access_board
    from domain.push.push_service import _dispatch_push
    from models import BoardConfig

    own_session = False
    if db is None:
        db = SessionLocal()
        own_session = True

    try:
        board = db.query(BoardConfig).filter(BoardConfig.id == board_id).first()
        if not board:
            return _dispatch_push(db, [], title, body, url)

        target_subs = _filter_allowed_subscriptions(
            db,
            lambda u: can_access_board(u, board, action="read"),
            exclude_user_id=exclude_user_id,
        )
        return _dispatch_push(db, target_subs, title, body, url)
    finally:
        if own_session:
            db.close()


def get_push_domain_options(db: Session) -> dict:
    """[도메인별 Web Push 발송 옵션 조회]"""
    from models import SystemConfig

    merged = dict(DEFAULT_PUSH_DOMAIN_OPTIONS)
    row = db.query(SystemConfig).filter(SystemConfig.key == PUSH_DOMAIN_OPTIONS_KEY).first()
    if row and isinstance(row.value, dict):
        for k in DEFAULT_PUSH_DOMAIN_OPTIONS:
            if k in row.value:
                merged[k] = bool(row.value[k])
    return merged


def update_push_domain_options(db: Session, options: dict) -> dict:
    """[도메인별 Web Push 발송 옵션 저장]"""
    from models import SystemConfig

    merged = get_push_domain_options(db)
    if isinstance(options, dict):
        for k in DEFAULT_PUSH_DOMAIN_OPTIONS:
            if k in options:
                merged[k] = bool(options[k])

    row = db.query(SystemConfig).filter(SystemConfig.key == PUSH_DOMAIN_OPTIONS_KEY).first()
    if row:
        row.value = merged
    else:
        db.add(
            SystemConfig(
                key=PUSH_DOMAIN_OPTIONS_KEY,
                value=merged,
                description="도메인별 Web Push 자동 발송 ON/OFF 설정",
            )
        )
    db.commit()
    return merged


def is_push_domain_enabled(db: Session, key: str) -> bool:
    """특정 도메인 푸시 옵션의 활성화 여부를 반환합니다."""
    return bool(get_push_domain_options(db).get(key, False))
