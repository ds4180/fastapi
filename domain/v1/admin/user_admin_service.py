"""
============================================================================
[관리자 사용자 계정 관리 서비스 (domain/v1/admin/user_admin_service.py)]
============================================================================
- 사용자 목록/상세 조회, 랭크 변경, 관리자 신규 계정 생성, 소프트 삭제(세션·푸시 정리 포함),
  계정 복구, 회원가입 정책 모드 조회/변경 비즈니스 로직을 전담합니다.
"""

from typing import Any, Dict, List

from fastapi import HTTPException
from sqlalchemy.orm import Session, joinedload

from core.audit import safe_log_audit
from core.permission import ROOT_RANK, get_user_rank
from core.session import invalidate_user_session_caches
from domain.v1.admin import admin_schema
from models import PushSubscription, SystemConfig, User, UserProfile, UserSession


def _assert_can_manage_target(admin: User, target: User, action_label: str) -> None:
    admin_rank = get_user_rank(admin)
    target_rank = get_user_rank(target)
    if target_rank >= ROOT_RANK and admin_rank < ROOT_RANK:
        raise HTTPException(status_code=403, detail=f"최고 관리자(root)의 계정은 {action_label}할 수 없습니다.")
    if admin_rank < ROOT_RANK and target_rank >= admin_rank:
        raise HTTPException(
            status_code=403,
            detail=f"자신보다 높거나 같은 랭크의 사용자 계정은 {action_label}할 수 없습니다.",
        )


def list_all_users(db: Session) -> List[User]:
    return db.query(User).options(joinedload(User.profile)).all()


def get_user_by_id(db: Session, user_id: int) -> User:
    user = db.query(User).options(joinedload(User.profile)).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="유저를 찾을 수 없습니다.")
    return user


def change_user_rank(
    db: Session,
    admin: User,
    user_id: int,
    new_rank: int,
) -> Dict[str, Any]:
    if not (0 <= new_rank <= 9):
        raise HTTPException(status_code=400, detail="랭크 레벨은 0부터 9 사이의 정수여야 합니다.")

    admin_rank = get_user_rank(admin)
    if admin_rank < ROOT_RANK:
        if new_rank >= admin_rank:
            raise HTTPException(
                status_code=403,
                detail=f"자신의 권한 랭크(Lv.{admin_rank}) 이상의 랭크는 부여할 수 없습니다.",
            )
        if admin.id == user_id:
            raise HTTPException(status_code=400, detail="자신의 랭크는 직접 변경할 수 없습니다.")

    user = get_user_by_id(db, user_id)
    _assert_can_manage_target(admin, user, "권한 변경")

    if not user.profile:
        user.profile = UserProfile(user_id=user.id)
        db.add(user.profile)

    old_rank = user.profile.rank_level
    user.profile.rank_level = new_rank
    db.commit()

    invalidate_user_session_caches(db, user.id)

    safe_log_audit(
        db=db,
        app_id="user_manage",
        log_type="SECURITY",
        action="USER_RANK_CHANGED",
        title=f"사용자 '{user.username}' 권한 랭크 변경 (Lv.{old_rank} -> Lv.{new_rank})",
        user=admin,
        severity="WARNING",
        resource_type="user",
        resource_id=user.id,
        message=f"관리자 '{admin.username}'(이)가 유저 '{user.username}'(ID: {user.id})의 랭크를 Lv.{old_rank}에서 Lv.{new_rank}(으)로 변경했습니다.",
        diff_payload=[{"field": "rank_level", "from": old_rank, "to": new_rank}],
        metadata={
            "target_username": user.username,
            "target_user_id": user.id,
            "old_rank": old_rank,
            "new_rank": new_rank,
        },
    )
    return {"message": "success", "username": user.username, "new_rank": new_rank}


def create_user_account(
    db: Session,
    admin: User,
    user_in: admin_schema.UserCreateByAdmin,
) -> User:
    from domain.user.user_crud import pwd_context

    admin_rank = get_user_rank(admin)
    if admin_rank < ROOT_RANK and user_in.rank_level >= admin_rank:
        raise HTTPException(
            status_code=403,
            detail=f"자신의 권한 랭크(Lv.{admin_rank}) 이상의 랭크는 부여할 수 없습니다.",
        )

    existing = (
        db.query(User)
        .filter((User.username == user_in.username) | (User.email == user_in.email))
        .first()
    )
    if existing:
        if existing.username == user_in.username:
            raise HTTPException(status_code=409, detail="이미 사용 중인 아이디입니다.")
        raise HTTPException(status_code=409, detail="이미 등록된 이메일 주소입니다.")

    new_user = User(
        username=user_in.username,
        password=pwd_context.hash(user_in.password),
        email=user_in.email,
        real_name=user_in.real_name,
    )
    db.add(new_user)
    db.flush()

    db.add(
        UserProfile(
            user_id=new_user.id,
            rank_level=user_in.rank_level,
            primary_group=user_in.primary_group,
            secondary_groups=user_in.secondary_groups or [],
            employee_no=user_in.employee_no,
            is_active=True,
        )
    )
    db.commit()
    db.refresh(new_user)

    safe_log_audit(
        db=db,
        app_id="user_manage",
        log_type="SECURITY",
        action="USER_CREATED_BY_ADMIN",
        title=f"관리자에 의한 신규 사원 계정 생성: '{new_user.username}' (Lv.{user_in.rank_level})",
        user=admin,
        severity="INFO",
        resource_type="user",
        resource_id=new_user.id,
        message=f"관리자 '{admin.username}'이(가) 신규 사원 '{new_user.username}'(실명: {user_in.real_name or '미지정'}) 계정을 직접 생성했습니다. (부서: {user_in.primary_group or '소속없음'}, 랭크: Lv.{user_in.rank_level})",
        metadata={
            "created_user_id": new_user.id,
            "created_username": new_user.username,
            "rank_level": user_in.rank_level,
            "primary_group": user_in.primary_group,
            "admin_username": admin.username,
        },
    )
    return new_user


