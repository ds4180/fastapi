from sqlalchemy.orm import Session
from models import Page
from domain.page.page_schema import PageCreate, PageUpdate
from datetime import datetime

def get_page_list(db: Session):
    """전체 페이지 목록 조회 (삭제되지 않은 것만)"""
    return db.query(Page).filter(Page.is_deleted == False).order_by(Page.created_at.desc()).all()

def get_public_page_list(db: Session):
    """사용자용 공개 페이지 목록 조회 (삭제되지 않고 활성화 및 발행된 것만)"""
    now = datetime.now()
    return db.query(Page).filter(
        Page.is_deleted == False,
        Page.is_active == True,
        Page.status == "PUBLISHED",
        Page.published_at <= now
    ).order_by(Page.created_at.desc()).all()

def get_page_by_id(db: Session, page_id: int):
    """ID로 페이지 상세 조회"""
    return db.query(Page).filter(Page.id == page_id, Page.is_deleted == False).first()

def get_page_by_slug(db: Session, slug: str):
    """슬러그(주소)로 페이지 상세 조회 (사용자 화면용)"""
    return db.query(Page).filter(Page.slug == slug, Page.is_deleted == False).first()

def create_page(db: Session, page_in: PageCreate):
    """신규 페이지 생성 + 소속 PROTECTED 미디어 바인딩"""
    from domain.media import media_service

    db_page = Page(
        slug=page_in.slug,
        title=page_in.title,
        content=page_in.content,
        content_json=page_in.content_json,
        status=page_in.status,
        is_active=page_in.is_active,
        min_rank=page_in.min_rank,
        published_at=page_in.published_at,
        expired_at=page_in.expired_at,
        redirect_url=page_in.redirect_url,
        options=page_in.options or {},
    )
    db.add(db_page)
    db.flush()
    media_service.sync_document_media_on_save(
        db=db,
        app_id="page",
        primary_target_id=db_page.slug,
        new_content=db_page.content,
        old_content=None,
    )
    db.commit()
    db.refresh(db_page)
    return db_page

def update_page(db: Session, db_page: Page, page_in: PageUpdate):
    """기존 페이지 수정 + 본문에서 제거된 소속 미디어 레코드·파일 즉시 정리"""
    from domain.media import media_service

    old_content = db_page.content or ""
    old_slug = db_page.slug
    update_data = page_in.model_dump(exclude_unset=True)
    if update_data.get("published_at") is None:
        update_data.pop("published_at", None)
    if "options" in update_data and update_data["options"] is None:
        update_data["options"] = {}
    for key, value in update_data.items():
        setattr(db_page, key, value)
    
    db_page.updated_at = datetime.now()
    if "content" in update_data or "slug" in update_data:
        media_service.sync_document_media_on_save(
            db=db,
            app_id="page",
            primary_target_id=db_page.slug,
            new_content=db_page.content,
            old_content=old_content,
            extra_target_ids=[str(db_page.id), old_slug],
        )
    db.commit()
    db.refresh(db_page)
    return db_page

def delete_page(db: Session, db_page: Page):
    """페이지 삭제 (Soft Delete + 소속 미디어 레코드·파일 일괄 정리)"""
    from domain.media import media_service

    db_page.is_deleted = True
    db_page.delete_date = datetime.now()
    media_service.delete_document_media(
        db=db,
        app_id="page",
        target_ids=[db_page.slug, str(db_page.id)],
        content=db_page.content,
    )
    db.commit()

def increment_view_count(db: Session, db_page: Page):
    """조회수 원자적 증가 (동시성 누락 방지)"""
    db.query(Page).filter(Page.id == db_page.id).update({Page.view_count: Page.view_count + 1})
    db.commit()
    db.refresh(db_page)
    return db_page


def save_page_revision(
    db: Session,
    db_page: Page,
    actor=None,
    reason: str = "UPDATE",
):
    """페이지 수정·롤백 직전 스냅샷을 PostServiceEntry 영구 원장에 저장 (최근 30개 유지)"""
    from models import PostServiceEntry

    ts_ms = int(datetime.now().timestamp() * 1000)
    editor_name = (
        (getattr(actor, "real_name", None) or getattr(actor, "username", None) or "관리자")
        if actor
        else "시스템"
    )
    entry = PostServiceEntry(
        host_type="page",
        host_key=f"page_rev:{db_page.id}:{ts_ms}",
        page_slug=db_page.slug,
        service_id="page_revision",
        user_id=getattr(actor, "id", None),
        value_str=reason[:120],
        value_num=len(db_page.content or ""),
        payload_json={
            "title": db_page.title,
            "slug": db_page.slug,
            "content": db_page.content or "",
            "content_json": db_page.content_json,
            "status": db_page.status or "PUBLISHED",
            "editor_name": editor_name,
        },
    )
    db.add(entry)
    db.flush()

    # 페이지당 최대 30개 리비전 유지
    old_rows = (
        db.query(PostServiceEntry)
        .filter(
            PostServiceEntry.host_type == "page",
            PostServiceEntry.service_id == "page_revision",
            PostServiceEntry.host_key.like(f"page_rev:{db_page.id}:%"),
        )
        .order_by(PostServiceEntry.created_at.desc(), PostServiceEntry.id.desc())
        .offset(30)
        .all()
    )
    for old in old_rows:
        db.delete(old)
    db.commit()
    return entry


