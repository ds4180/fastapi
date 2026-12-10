from datetime import datetime
from typing import Any, Dict, Optional
from sqlalchemy.orm import Session

from core.permission import get_user_rank
from models import AppRegistry, BoardConfig, Post, User

PRIVILEGED_META_KEYS = {
    "is_pinned",
    "pin_until",
    "bg_tone",
    "title_bold",
    "title_color",
    "new_mode",
    "require_read_receipt",
    "target_groups",
    "push_on_create",
    "publish_at",
    "expire_at",
    "cta_url",
    "cta_label",
}


def _parse_iso_dt(val: Any) -> Optional[datetime]:
    if not val or not isinstance(val, str):
        return None
    s = val.strip()
    if not s:
        return None
    try:
        if len(s) == 10:
            return datetime.strptime(s, "%Y-%m-%d")
        return datetime.fromisoformat(s.replace("Z", "+00:00")).replace(tzinfo=None)
    except Exception:
        return None


def _parse_group_list(raw: Any) -> set[str]:
    if isinstance(raw, (list, set, tuple)):
        return {str(g).strip() for g in raw if str(g).strip()}
    if isinstance(raw, str) and raw.strip():
        return {s.strip() for s in raw.split(",") if s.strip()}
    return set()


def _get_user_group_codes(user: Optional[User]) -> set[str]:
    if not user or not getattr(user, "profile", None):
        return set()
    codes: set[str] = set()
    if user.profile.primary_group:
        codes.add(str(user.profile.primary_group).strip())
    if isinstance(user.profile.secondary_groups, list):
        for g in user.profile.secondary_groups:
            if g:
                codes.add(str(g).strip())
    return codes


def get_board_admin_rank(db: Optional[Session] = None) -> int:
    """상위 앱('board')의 min_write_rank를 게시판 관리자 기준 랭크로 조회합니다 (기본 4)."""
    if db is not None:
        row = db.query(AppRegistry.min_write_rank).filter(AppRegistry.app_id == "board").first()
        if row and row[0] is not None:
            return int(row[0])
        return 4
    try:
        from database import SessionLocal

        with SessionLocal() as tmp_db:
            row = tmp_db.query(AppRegistry.min_write_rank).filter(AppRegistry.app_id == "board").first()
            if row and row[0] is not None:
                return int(row[0])
    except Exception:
        pass
    return 4


def is_board_admin(
    user: Optional[User],
    board: Optional[BoardConfig] = None,
    db: Optional[Session] = None,
    admin_rank: Optional[int] = None,
) -> bool:
    """상위 앱('board')의 쓰기 랭크(min_write_rank) 이상이거나 게시판 admin_groups 소속이면 True."""
    if not user:
        return False
    required_rank = admin_rank if admin_rank is not None else get_board_admin_rank(db)
    if get_user_rank(user) >= required_rank:
        return True
    if not board:
        return False

    user_groups = _get_user_group_codes(user)
    if not user_groups:
        return False

    opts = getattr(board, "options", None) or {}
    admin_groups = _parse_group_list(opts.get("admin_groups"))

    allow_groups = getattr(board, "allow_groups", None)
    if isinstance(allow_groups, dict):
        admin_groups |= _parse_group_list(allow_groups.get("admin"))

    return bool(admin_groups & user_groups)


def sanitize_post_extra_data(
    raw_extra: Optional[Dict[str, Any]],
    user: Optional[User],
    board: Optional[BoardConfig] = None,
    db: Optional[Session] = None,
    admin_rank: Optional[int] = None,
) -> Dict[str, Any]:
    """작성자 권한(또는 게시판 전용 관리자 그룹)에 따라 허용된 게시물 메타데이터만 정제해 반환합니다."""
    if not isinstance(raw_extra, dict):
        return {}
    is_admin = is_board_admin(user, board, db=db, admin_rank=admin_rank)
    cleaned: Dict[str, Any] = {}
    for k, v in raw_extra.items():
        if not is_admin and k in PRIVILEGED_META_KEYS:
            continue
        if isinstance(v, str):
            v = v.strip()
            if v == "":
                continue
        if v is False and k in (
            "is_pinned",
            "title_bold",
            "is_secret",
            "require_read_receipt",
            "hide_author",
            "push_on_create",
        ):
            continue
        if v is None:
            continue
        cleaned[k] = v
    return cleaned


def can_view_post(
    post: Post,
    user: Optional[User],
    board: Optional[BoardConfig] = None,
    db: Optional[Session] = None,
    admin_rank: Optional[int] = None,
) -> bool:
    """비밀글, 예약게시, 만료일, 대상 그룹 메타데이터 기반 열람 권한을 판별합니다."""
    target_board = board or getattr(post, "board", None)
    if user and (post.user_id == user.id or is_board_admin(user, target_board, db=db, admin_rank=admin_rank)):
        return True

    extra = post.extra_data if isinstance(post.extra_data, dict) else {}
    if extra.get("is_secret"):
        return False

    now = datetime.now()
    publish_dt = _parse_iso_dt(extra.get("publish_at"))
    if publish_dt and now < publish_dt:
        return False

    expire_raw = extra.get("expire_at")
    expire_dt = _parse_iso_dt(expire_raw)
    if expire_dt:
        if isinstance(expire_raw, str) and len(expire_raw.strip()) == 10:
            expire_dt = expire_dt.replace(hour=23, minute=59, second=59)
        if now > expire_dt:
            return False

    target_groups = extra.get("target_groups")
    if isinstance(target_groups, list):
        normalized = {str(g).strip() for g in target_groups if str(g).strip()}
        if normalized:
            user_groups = _get_user_group_codes(user)
            if not (normalized & user_groups):
                return False

    return True


def is_post_effectively_pinned(post: Post, today_str: Optional[str] = None) -> bool:
    """상단 고정 및 고정 만료일(pin_until) 유효 여부를 판별합니다."""
    extra = post.extra_data if isinstance(post.extra_data, dict) else {}
    if not extra.get("is_pinned"):
        return False
    pin_until = str(extra.get("pin_until") or "").strip()
    if pin_until:
        today_s = today_str or datetime.now().strftime("%Y-%m-%d")
        if pin_until[:10] < today_s:
            return False
    return True


def mask_post_author_name(
    post: Post,
    user: Optional[User],
    board: Optional[BoardConfig] = None,
    db: Optional[Session] = None,
    admin_rank: Optional[int] = None,
) -> str:
    """작성자 비공개(hide_author) 메타 적용 시 작성자명을 마스킹합니다."""
    real_name = (post.user.real_name or post.user.username) if post.user else "탈퇴한 사용자"
    extra = post.extra_data if isinstance(post.extra_data, dict) else {}
    target_board = board or getattr(post, "board", None)
    if extra.get("hide_author"):
        if not user or (post.user_id != user.id and not is_board_admin(user, target_board, db=db, admin_rank=admin_rank)):
            return "비공개"
    return real_name


def is_board_pin_enabled(board_options: Optional[Dict[str, Any]]) -> bool:
    """게시판 options에서 상단 고정 기능(use_pin) 활성화 여부를 반환합니다."""
    if not isinstance(board_options, dict) or "use_pin" not in board_options:
        return True
    raw = board_options.get("use_pin")
    if isinstance(raw, dict) and "value" in raw:
        return bool(raw.get("value"))
    return bool(raw)
