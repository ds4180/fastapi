"""
============================================================================
[시스템 앱 레지스트리 및 자율 부트스트랩 서비스 (system/app_service.py)]
============================================================================

💡 이 파일의 역할:
- 시스템 관리자 앱(Admin Apps, `admin_*`) 17종의 메타데이터 및 초기 권한 정의
- 서버 기동 시 `app_registry` 테이블에 시스템 앱들을 멱등(Idempotent)하게 자동 등록
- 관리자가 `group-manage`에서 수정한 커스텀 권한(allow/deny_groups, min_rank)을 100% 보존
"""

import logging
from sqlalchemy.orm import Session
from models.system import AppRegistry

logger = logging.getLogger("app_service")

from domain.system.app_catalog_defaults import DEFAULT_SYSTEM_APPS  # noqa: F401


def migrate_boards_to_board(db: Session) -> bool:
    """
    [FK 무결성 안전 이관: app_id 'boards' -> 'board' 및 경로 단수 통일]
    Menu.app_id -> app_registry.app_id 외래키(menu_app_id_fkey) 제약 조건을 위반하지 않도록:
    1) 신규 'board' AppRegistry INSERT + flush
    2) Menu.app_id == 'boards' 및 구형 external_url(/v1/admin/boards, /v1/app/boards) UPDATE + flush
    3) 구 'boards' AppRegistry DELETE + commit
    순서로 멱등하게 이관합니다.
    """
    from models.system import Menu

    try:
        legacy = db.query(AppRegistry).filter(AppRegistry.app_id == "boards").first()
        canonical = db.query(AppRegistry).filter(AppRegistry.app_id == "board").first()
        changed = False

        if legacy:
            if not canonical:
                allow_val = legacy.allow_groups
                deny_val = legacy.deny_groups
                canonical = AppRegistry(
                    app_id="board",
                    name=legacy.name,
                    title=legacy.title,
                    description=legacy.description,
                    app_type=legacy.app_type or "INSTANCE",
                    frontend_route="/v1/admin/board",
                    main_component=legacy.main_component or "BoardEngine",
                    icon_default=legacy.icon_default or "mdi:clipboard-text-outline",
                    min_read_rank=legacy.min_read_rank,
                    min_write_rank=legacy.min_write_rank,
                    allow_groups=dict(allow_val) if isinstance(allow_val, dict) else list(allow_val or []),
                    deny_groups=dict(deny_val) if isinstance(deny_val, dict) else list(deny_val or []),
                    admin_ids=list(legacy.admin_ids or []),
                    config_schema=dict(legacy.config_schema or {}),
                    is_active=legacy.is_active if legacy.is_active is not None else True,
                )
                db.add(canonical)
                db.flush()
            elif canonical.frontend_route == "/v1/admin/boards":
                canonical.frontend_route = "/v1/admin/board"
                db.flush()

            for m in db.query(Menu).filter(Menu.app_id == "boards").all():
                m.app_id = "board"
                if m.external_url == "/v1/admin/boards":
                    m.external_url = "/v1/admin/board"
                elif m.external_url == "/v1/app/boards":
                    m.external_url = "/v1/app/board"
            db.flush()

            db.delete(legacy)
            changed = True
        elif canonical and canonical.frontend_route == "/v1/admin/boards":
            canonical.frontend_route = "/v1/admin/board"
            changed = True

        url_map = {
            "/v1/admin/boards": "/v1/admin/board",
            "/v1/app/boards": "/v1/app/board",
        }
        for sm in db.query(Menu).filter(Menu.external_url.in_(list(url_map.keys()))).all():
            sm.external_url = url_map[sm.external_url]
            changed = True

        if changed:
            db.commit()
            logger.info("✨ [AppService] 'boards' -> 'board' 식별자 및 메뉴 URL 안전 이관 완료")
        return changed
    except Exception as e:
        db.rollback()
        logger.warning(f"⚠️ [AppService] 'boards' -> 'board' 이관 중 오류 (롤백됨): {e}")
        return False