def list_page_revisions(db: Session, page_id: int, limit: int = 20):
    """특정 페이지의 수정 이력(버전 스냅샷) 목록 조회"""
    import re
    from models import PostServiceEntry

    safe_limit = max(1, min(30, limit))
    rows = (
        db.query(PostServiceEntry)
        .filter(
            PostServiceEntry.host_type == "page",
            PostServiceEntry.service_id == "page_revision",
            PostServiceEntry.host_key.like(f"page_rev:{page_id}:%"),
        )
        .order_by(PostServiceEntry.created_at.desc(), PostServiceEntry.id.desc())
        .limit(safe_limit)
        .all()
    )
    result = []
    for r in rows:
        data = r.payload_json if isinstance(r.payload_json, dict) else {}
        plain = re.sub(r"<[^>]+>", " ", str(data.get("content") or "")).strip()
        plain = re.sub(r"\s+", " ", plain)
        result.append(
            {
                "id": r.id,
                "reason": r.value_str or "UPDATE",
                "title": data.get("title") or "",
                "status": data.get("status") or "PUBLISHED",
                "editor_name": data.get("editor_name") or "관리자",
                "content_length": r.value_num or len(str(data.get("content") or "")),
                "content_preview": plain[:140],
                "content": data.get("content") or "",
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
        )
    return result


def restore_page_revision(db: Session, db_page: Page, rev_id: int, actor=None) -> Page:
    """특정 리비전 스냅샷으로 페이지 1클릭 롤백 (현재 버전 자동 백업 후 복원)"""
    from models import PostServiceEntry

    rev = (
        db.query(PostServiceEntry)
        .filter(
            PostServiceEntry.id == rev_id,
            PostServiceEntry.host_type == "page",
            PostServiceEntry.service_id == "page_revision",
            PostServiceEntry.host_key.like(f"page_rev:{db_page.id}:%"),
        )
        .first()
    )
    if not rev:
        return None

    data = rev.payload_json if isinstance(rev.payload_json, dict) else {}
    # 롤백 자체도 되돌릴 수 있도록 현재 상태를 먼저 스냅샷
    save_page_revision(db, db_page, actor=actor, reason=f"BEFORE_ROLLBACK(#{rev_id})")

    db_page.title = data.get("title") or db_page.title
    db_page.content = data.get("content") or ""
    db_page.content_json = data.get("content_json")
    if data.get("status"):
        db_page.status = data["status"]
    db_page.updated_at = datetime.now()
    db.commit()
    db.refresh(db_page)
    return db_page


def duplicate_page(db: Session, db_page: Page) -> Page:
    """기존 페이지를 DRAFT 복사본으로 복제 (고유 슬러그 자동 생성)"""
    base_slug = f"{db_page.slug}-copy"
    candidate = base_slug
    idx = 2
    while get_page_by_slug(db, candidate) is not None:
        candidate = f"{base_slug}-{idx}"
        idx += 1

    copy_page = Page(
        slug=candidate,
        title=f"{db_page.title} (복사본)",
        content=db_page.content or "",
        content_json=db_page.content_json,
        status="DRAFT",
        is_active=True,
        min_rank=db_page.min_rank or 0,
        allow_groups=db_page.allow_groups,
        deny_groups=db_page.deny_groups,
        published_at=datetime.now(),
        expired_at=None,
        redirect_url=None,
        options=dict(db_page.options) if isinstance(db_page.options, dict) else {},
    )
    db.add(copy_page)
    db.commit()
    db.refresh(copy_page)
    return copy_page


def attach_footer_page(db: Session, db_page: Page) -> Page:
    """options.footer_slug가 지정된 경우 해당 페이지를 footer_page 속성으로 첨부 (순환 참조 방지)"""
    opts = db_page.options if isinstance(db_page.options, dict) else {}
    footer_slug = str(opts.get("footer_slug") or "").strip()
    footer_obj = None
    if footer_slug and footer_slug != db_page.slug:
        footer_obj = (
            db.query(Page)
            .filter(
                Page.slug == footer_slug,
                Page.is_deleted == False,
                Page.is_active == True,
            )
            .first()
        )
    setattr(db_page, "footer_page", footer_obj)
    return db_page
