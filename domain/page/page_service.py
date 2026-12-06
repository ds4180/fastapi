"""
============================================================================
[CMS 페이지 및 페이지 위젯 비즈니스 서비스 레이어 (domain/page/page_service.py)]
============================================================================
- 페이지 위젯(confirm, approval, reaction, attendance, vote, rating, bookmark,
  subscribe, share, report) 원장 저장소를 AuditLog에서 통합 영구 원장(post_service_entry)
  으로 완전 이전하여 GC 데이터 증발·500건 절단·감사로그 오염을 원천 차단합니다.
- 결재 최소 등급(approveRank)·참석 정원(maxCapacity)은 클라이언트 Body가 아닌
  서버측 위젯 정책에서 읽어 검증하며, page_slug 전달 시 can_access_page로 열람 권한을 검증합니다.
"""

from typing import Any, Dict, List, Optional

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from core.permission import can_access_page
from domain.page import page_crud
from domain.system.widget_policy_service import get_widget_policies
from domain.v1.service_entry import service_entry_service
from domain.v1.service_entry.service_entry_config import (
    DEFAULT_APPROVE_MIN_RANK,
    MAX_ENTRY_KEY_LENGTH,
)
from models import AuditLog, Page, PostServiceEntry, User


def _resolve_and_check_page_access(
    db: Session,
    page_slug: Optional[str],
    current_user: Optional[User],
) -> Optional[Page]:
    """page_slug가 지정된 경우 해당 페이지의 4단계 열람 권한(can_access_page)을 검증합니다."""
    slug = (page_slug or "").strip()
    if not slug:
        return None
    db_page = page_crud.get_page_by_slug(db, slug)
    if not db_page:
        raise HTTPException(status_code=404, detail="존재하지 않는 페이지입니다.")
    if not can_access_page(current_user, db_page, action="read"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"'{db_page.title}' 페이지 열람 권한이 없습니다.",
        )
    return db_page


def _get_widget_server_config(db: Session, widget_id: str) -> Dict[str, Any]:
    """서버측 위젯 레지스트리 정책에서 해당 위젯의 default_props를 조회합니다."""
    for item in get_widget_policies(db):
        if item.get("widget_id") == widget_id:
            props = item.get("default_props")
            return dict(props) if isinstance(props, dict) else {}
    return {}


def get_page_viewers(db: Session, slug: str, limit: int = 50) -> Dict[str, Any]:
    """특정 페이지(slug)를 열람한 사용자 이력 조회 (AuditLog PAGE_VIEW)"""
    safe_limit = max(1, min(200, limit))
    logs = (
        db.query(AuditLog)
        .filter(
            AuditLog.app_id == "page",
            AuditLog.action == "PAGE_VIEW",
            AuditLog.resource_id == slug,
        )
        .order_by(AuditLog.created_at.desc())
        .limit(safe_limit)
        .all()
    )
    items = []
    for row in logs:
        meta = row.metadata_payload if isinstance(row.metadata_payload, dict) else {}
        username = meta.get("username") or row.user_summary or "비로그인"
        real_name = meta.get("real_name") or row.user_summary or username
        items.append(
            {
                "id": row.id,
                "user_id": row.user_id,
                "username": username,
                "real_name": real_name,
                "ip_address": row.ip_address,
                "viewed_at": row.created_at.isoformat() if row.created_at else None,
            }
        )
    return {"slug": slug, "count": len(items), "viewers": items}


# --- [필독 확인 / 지문 서명 (confirm)] ---

def get_page_read_confirm_status(
    db: Session,
    confirm_key: str,
    current_user: Optional[User],
    page_slug: Optional[str] = None,
) -> Dict[str, Any]:
    db_page = _resolve_and_check_page_access(db, page_slug, current_user)
    return service_entry_service.get_page_service_summary(
        db=db,
        service_id="confirm",
        entry_key=confirm_key,
        current_user=current_user,
        host_obj=db_page,
    )


def submit_page_read_confirm(
    db: Session,
    confirm_key: str,
    method: str,
    title: Optional[str],
    device_name: Optional[str],
    current_user: User,
    page_slug: Optional[str] = None,
) -> Dict[str, Any]:
    db_page = _resolve_and_check_page_access(db, page_slug, current_user)
    return service_entry_service.upsert_page_service_entry(
        db=db,
        service_id="confirm",
        entry_key=confirm_key,
        current_user=current_user,
        value_str="BIOMETRIC" if method == "biometric" else "CONFIRMED",
        payload={"method": method, "device_name": device_name},
        label_title=title,
        page_slug=page_slug,
        host_obj=db_page,
    )