def soft_delete_user_account(db: Session, admin: User, user_id: int) -> Dict[str, Any]:
    if admin.id == user_id:
        raise HTTPException(status_code=400, detail="자기 자신의 계정은 삭제할 수 없습니다.")

    target = get_user_by_id(db, user_id)
    _assert_can_manage_target(admin, target, "삭제")

    if not target.profile:
        target.profile = UserProfile(user_id=target.id)
        db.add(target.profile)

    target.profile.is_active = False
    target.profile.rank_level = 0
    db.commit()

    from domain.user.user_crud import kick_session

    active_sessions = (
        db.query(UserSession)
        .filter(UserSession.user_id == target.id, UserSession.status == "ACTIVE")
        .all()
    )
    for s in active_sessions:
        kick_session(db, session_id=s.id)

    db.query(PushSubscription).filter(PushSubscription.user_id == target.id).delete(synchronize_session=False)
    db.commit()

    safe_log_audit(
        db=db,
        app_id="user_manage",
        log_type="SECURITY",
        action="USER_SOFT_DELETED",
        title=f"사용자 계정 소프트 삭제(비활성화): '{target.username}'",
        user=admin,
        severity="WARNING",
        resource_type="user",
        resource_id=user_id,
        message=f"관리자 '{admin.username}'이(가) 계정 '{target.username}'(ID: {user_id})을(를) 소프트 삭제(비활성화 및 랭크 박탈)했습니다.",
        metadata={"deleted_user_id": user_id, "deleted_username": target.username, "mode": "SOFT_DELETE"},
    )
    return {"message": "success", "deleted_user_id": user_id, "is_active": False}


def restore_user_account(db: Session, admin: User, user_id: int) -> Dict[str, Any]:
    target = get_user_by_id(db, user_id)
    _assert_can_manage_target(admin, target, "복구/변경")

    if target.profile and target.profile.is_active:
        raise HTTPException(status_code=400, detail="이미 활성 상태인 계정입니다.")

    if not target.profile:
        target.profile = UserProfile(user_id=target.id)
        db.add(target.profile)

    target.profile.is_active = True
    target.profile.rank_level = 1
    db.commit()

    invalidate_user_session_caches(db, target.id)

    safe_log_audit(
        db=db,
        app_id="user_manage",
        log_type="SECURITY",
        action="USER_RESTORED",
        title=f"사용자 계정 복구(재활성화): '{target.username}'",
        user=admin,
        severity="INFO",
        resource_type="user",
        resource_id=user_id,
        message=f"관리자 '{admin.username}'이(가) 비활성화된 계정 '{target.username}'(ID: {user_id})을(를) 재활성화(Lv.1 복구)했습니다.",
        metadata={"restored_user_id": user_id, "restored_username": target.username},
    )
    return {"message": "success", "restored_user_id": user_id, "is_active": True}


def get_register_mode(db: Session) -> Dict[str, str]:
    cfg = db.query(SystemConfig).filter(SystemConfig.key == "AUTH_REGISTER_MODE").first()
    return {"register_mode": cfg.value if cfg and cfg.value else "ADMIN_ONLY"}


def update_register_mode(db: Session, admin: User, new_mode: str) -> Dict[str, str]:
    if new_mode not in ("ADMIN_ONLY", "APPROVAL", "OPEN"):
        raise HTTPException(status_code=400, detail="유효하지 않은 가입 모드입니다. (ADMIN_ONLY, APPROVAL, OPEN)")

    cfg = db.query(SystemConfig).filter(SystemConfig.key == "AUTH_REGISTER_MODE").first()
    if not cfg:
        db.add(
            SystemConfig(
                key="AUTH_REGISTER_MODE",
                value=new_mode,
                description="회원가입 정책 (ADMIN_ONLY: 관리자 직접등록만, APPROVAL: 가입승인제, OPEN: 자유가입)",
            )
        )
    else:
        cfg.value = new_mode
    db.commit()

    safe_log_audit(
        db=db,
        app_id="user_manage",
        log_type="SECURITY",
        action="REGISTER_MODE_CHANGED",
        title=f"회원가입 정책 모드 변경: {new_mode}",
        user=admin,
        severity="WARNING",
        resource_type="system_config",
        resource_id="AUTH_REGISTER_MODE",
        message=f"관리자 '{admin.username}'이(가) 시스템 가입 정책을 '{new_mode}'(으)로 변경했습니다.",
    )
    return {"message": "success", "register_mode": new_mode}