def bootstrap_system_apps(db: Session) -> dict:
    """
    [시스템 앱 자율 부트스트랩 엔진]
    - DB에 없는 18종 시스템 앱을 멱등(Idempotent)하게 자동 등록합니다.
    - 구버전 'boards' 식별자는 외래키 무결성을 보장하며 'board'로 안전 이관합니다.
    """
    migrate_boards_to_board(db)

    created_count = 0
    updated_count = 0
    skipped_count = 0

    for app_meta in DEFAULT_SYSTEM_APPS:
        existing = db.query(AppRegistry).filter(AppRegistry.app_id == app_meta["app_id"]).first()
        if existing:
            updated = False
            # 관리자가 admin/apps에서 수정한 명칭·설명·아이콘은 보존하고, 비어 있는 필수 메타 필드만 보충합니다.
            for field in ("icon_default", "title", "name", "description", "frontend_route", "app_type", "main_component"):
                default_val = app_meta.get(field)
                current_val = getattr(existing, field, None)
                if default_val and not current_val:
                    setattr(existing, field, default_val)
                    updated = True
            if existing.app_id == "board" and existing.frontend_route == "/v1/admin/boards":
                existing.frontend_route = "/v1/admin/board"
                updated = True

            if updated:
                updated_count += 1
            else:
                skipped_count += 1
            continue

        new_app = AppRegistry(
            app_id=app_meta["app_id"],
            name=app_meta["name"],
            title=app_meta["title"],
            description=app_meta["description"],
            app_type=app_meta.get("app_type", "SYSTEM"),
            frontend_route=app_meta["frontend_route"],
            main_component=app_meta.get("main_component"),
            icon_default=app_meta["icon_default"],
            min_read_rank=app_meta["min_read_rank"],
            min_write_rank=app_meta["min_write_rank"],
            allow_groups=app_meta["allow_groups"],
            deny_groups=app_meta["deny_groups"],
            is_active=True,
        )
        db.add(new_app)
        created_count += 1

    if created_count > 0 or updated_count > 0:
        db.commit()
        logger.info(f"✨ [AppService] 시스템 앱 {created_count}개 생성, {updated_count}개 타이틀 동기화 완료 (기존 {skipped_count}개 유지)")
    else:
        logger.info(f"🛡️ [AppService] 시스템 앱 {len(DEFAULT_SYSTEM_APPS)}개 모두 최신 상태 유지 (변경 없음)")

    bootstrap_survey_service(db)

    return {
        "created": created_count,
        "updated": updated_count,
        "skipped": skipped_count,
        "total": len(DEFAULT_SYSTEM_APPS)
    }


def bootstrap_survey_service(db: Session) -> None:
    """
    [조사·설문 서비스 앱 레고 블록 자동 등록]
    - ServiceRegistry('survey') -> ServiceEngine('basic_survey_v1') -> ServiceApp -> ServiceInstance
      4단계를 멱등(Idempotent)하게 보장합니다.
    """
    from models import ServiceRegistry, ServiceEngine, ServiceApp, ServiceInstance

    changed = False
    reg = db.query(ServiceRegistry).filter(ServiceRegistry.id == "survey").first()
    if not reg:
        reg = ServiceRegistry(
            id="survey",
            name="설문조사",
            description="JSONB 동적 양식 기반 현장 조사·설문 수집 모듈",
        )
        db.add(reg)
        db.flush()
        changed = True

    eng = db.query(ServiceEngine).filter(ServiceEngine.id == "basic_survey_v1").first()
    if not eng:
        eng = ServiceEngine(
            id="basic_survey_v1",
            registry_id="survey",
            version="1.0.0",
            frontend_plugin="SurveyServiceEngine",
            config_schema={"campaign_code": "", "campaign_id": None, "compact": True},
            is_active=True,
        )
        db.add(eng)
        db.flush()
        changed = True

    svc_app = db.query(ServiceApp).filter(ServiceApp.engine_id == "basic_survey_v1").first()
    if not svc_app:
        svc_app = ServiceApp(
            name="기본 설문조사 서비스",
            engine_id="basic_survey_v1",
            config={"campaign_code": "", "compact": True},
            is_active=True,
        )
        db.add(svc_app)
        db.flush()
        changed = True

    inst = db.query(ServiceInstance).filter(ServiceInstance.name == "기본 설문조사").first()
    if not inst:
        inst = ServiceInstance(
            name="기본 설문조사",
            service_app_ids=[svc_app.id],
            is_active=True,
        )
        db.add(inst)
        changed = True

    if changed:
        db.commit()
        logger.info("🧩 [AppService] 'survey' 서비스 엔진·앱·인스턴스 기본 등록 완료")
