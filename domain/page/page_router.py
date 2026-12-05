from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session
from database import get_db
from domain.page import page_schema, page_crud
from domain.user.user_router import get_current_user, get_current_user_optional, check_rank
from core.audit import safe_log_audit
from core.deps import require_app_permission
from core.permission import can_access_page
from core.view_counter import should_count_view
from models import User, AuditLog, BiometricAuthLog
from typing import List, Optional
from datetime import datetime, timedelta
from pydantic import BaseModel

router = APIRouter(
    prefix="/v1/page",
    tags=["page"]
)

# 🏛️ AppRegistry 거버넌스 연동 실시간 권한 가드 (CUSTOM 'page' 앱)
check_page_admin = require_app_permission("page", action="read")
check_page_admin_write = require_app_permission("page", action="write")

# --- [관리자용 API] ---

@router.get("/admin/list", response_model=List[page_schema.PageSimpleResponse])
def admin_list_pages(
    db: Session = Depends(get_db),
    current_admin: User = Depends(check_page_admin)
):
    """관리자용 전체 페이지 목록"""
    return page_crud.get_page_list(db)

@router.post("/admin/create", response_model=page_schema.PageResponse)
def admin_create_page(
    page_in: page_schema.PageCreate,
    db: Session = Depends(get_db),
    current_admin: User = Depends(check_page_admin_write)
):
    """신규 페이지 생성 (슬러그 중복 체크 포함)"""
    existing = page_crud.get_page_by_slug(db, page_in.slug)
    if existing:
        raise HTTPException(status_code=400, detail="이미 존재하는 슬러그입니다.")
    created = page_crud.create_page(db, page_in)
    safe_log_audit(
        db=db,
        app_id="page",
        log_type="CHANGE",
        action="PAGE_CREATE",
        title=f"페이지 생성: {created.title} ({created.slug})",
        user=current_admin,
        resource_type="page",
        resource_id=str(created.id),
    )
    return created

@router.put("/admin/update", response_model=page_schema.PageResponse)
def admin_update_page(
    page_in: page_schema.PageUpdate,
    db: Session = Depends(get_db),
    current_admin: User = Depends(check_page_admin_write)
):
    """기존 페이지 수정"""
    db_page = page_crud.get_page_by_id(db, page_in.id)
    if not db_page:
        raise HTTPException(status_code=404, detail="페이지를 찾을 수 없습니다.")
    
    # 슬러그 변경 시 중복 체크
    if db_page.slug != page_in.slug:
        existing = page_crud.get_page_by_slug(db, page_in.slug)
        if existing:
            raise HTTPException(status_code=400, detail="이미 사용 중인 슬러그입니다.")
            
    updated = page_crud.update_page(db, db_page, page_in)
    safe_log_audit(
        db=db,
        app_id="page",
        log_type="CHANGE",
        action="PAGE_UPDATE",
        title=f"페이지 수정: {updated.title} ({updated.slug})",
        user=current_admin,
        resource_type="page",
        resource_id=str(updated.id),
    )
    return updated

@router.delete("/admin/delete/{page_id}")
def admin_delete_page(
    page_id: int,
    db: Session = Depends(get_db),
    current_admin: User = Depends(check_page_admin_write)
):
    """페이지 삭제"""
    db_page = page_crud.get_page_by_id(db, page_id)
    if not db_page:
        raise HTTPException(status_code=404, detail="페이지를 찾을 수 없습니다.")
    title_snapshot, slug_snapshot = db_page.title, db_page.slug
    page_crud.delete_page(db, db_page)
    safe_log_audit(
        db=db,
        app_id="page",
        log_type="CHANGE",
        action="PAGE_DELETE",
        title=f"페이지 삭제: {title_snapshot} ({slug_snapshot})",
        user=current_admin,
        resource_type="page",
        resource_id=str(page_id),
    )
    return {"message": "success"}

# --- [사용자용 API] ---

@router.get("/public/list", response_model=List[page_schema.PageSimpleResponse])
def get_public_pages(
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional)
):
    """사용자용 공개 페이지 목록 조회 (발행 상태 및 4단계 권한 필터링 적용)"""
    all_published = page_crud.get_public_page_list(db)
    # 로그인 유저 랭크 및 권한 기반 필터링
    allowed = [p for p in all_published if can_access_page(current_user, p, action="read")]
    return allowed

