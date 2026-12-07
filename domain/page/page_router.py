from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from core.audit import safe_log_audit
from core.deps import require_app_permission
from core.permission import can_access_page
from core.view_counter import should_count_view
from database import get_db
from domain.page import page_crud, page_schema, page_service
from domain.user.user_router import get_current_user, get_current_user_optional
from models import User

router = APIRouter(
    prefix="/v1/page",
    tags=["page"],
)

# 🏛️ AppRegistry 거버넌스 연동 실시간 권한 가드 (CUSTOM 'page' 앱)
check_page_admin = require_app_permission("page", action="read")
check_page_admin_write = require_app_permission("page", action="write")


class PageReadConfirmPayload(BaseModel):
    method: str = "button"  # "button" | "biometric"
    title: Optional[str] = None
    device_name: Optional[str] = None
    page_slug: Optional[str] = None


class PageApprovalPayload(BaseModel):
    status: str = "APPROVED"  # "APPROVED" | "REJECTED" | "PENDING"
    comment: Optional[str] = ""
    title: Optional[str] = None
    page_slug: Optional[str] = None


class PageWidgetEntryPayload(BaseModel):
    value_str: Optional[str] = None
    value_num: Optional[int] = None
    payload: Optional[dict] = None
    title: Optional[str] = None
    page_slug: Optional[str] = None


# --- [관리자용 API] ---

@router.get("/admin/list", response_model=List[page_schema.PageSimpleResponse])
def admin_list_pages(
    db: Session = Depends(get_db),
    current_admin: User = Depends(check_page_admin),
):
    """관리자용 전체 페이지 목록"""
    return page_crud.get_page_list(db)