def get_page_read_confirmers(
    db: Session,
    confirm_key: str,
    limit: int = 200,
) -> Dict[str, Any]:
    """[관리자용] 영구 원장(post_service_entry)에서 필독 확인/지문 서명자 명단 조회"""
    safe_key = (confirm_key or "").strip()[:MAX_ENTRY_KEY_LENGTH]
    if not safe_key:
        raise HTTPException(status_code=400, detail="유효한 확인 키가 필요합니다.")
    safe_limit = max(1, min(500, limit))

    rows = (
        db.query(PostServiceEntry, User)
        .join(User, PostServiceEntry.user_id == User.id)
        .filter(
            PostServiceEntry.host_type == "page",
            PostServiceEntry.host_key == safe_key,
            PostServiceEntry.service_id == "confirm",
        )
        .order_by(PostServiceEntry.updated_at.desc())
        .limit(safe_limit)
        .all()
    )
    items: List[Dict[str, Any]] = []
    for entry, u in rows:
        meta = entry.payload_json if isinstance(entry.payload_json, dict) else {}
        username = u.username or meta.get("username") or ""
        real_name = u.real_name or meta.get("real_name") or username or "알 수 없음"
        method = meta.get("method") or ("biometric" if entry.value_str == "BIOMETRIC" else "button")
        items.append(
            {
                "id": entry.id,
                "user_id": entry.user_id,
                "username": username,
                "real_name": real_name,
                "user_summary": real_name,
                "method": method,
                "device_name": meta.get("device_name") or None,
                "ip_address": None,
                "confirmed_at": entry.updated_at.isoformat() if entry.updated_at else None,
            }
        )
    return {
        "confirm_key": safe_key,
        "total_count": len(items),
        "confirmers": items,
    }


# --- [승인 · 결재 (approval)] ---

def get_page_approval_status(
    db: Session,
    approval_key: str,
    current_user: Optional[User],
    page_slug: Optional[str] = None,
) -> Dict[str, Any]:
    db_page = _resolve_and_check_page_access(db, page_slug, current_user)
    return service_entry_service.get_page_service_summary(
        db=db,
        service_id="approval",
        entry_key=approval_key,
        current_user=current_user,
        host_obj=db_page,
    )


def submit_page_approval(
    db: Session,
    approval_key: str,
    status_value: str,
    comment: Optional[str],
    title: Optional[str],
    current_user: User,
    page_slug: Optional[str] = None,
) -> Dict[str, Any]:
    db_page = _resolve_and_check_page_access(db, page_slug, current_user)
    server_cfg = _get_widget_server_config(db, "approval")
    server_cfg.setdefault("approveRank", DEFAULT_APPROVE_MIN_RANK)
    return service_entry_service.upsert_page_service_entry(
        db=db,
        service_id="approval",
        entry_key=approval_key,
        current_user=current_user,
        value_str=status_value,
        payload={"comment": comment or ""},
        server_config=server_cfg,
        label_title=title,
        page_slug=page_slug,
        host_obj=db_page,
    )


# --- [공용 페이지 위젯 엔트리 (reaction, attendance, vote, rating, bookmark, subscribe, share, report)] ---

def get_page_widget_entry(
    db: Session,
    service_id: str,
    entry_key: str,
    current_user: Optional[User],
    page_slug: Optional[str] = None,
) -> Dict[str, Any]:
    db_page = _resolve_and_check_page_access(db, page_slug, current_user)
    return service_entry_service.get_page_service_summary(
        db=db,
        service_id=service_id,
        entry_key=entry_key,
        current_user=current_user,
        host_obj=db_page,
    )


def upsert_page_widget_entry(
    db: Session,
    service_id: str,
    entry_key: str,
    current_user: User,
    value_str: Optional[str] = None,
    value_num: Optional[int] = None,
    payload: Optional[Dict[str, Any]] = None,
    title: Optional[str] = None,
    page_slug: Optional[str] = None,
) -> Dict[str, Any]:
    db_page = _resolve_and_check_page_access(db, page_slug, current_user)
    server_cfg = _get_widget_server_config(db, service_id)
    return service_entry_service.upsert_page_service_entry(
        db=db,
        service_id=service_id,
        entry_key=entry_key,
        current_user=current_user,
        value_str=value_str,
        value_num=value_num,
        payload=payload,
        server_config=server_cfg,
        label_title=title,
        page_slug=page_slug,
        host_obj=db_page,
    )


def delete_page_widget_entry(
    db: Session,
    service_id: str,
    entry_key: str,
    current_user: User,
    page_slug: Optional[str] = None,
) -> Dict[str, Any]:
    db_page = _resolve_and_check_page_access(db, page_slug, current_user)
    return service_entry_service.delete_page_service_entry(
        db=db,
        service_id=service_id,
        entry_key=entry_key,
        current_user=current_user,
        host_obj=db_page,
    )