@router.get("/detail/{slug}", response_model=page_schema.PageResponse)
def get_page_detail(
    slug: str,
    request: Request,
    count_view: bool = True,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional)
):
    """사용자용 페이지 상세 조회 (게시일시, 활성화, 4단계 권한 체크 포함)"""
    db_page = page_crud.get_page_by_slug(db, slug)
    if not db_page:
        raise HTTPException(status_code=404, detail="존재하지 않는 페이지입니다.")
    
    # 🛡️ [정책재정의.md 4단계 권한 입구 검문: 1.root ➔ 2.deny ➔ 3.allow ➔ 4.min_rank]
    if not can_access_page(current_user, db_page, action="read"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"'{db_page.title}' 페이지 열람 권한이 없습니다."
        )
    
    # 🚨 [보안 보강] 시스템 활성화 여부 체크
    if not db_page.is_active:
        if db_page.redirect_url:
            raise HTTPException(status_code=307, detail={"redirect": db_page.redirect_url})
        raise HTTPException(status_code=403, detail="현재 비활성화된 페이지입니다.")

    # 공개 상태 체크
    if db_page.status != "PUBLISHED":
        raise HTTPException(status_code=403, detail="아직 공개되지 않은 페이지입니다.")
    
    # 게시 일시 체크
    if db_page.published_at > datetime.now():
        raise HTTPException(status_code=403, detail="공개 예정인 페이지입니다.")
        
    # 1) 조회수 증가 (편집 모드 제외 + Redis 24시간 TTL 중복 방지)
    if count_view and should_count_view("page", db_page.slug, request, current_user):
        page_crud.increment_view_count(db, db_page)

    # 2) 열람자 이력 기록 (조회수와 별도 Redis 키 'page_log' + 10분 TTL 중복 방지)
    if count_view and should_count_view("page_log", db_page.slug, request, current_user, ttl_seconds=600):
        safe_log_audit(
            db=db,
            app_id="page",
            log_type="ACCESS",
            action="PAGE_VIEW",
            title=f"페이지 열람: {db_page.title} ({db_page.slug})",
            user=current_user,
            resource_type="page",
            resource_id=str(db_page.slug),
            metadata={
                "page_id": db_page.id,
                "slug": db_page.slug,
                "username": getattr(current_user, "username", None) if current_user else None,
                "real_name": getattr(current_user, "real_name", None) if current_user else None,
            },
        )
    
    return db_page


@router.get("/admin/viewers/{slug}")
def get_page_viewers(
    slug: str,
    limit: int = 50,
    db: Session = Depends(get_db),
    current_admin: User = Depends(check_page_admin),
):
    """[관리자용] 특정 페이지(slug)를 열람한 사용자 아이디·이름·시각 이력 조회"""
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


class PageReadConfirmPayload(BaseModel):
    method: str = "button"  # "button" | "biometric"
    title: Optional[str] = None
    device_name: Optional[str] = None


def _build_confirm_status(db: Session, confirm_key: str, current_user: Optional[User]) -> dict:
    logs = (
        db.query(AuditLog)
        .filter(
            AuditLog.app_id == "page",
            AuditLog.action == "PAGE_READ_CONFIRM",
            AuditLog.resource_id == confirm_key,
        )
        .order_by(AuditLog.created_at.desc())
        .all()
    )
    unique_users = set()
    my_confirm = None
    for row in logs:
        if row.user_id is not None:
            unique_users.add(row.user_id)
        if current_user and row.user_id == current_user.id and my_confirm is None:
            meta = row.metadata_payload if isinstance(row.metadata_payload, dict) else {}
            my_confirm = {
                "method": meta.get("method", "button"),
                "device_name": meta.get("device_name"),
                "confirmed_at": row.created_at.isoformat() if row.created_at else None,
            }

    return {
        "confirm_key": confirm_key,
        "confirmed": my_confirm is not None,
        "method": my_confirm["method"] if my_confirm else None,
        "device_name": my_confirm["device_name"] if my_confirm else None,
        "confirmed_at": my_confirm["confirmed_at"] if my_confirm else None,
        "total_count": len(unique_users),
    }