@router.post("/admin/create", response_model=page_schema.PageResponse)
def admin_create_page(
    page_in: page_schema.PageCreate,
    db: Session = Depends(get_db),
    current_admin: User = Depends(check_page_admin_write),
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
    return page_crud.attach_footer_page(db, created)


@router.put("/admin/update", response_model=page_schema.PageResponse)
def admin_update_page(
    page_in: page_schema.PageUpdate,
    db: Session = Depends(get_db),
    current_admin: User = Depends(check_page_admin_write),
):
    """기존 페이지 수정"""
    db_page = page_crud.get_page_by_id(db, page_in.id)
    if not db_page:
        raise HTTPException(status_code=404, detail="페이지를 찾을 수 없습니다.")

    if db_page.slug != page_in.slug:
        existing = page_crud.get_page_by_slug(db, page_in.slug)
        if existing:
            raise HTTPException(status_code=400, detail="이미 사용 중인 슬러그입니다.")

    page_crud.save_page_revision(db, db_page, actor=current_admin, reason="UPDATE")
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
    return page_crud.attach_footer_page(db, updated)


@router.delete("/admin/delete/{page_id}")
def admin_delete_page(
    page_id: int,
    db: Session = Depends(get_db),
    current_admin: User = Depends(check_page_admin_write),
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


@router.get("/admin/{page_id}/revisions")
def admin_list_page_revisions(
    page_id: int,
    limit: int = 20,
    db: Session = Depends(get_db),
    current_admin: User = Depends(check_page_admin),
):
    """[관리자용] 페이지 수정 이력(버전 스냅샷) 목록 조회"""
    db_page = page_crud.get_page_by_id(db, page_id)
    if not db_page:
        raise HTTPException(status_code=404, detail="페이지를 찾을 수 없습니다.")
    return {
        "page_id": page_id,
        "slug": db_page.slug,
        "revisions": page_crud.list_page_revisions(db, page_id, limit=limit),
    }


@router.post("/admin/{page_id}/revisions/{rev_id}/restore", response_model=page_schema.PageResponse)
def admin_restore_page_revision(
    page_id: int,
    rev_id: int,
    db: Session = Depends(get_db),
    current_admin: User = Depends(check_page_admin_write),
):
    """[관리자용] 특정 리비전으로 페이지 1클릭 롤백"""
    db_page = page_crud.get_page_by_id(db, page_id)
    if not db_page:
        raise HTTPException(status_code=404, detail="페이지를 찾을 수 없습니다.")
    restored = page_crud.restore_page_revision(db, db_page, rev_id, actor=current_admin)
    if not restored:
        raise HTTPException(status_code=404, detail="복원할 리비전을 찾을 수 없습니다.")
    safe_log_audit(
        db=db,
        app_id="page",
        log_type="CHANGE",
        action="PAGE_RESTORE",
        title=f"페이지 롤백: {restored.title} (리비전 #{rev_id})",
        user=current_admin,
        resource_type="page",
        resource_id=str(restored.id),
    )
    return restored


@router.post("/admin/{page_id}/duplicate", response_model=page_schema.PageResponse)
def admin_duplicate_page(
    page_id: int,
    db: Session = Depends(get_db),
    current_admin: User = Depends(check_page_admin_write),
):
    """[관리자용] 기존 페이지를 DRAFT 복사본으로 복제"""
    db_page = page_crud.get_page_by_id(db, page_id)
    if not db_page:
        raise HTTPException(status_code=404, detail="페이지를 찾을 수 없습니다.")
    duplicated = page_crud.duplicate_page(db, db_page)
    safe_log_audit(
        db=db,
        app_id="page",
        log_type="CHANGE",
        action="PAGE_DUPLICATE",
        title=f"페이지 복제: {db_page.slug} -> {duplicated.slug}",
        user=current_admin,
        resource_type="page",
        resource_id=str(duplicated.id),
    )
    return duplicated


# --- [사용자용 API] ---

@router.get("/public/list", response_model=List[page_schema.PageSimpleResponse])
def get_public_pages(
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional),
):
    """사용자용 공개 페이지 목록 조회 (발행 상태 및 4단계 권한 필터링 적용)"""
    all_published = page_crud.get_public_page_list(db)
    return [p for p in all_published if can_access_page(current_user, p, action="read")]


@router.get("/detail/{slug}", response_model=page_schema.PageResponse)
def get_page_detail(
    slug: str,
    request: Request,
    count_view: bool = True,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional),
):
    """사용자용 페이지 상세 조회 (게시일시, 활성화, 4단계 권한 체크 포함)"""
    db_page = page_crud.get_page_by_slug(db, slug)
    if not db_page:
        raise HTTPException(status_code=404, detail="존재하지 않는 페이지입니다.")

    if not can_access_page(current_user, db_page, action="read"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"'{db_page.title}' 페이지 열람 권한이 없습니다.",
        )

    # 관리자 편집 진입(count_view=False) 시 DRAFT/비활성/예약 페이지도 열람 허용
    is_page_editor = False
    if not count_view and current_user is not None:
        from core.permission import can_access_app
        from models import AppRegistry
        page_app = db.query(AppRegistry).filter(AppRegistry.app_id == "page").first()
        is_page_editor = bool(
            (getattr(current_user, "profile", None) and (current_user.profile.rank_level or 0) >= 9)
            or (page_app and can_access_app(current_user, page_app, action="write"))
        )

    if not db_page.is_active and not is_page_editor:
        if db_page.redirect_url:
            raise HTTPException(status_code=307, detail={"redirect": db_page.redirect_url})
        raise HTTPException(status_code=403, detail="현재 비활성화된 페이지입니다.")

    if db_page.status != "PUBLISHED" and not is_page_editor:
        raise HTTPException(status_code=403, detail="아직 공개되지 않은 페이지입니다.")

    if db_page.published_at > datetime.now() and not is_page_editor:
        raise HTTPException(status_code=403, detail="공개 예정인 페이지입니다.")

    if count_view and should_count_view("page", db_page.slug, request, current_user):
        page_crud.increment_view_count(db, db_page)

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

    return page_crud.attach_footer_page(db, db_page)