@router.get("/confirm/{confirm_key}")
def get_page_read_confirm_status(
    confirm_key: str,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional),
):
    """특정 문서/페이지(confirm_key)에 대한 현재 사용자의 필독 확인 상태 및 전체 확인 인원 조회"""
    safe_key = confirm_key.strip()[:120]
    if not safe_key:
        raise HTTPException(status_code=400, detail="유효한 확인 키가 필요합니다.")
    return _build_confirm_status(db, safe_key, current_user)


@router.post("/confirm/{confirm_key}")
def submit_page_read_confirm(
    confirm_key: str,
    payload: PageReadConfirmPayload,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """필독 확인(일반 버튼 또는 WebAuthn 지문 서명) 기록"""
    safe_key = confirm_key.strip()[:120]
    if not safe_key:
        raise HTTPException(status_code=400, detail="유효한 확인 키가 필요합니다.")

    method = "biometric" if payload.method == "biometric" else "button"
    verified_device = (payload.device_name or "").strip() or None

    if method == "biometric":
        # 최근 120초 이내 WebAuthn 지문 서명 검증 통과 이력 서버측 교차 검증
        cutoff = datetime.now() - timedelta(seconds=120)
        recent_bio = (
            db.query(BiometricAuthLog)
            .filter(
                BiometricAuthLog.user_id == current_user.id,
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
        if not verified_device and recent_bio.device_name:
            verified_device = recent_bio.device_name

    # 이미 동일 방식으로 확인했는지 체크 (일반 확인 → 지문 서명 업그레이드는 허용)
    existing = _build_confirm_status(db, safe_key, current_user)
    if existing["confirmed"] and (existing["method"] == "biometric" or method == "button"):
        return existing

    label_title = (payload.title or safe_key).strip()[:120]
    method_label = "지문인식 서명" if method == "biometric" else "필독 확인"
    safe_log_audit(
        db=db,
        app_id="page",
        log_type="CHANGE",
        action="PAGE_READ_CONFIRM",
        title=f"{method_label}: {label_title} ({safe_key})",
        user=current_user,
        resource_type="page_confirm",
        resource_id=safe_key,
        metadata={
            "method": method,
            "device_name": verified_device,
            "title": label_title,
            "username": getattr(current_user, "username", None),
            "real_name": getattr(current_user, "real_name", None),
        },
    )
    return _build_confirm_status(db, safe_key, current_user)


@router.get("/admin/confirmers/{confirm_key}")
def get_page_read_confirmers(
    confirm_key: str,
    limit: int = 200,
    db: Session = Depends(get_db),
    current_admin: User = Depends(check_page_admin),
):
    """[관리자용] 특정 필독 확인(confirm_key)에 서명/확인한 사용자 명단 조회"""
    safe_key = confirm_key.strip()[:120]
    if not safe_key:
        raise HTTPException(status_code=400, detail="유효한 확인 키가 필요합니다.")
    safe_limit = max(1, min(500, limit))
    logs = (
        db.query(AuditLog)
        .filter(
            AuditLog.app_id == "page",
            AuditLog.action == "PAGE_READ_CONFIRM",
            AuditLog.resource_id == safe_key,
        )
        .order_by(AuditLog.created_at.desc())
        .limit(safe_limit)
        .all()
    )
    seen_users = set()
    items = []
    for row in logs:
        # 동일 사용자가 일반 확인 후 지문 서명으로 업그레이드한 경우 최신 1건만 노출
        if row.user_id is not None:
            if row.user_id in seen_users:
                continue
            seen_users.add(row.user_id)
        meta = row.metadata_payload if isinstance(row.metadata_payload, dict) else {}
        username = meta.get("username") or ""
        real_name = meta.get("real_name") or row.user_summary or username or "알 수 없음"
        items.append(
            {
                "id": row.id,
                "user_id": row.user_id,
                "username": username,
                "real_name": real_name,
                "user_summary": row.user_summary or real_name,
                "method": meta.get("method", "button"),
                "device_name": meta.get("device_name") or None,
                "ip_address": row.ip_address,
                "confirmed_at": row.created_at.isoformat() if row.created_at else None,
            }
        )
    return {
        "confirm_key": safe_key,
        "total_count": len(items),
        "confirmers": items,
    }


class PageApprovalPayload(BaseModel):
    status: str = "APPROVED"  # "APPROVED" | "REJECTED" | "PENDING"
    comment: Optional[str] = ""
    title: Optional[str] = None
    min_approve_rank: Optional[int] = 4


def _build_page_approval_summary(db: Session, approval_key: str, current_user: Optional[User]) -> dict:
    logs = (
        db.query(AuditLog)
        .filter(
            AuditLog.app_id == "page",
            AuditLog.action == "PAGE_APPROVAL",
            AuditLog.resource_id == approval_key,
        )
        .order_by(AuditLog.created_at.desc())
        .limit(100)
        .all()
    )
    seen_users = set()
    entries = []
    counts = {"APPROVED": 0, "REJECTED": 0, "PENDING": 0}
    my_entry = None
    for row in logs:
        if row.user_id is not None:
            if row.user_id in seen_users:
                continue
            seen_users.add(row.user_id)
        meta = row.metadata_payload if isinstance(row.metadata_payload, dict) else {}
        st = str(meta.get("status") or "PENDING").upper()
        if st not in counts:
            st = "PENDING"
        counts[st] += 1
        item = {
            "id": row.id,
            "user_id": row.user_id,
            "username": meta.get("username") or "",
            "display_name": row.user_summary or meta.get("real_name") or meta.get("username") or "관리자",
            "status": st,
            "comment": meta.get("comment") or "",
            "decided_at": row.created_at.isoformat() if row.created_at else None,
        }
        entries.append(item)
        if current_user and row.user_id == current_user.id and my_entry is None:
            my_entry = item

    latest_status = entries[0]["status"] if entries else "PENDING"
    return {
        "approval_key": approval_key,
        "latest_status": latest_status,
        "counts": counts,
        "entries": entries,
        "my_entry": my_entry,
    }


@router.get("/approval/{approval_key}")
def get_page_approval_status(
    approval_key: str,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional),
):
    """페이지 내 승인·결재 위젯 상태 및 결재 이력 조회"""
    safe_key = approval_key.strip()[:120]
    if not safe_key:
        raise HTTPException(status_code=400, detail="유효한 결재 키가 필요합니다.")
    return _build_page_approval_summary(db, safe_key, current_user)


@router.post("/approval/{approval_key}")
def submit_page_approval(
    approval_key: str,
    payload: PageApprovalPayload,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """페이지 내 승인·결재 위젯 결재 처리 (승인/반려/보류)"""
    safe_key = approval_key.strip()[:120]
    if not safe_key:
        raise HTTPException(status_code=400, detail="유효한 결재 키가 필요합니다.")

    req_rank = max(1, min(9, int(payload.min_approve_rank or 4)))
    if current_user.rank() < req_rank:
        raise HTTPException(
            status_code=403,
            detail=f"결재 권한이 없습니다. (최소 Lv.{req_rank} 이상 필요)",
        )

    st = (payload.status or "APPROVED").strip().upper()
    if st not in {"APPROVED", "REJECTED", "PENDING"}:
        raise HTTPException(status_code=400, detail="유효하지 않은 결재 상태입니다.")

    label_title = (payload.title or safe_key).strip()[:120]
    comment_text = (payload.comment or "").strip()[:300]
    status_kr = "승인" if st == "APPROVED" else "반려" if st == "REJECTED" else "보류"

    safe_log_audit(
        db=db,
        app_id="page",
        log_type="CHANGE",
        action="PAGE_APPROVAL",
        title=f"페이지 결재 ({status_kr}): {label_title}",
        user=current_user,
        resource_type="page_approval",
        resource_id=safe_key,
        message=comment_text or None,
        metadata={
            "status": st,
            "comment": comment_text,
            "title": label_title,
            "username": getattr(current_user, "username", None),
            "real_name": getattr(current_user, "real_name", None),
        },
    )
    return _build_page_approval_summary(db, safe_key, current_user)


PAGE_WIDGET_SERVICES = {
    "reaction",
    "attendance",
    "vote",
    "rating",
    "bookmark",
    "subscribe",
    "share",
    "report",
}


class PageWidgetEntryPayload(BaseModel):
    value_str: Optional[str] = None
    value_num: Optional[int] = None
    payload: Optional[dict] = None
    title: Optional[str] = None


def _build_page_widget_summary(
    db: Session, service_id: str, entry_key: str, current_user: Optional[User]
) -> dict:
    action_name = f"PAGE_WIDGET_{service_id.upper()}"
    logs = (
        db.query(AuditLog)
        .filter(
            AuditLog.app_id == "page",
            AuditLog.action == action_name,
            AuditLog.resource_id == entry_key,
        )
        .order_by(AuditLog.created_at.desc())
        .limit(500)
        .all()
    )

    seen_users = set()
    entries = []
    uid = current_user.id if current_user else None
    my_entry = None

    for row in logs:
        if row.user_id is not None:
            if row.user_id in seen_users:
                continue
            seen_users.add(row.user_id)
        meta = row.metadata_payload if isinstance(row.metadata_payload, dict) else {}
        if meta.get("cleared") is True:
            continue
        item = {
            "id": row.id,
            "user_id": row.user_id,
            "display_name": row.user_summary or meta.get("real_name") or meta.get("username") or "회원",
            "value_str": meta.get("value_str"),
            "value_num": meta.get("value_num"),
            "payload": meta.get("payload") if isinstance(meta.get("payload"), dict) else {},
            "updated_at": row.created_at.isoformat() if row.created_at else None,
        }
        entries.append(item)
        if uid is not None and row.user_id == uid and my_entry is None:
            my_entry = item

    base = {
        "service_id": service_id,
        "entry_key": entry_key,
        "total_count": len(entries),
        "my_entry": my_entry,
    }

    if service_id == "reaction":
        counts: dict = {}
        for e in entries:
            v = str(e.get("value_str") or "").strip().lower()
            if v:
                counts[v] = counts.get(v, 0) + 1
        base.update({"counts": counts, "my_reaction": my_entry["value_str"] if my_entry else None})
        return base

    if service_id == "attendance":
        counts = {"ATTEND": 0, "ABSENT": 0, "MAYBE": 0}
        for e in entries:
            st = str(e.get("value_str") or "ATTEND").upper()
            if st in counts:
                counts[st] += 1
        base.update({"counts": counts, "entries": entries})
        return base

    if service_id == "vote":
        counts = {}
        for e in entries:
            choices = (e.get("payload") or {}).get("choices")
            if isinstance(choices, list) and choices:
                for ch in choices:
                    k = str(ch)
                    counts[k] = counts.get(k, 0) + 1
            elif e.get("value_str"):
                k = str(e["value_str"])
                counts[k] = counts.get(k, 0) + 1
        base.update({"counts": counts, "entries": entries})
        return base

    if service_id == "rating":
        scores = [int(e["value_num"]) for e in entries if isinstance(e.get("value_num"), int) and 1 <= e["value_num"] <= 5]
        avg = round(sum(scores) / len(scores), 2) if scores else 0.0
        base.update({"average": avg, "entries": entries})
        return base

    if service_id == "bookmark":
        base.update({"bookmarked": my_entry is not None})
        return base

    if service_id == "subscribe":
        base.update({"subscribed": my_entry is not None})
        return base

    if service_id == "share":
        total_shares = sum(int(e.get("value_num") or 1) for e in entries)
        base.update({"total_shares": total_shares})
        return base

    if service_id == "report":
        base.update({"reported": my_entry is not None})
        return base

    return base


@router.get("/widget-entry/{service_id}/{entry_key}")
def get_page_widget_entry(
    service_id: str,
    entry_key: str,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional),
):
    sid = (service_id or "").strip().lower()
    if sid not in PAGE_WIDGET_SERVICES:
        raise HTTPException(status_code=400, detail=f"지원하지 않는 위젯 서비스입니다: {sid}")
    safe_key = entry_key.strip()[:120]
    return _build_page_widget_summary(db, sid, safe_key, current_user)


@router.post("/widget-entry/{service_id}/{entry_key}")
def upsert_page_widget_entry(
    service_id: str,
    entry_key: str,
    body: Optional[PageWidgetEntryPayload] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    sid = (service_id or "").strip().lower()
    if sid not in PAGE_WIDGET_SERVICES:
        raise HTTPException(status_code=400, detail=f"지원하지 않는 위젯 서비스입니다: {sid}")
    safe_key = entry_key.strip()[:120]

    val_str = body.value_str if body else None
    val_num = body.value_num if body else None
    extra_payload = dict(body.payload) if (body and isinstance(body.payload, dict)) else {}
    label_title = (body.title if body and body.title else safe_key).strip()[:120]

    current_summary = _build_page_widget_summary(db, sid, safe_key, current_user)
    my_prev = current_summary.get("my_entry")
    cleared = False

    if sid == "reaction":
        rtype = (val_str or "like").strip().lower()
        if my_prev and my_prev.get("value_str") == rtype:
            cleared = True
        val_str = rtype
    elif sid == "attendance":
        st = (val_str or "ATTEND").strip().upper()
        if st not in {"ATTEND", "ABSENT", "MAYBE"}:
            raise HTTPException(status_code=400, detail="유효하지 않은 참석 상태입니다.")
        max_cap = extra_payload.get("max_capacity")
        if st == "ATTEND" and isinstance(max_cap, int) and max_cap > 0:
            cur_attends = current_summary.get("counts", {}).get("ATTEND", 0)
            already_attending = bool(my_prev and my_prev.get("value_str") == "ATTEND")
            if not already_attending and cur_attends >= max_cap:
                raise HTTPException(status_code=409, detail=f"참석 정원({max_cap}명)이 마감되었습니다.")
        val_str = st
    elif sid == "vote":
        choices = extra_payload.get("choices")
        if isinstance(choices, list) and choices:
            cleaned = [str(c).strip() for c in choices if str(c).strip()]
            if not cleaned:
                raise HTTPException(status_code=400, detail="투표 항목을 선택해 주세요.")
            extra_payload["choices"] = cleaned
            val_str = cleaned[0][:120]
        elif val_str and val_str.strip():
            val_str = val_str.strip()[:120]
            extra_payload["choices"] = [val_str]
        else:
            raise HTTPException(status_code=400, detail="투표 항목을 선택해 주세요.")
    elif sid == "rating":
        score = int(val_num or 0)
        if score < 1 or score > 5:
            raise HTTPException(status_code=400, detail="별점은 1~5점 사이여야 합니다.")
        val_num = score
        val_str = str(score)
    elif sid in {"bookmark", "subscribe"}:
        if my_prev is not None:
            cleared = True
        val_str = "BOOKMARKED" if sid == "bookmark" else "SUBSCRIBED"
    elif sid == "share":
        prev_cnt = int(my_prev.get("value_num") or 0) if my_prev else 0
        val_num = prev_cnt + 1
        val_str = (val_str or "LINK").strip().upper()[:40]
    elif sid == "report":
        val_str = (val_str or "부적절한 페이지").strip()[:120]

    log_type = "SECURITY" if sid == "report" else "CHANGE"
    severity = "WARN" if sid == "report" else "INFO"

    safe_log_audit(
        db=db,
        app_id="page",
        log_type=log_type,
        severity=severity,
        action=f"PAGE_WIDGET_{sid.upper()}",
        title=f"페이지 위젯({sid}): {label_title}",
        user=current_user,
        resource_type="page_widget",
        resource_id=safe_key,
        message=str(extra_payload.get("detail") or "") or None,
        metadata={
            "value_str": val_str,
            "value_num": val_num,
            "payload": extra_payload,
            "cleared": cleared,
            "username": getattr(current_user, "username", None),
            "real_name": getattr(current_user, "real_name", None),
        },
    )
    return _build_page_widget_summary(db, sid, safe_key, current_user)


@router.delete("/widget-entry/{service_id}/{entry_key}")
def delete_page_widget_entry(
    service_id: str,
    entry_key: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    sid = (service_id or "").strip().lower()
    if sid not in PAGE_WIDGET_SERVICES:
        raise HTTPException(status_code=400, detail=f"지원하지 않는 위젯 서비스입니다: {sid}")
    safe_key = entry_key.strip()[:120]
    safe_log_audit(
        db=db,
        app_id="page",
        log_type="CHANGE",
        action=f"PAGE_WIDGET_{sid.upper()}",
        title=f"페이지 위젯({sid}) 취소: {safe_key}",
        user=current_user,
        resource_type="page_widget",
        resource_id=safe_key,
        metadata={
            "cleared": True,
            "username": getattr(current_user, "username", None),
            "real_name": getattr(current_user, "real_name", None),
        },
    )
    return _build_page_widget_summary(db, sid, safe_key, current_user)