@router.get("/admin/viewers/{slug}")
def get_page_viewers(
    slug: str,
    limit: int = 50,
    db: Session = Depends(get_db),
    current_admin: User = Depends(check_page_admin),
):
    """[관리자용] 특정 페이지(slug) 열람자 이력 조회"""
    return page_service.get_page_viewers(db, slug=slug, limit=limit)


@router.get("/confirm/{confirm_key}")
def get_page_read_confirm_status(
    confirm_key: str,
    page_slug: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional),
):
    """특정 문서/페이지(confirm_key)에 대한 현재 사용자의 필독 확인 상태 및 전체 확인 인원 조회"""
    return page_service.get_page_read_confirm_status(
        db=db,
        confirm_key=confirm_key,
        current_user=current_user,
        page_slug=page_slug,
    )


@router.post("/confirm/{confirm_key}")
def submit_page_read_confirm(
    confirm_key: str,
    payload: PageReadConfirmPayload,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """필독 확인(일반 버튼 또는 WebAuthn 지문 서명) 기록"""
    return page_service.submit_page_read_confirm(
        db=db,
        confirm_key=confirm_key,
        method=payload.method,
        title=payload.title,
        device_name=payload.device_name,
        current_user=current_user,
        page_slug=payload.page_slug,
    )


@router.get("/admin/confirmers/{confirm_key}")
def get_page_read_confirmers(
    confirm_key: str,
    limit: int = 200,
    db: Session = Depends(get_db),
    current_admin: User = Depends(check_page_admin),
):
    """[관리자용] 특정 필독 확인(confirm_key)에 서명/확인한 사용자 명단 조회"""
    return page_service.get_page_read_confirmers(db=db, confirm_key=confirm_key, limit=limit)


@router.get("/approval/{approval_key}")
def get_page_approval_status(
    approval_key: str,
    page_slug: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional),
):
    """페이지 내 승인·결재 위젯 상태 및 결재 이력 조회"""
    return page_service.get_page_approval_status(
        db=db,
        approval_key=approval_key,
        current_user=current_user,
        page_slug=page_slug,
    )


@router.post("/approval/{approval_key}")
def submit_page_approval(
    approval_key: str,
    payload: PageApprovalPayload,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """페이지 내 승인·결재 위젯 결재 처리 (서버측 최소 랭크 정책 강제)"""
    return page_service.submit_page_approval(
        db=db,
        approval_key=approval_key,
        status_value=payload.status,
        comment=payload.comment,
        title=payload.title,
        current_user=current_user,
        page_slug=payload.page_slug,
    )


@router.get("/widget-entry/{service_id}/{entry_key}")
def get_page_widget_entry(
    service_id: str,
    entry_key: str,
    page_slug: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional),
):
    return page_service.get_page_widget_entry(
        db=db,
        service_id=service_id,
        entry_key=entry_key,
        current_user=current_user,
        page_slug=page_slug,
    )


@router.post("/widget-entry/{service_id}/{entry_key}")
def upsert_page_widget_entry(
    service_id: str,
    entry_key: str,
    body: Optional[PageWidgetEntryPayload] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return page_service.upsert_page_widget_entry(
        db=db,
        service_id=service_id,
        entry_key=entry_key,
        current_user=current_user,
        value_str=body.value_str if body else None,
        value_num=body.value_num if body else None,
        payload=body.payload if body else None,
        title=body.title if body else None,
        page_slug=body.page_slug if body else None,
    )


@router.delete("/widget-entry/{service_id}/{entry_key}")
def delete_page_widget_entry(
    service_id: str,
    entry_key: str,
    page_slug: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return page_service.delete_page_widget_entry(
        db=db,
        service_id=service_id,
        entry_key=entry_key,
        current_user=current_user,
        page_slug=page_slug,
    )
