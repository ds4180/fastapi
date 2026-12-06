"""
============================================================================
[현장 조사·설문 라우터 (domain/v1/custom/survey/survey_router.py)]
============================================================================
- 사용자/서비스앱 라우터: /v1/survey
- 관리자 관제 라우터: /v1/admin/survey
"""

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from database import get_db
from core.deps import get_current_user, require_app_permission
from core.permission import can_access_app_by_id
from models import SurveyCampaign, SurveyResponse, User

from . import survey_admin_service as admin_service
from . import survey_schema as schema
from . import survey_service as service

router = APIRouter(prefix="/v1/survey", tags=["Custom Survey"])
admin_router = APIRouter(prefix="/v1/admin/survey", tags=["Admin Survey"])

check_survey_read = require_app_permission("survey", action="read")
check_survey_write = require_app_permission("survey", action="write")


def _is_survey_admin(user: User, db: Session, action: str = "read") -> bool:
    """AppRegistry('survey') 4단계 거버넌스 기반 설문 관리자 권한 판별 (Fail-Closed SSOT)"""
    return can_access_app_by_id(db, user, "survey", action=action)


def _ensure_survey_readable(
    db: Session,
    campaign: SurveyCampaign,
    current_user: User,
    my_rows: List[SurveyResponse],
) -> None:
    """미배포 초안(DRAFT) 및 비대상 사원의 설문 열람·현황 조회를 차단합니다."""
    is_admin = _is_survey_admin(current_user, db, action="read")
    if campaign.status == "DRAFT" and not is_admin:
        raise HTTPException(status_code=403, detail="아직 배포되지 않은 조사입니다.")
    if not is_admin and not my_rows and not service.is_user_targeted(campaign, current_user):
        raise HTTPException(status_code=403, detail="이 조사의 열람 권한이 없습니다.")


# ============================================================================
# 1. 사용자 참여 & 서비스앱(SERVICE) 엔드포인트 (/v1/survey)
# ============================================================================
@router.get("/vehicles")
def get_survey_vehicle_context(current_user: User = Depends(get_current_user)):
    """차량별 조사에 활용할 차량 풀과 사원의 기본 배정 차량을 반환합니다."""
    return service.get_vehicle_context(current_user)


@router.get("/my-list")
def list_my_surveys(
    include_closed: bool = Query(True),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """로그인 사원에게 열려있는 조사 및 과거 참여 조사 목록을 조회합니다."""
    return admin_service.list_my_surveys(
        db,
        current_user,
        include_closed=include_closed,
        is_admin=_is_survey_admin(current_user, db, action="read"),
    )


@router.get("/by-code/{code}")
def get_survey_by_code(
    code: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """서비스앱(SERVICE) 임베드 및 코드 기반 단축 조회 엔드포인트입니다."""
    return admin_service.get_survey_by_code(
        db,
        code,
        current_user,
        ensure_readable_fn=_ensure_survey_readable,
    )


@router.get("/{campaign_id}")
def get_survey_detail(
    campaign_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """특정 조사 양식 및 본인의 기존 응답 목록을 조회합니다."""
    return admin_service.get_survey_detail(
        db,
        campaign_id,
        current_user,
        ensure_readable_fn=_ensure_survey_readable,
    )


@router.post("/{campaign_id}/submit")
def submit_survey_response(
    campaign_id: int,
    payload: schema.SurveySubmitPayload,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """조사 양식 응답을 제출하거나 수정 저장합니다."""
    return admin_service.submit_survey_response(
        db,
        campaign_id,
        payload,
        current_user,
        is_admin_write=_is_survey_admin(current_user, db, action="write"),
    )


# ============================================================================
# 2. 관리자 관제·빌더·통계·과거이력 엔드포인트 (/v1/admin/survey)
# ============================================================================
@admin_router.get("/campaigns")
def admin_list_campaigns(
    status: Optional[str] = Query(None),
    category: Optional[str] = Query(None),
    year: Optional[int] = Query(None),
    keyword: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    admin: User = Depends(check_survey_read),
):
    """전체 조사 캠페인(진행 중 + 과거 이력)과 응답/이상 건수를 조회합니다."""
    return admin_service.admin_list_campaigns(
        db,
        status=status,
        category=category,
        year=year,
        keyword=keyword,
    )


@admin_router.post("/campaigns")
def admin_create_campaign(
    payload: schema.SurveyCampaignCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    admin: User = Depends(check_survey_write),
):
    return admin_service.admin_create_campaign(db, payload, admin, background_tasks)


@admin_router.put("/campaigns/{campaign_id}")
def admin_update_campaign(
    campaign_id: int,
    payload: schema.SurveyCampaignUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(check_survey_write),
):
    return admin_service.admin_update_campaign(db, campaign_id, payload, admin)


@admin_router.delete("/campaigns/{campaign_id}")
def admin_delete_campaign(
    campaign_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(check_survey_write),
):
    return admin_service.admin_delete_campaign(db, campaign_id, admin)


@admin_router.post("/campaigns/{campaign_id}/publish")
def admin_publish_campaign(
    campaign_id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    admin: User = Depends(check_survey_write),
):
    return admin_service.admin_publish_campaign(db, campaign_id, admin, background_tasks)


@admin_router.post("/campaigns/{campaign_id}/close")
def admin_close_campaign(
    campaign_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(check_survey_write),
):
    return admin_service.admin_close_campaign(db, campaign_id, admin)


@admin_router.post("/campaigns/{campaign_id}/remind")
def admin_remind_missing_users(
    campaign_id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    admin: User = Depends(check_survey_write),
):
    return admin_service.admin_remind_missing_users(db, campaign_id, admin, background_tasks)


@admin_router.get("/campaigns/{campaign_id}/responses")
def admin_list_responses(
    campaign_id: int,
    only_issue: bool = Query(False),
    vehicle_no: Optional[str] = Query(None),
    keyword: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    admin: User = Depends(check_survey_read),
):
    return admin_service.admin_list_responses(
        db,
        campaign_id,
        only_issue=only_issue,
        vehicle_no=vehicle_no,
        keyword=keyword,
    )


@admin_router.get("/campaigns/{campaign_id}/stats")
def admin_get_campaign_stats(
    campaign_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(check_survey_read),
):
    return admin_service.admin_get_campaign_stats(db, campaign_id)


@admin_router.get("/campaigns/{campaign_id}/export")
def admin_export_campaign_csv(
    campaign_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(check_survey_read),
):
    csv_text, filename = admin_service.admin_export_campaign_csv(db, campaign_id)
    return StreamingResponse(
        iter([csv_text.encode("utf-8")]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


@admin_router.get("/templates")
def admin_list_templates(
    db: Session = Depends(get_db),
    admin: User = Depends(check_survey_read),
):
    """저장된 사용자 정의 템플릿과 기본 내장 템플릿 목록을 조회합니다."""
    return {"templates": service.list_survey_templates(db)}


@admin_router.post("/templates")
def admin_save_template(
    payload: schema.SurveyTemplateSave,
    db: Session = Depends(get_db),
    admin: User = Depends(check_survey_write),
):
    """현재 조사 양식을 재사용 가능한 템플릿으로 저장합니다."""
    return admin_service.admin_save_template(db, payload, admin)


@admin_router.delete("/templates/{template_id}")
def admin_delete_template(
    template_id: str,
    db: Session = Depends(get_db),
    admin: User = Depends(check_survey_write),
):
    """저장된 사용자 정의 조사 템플릿을 삭제합니다."""
    return admin_service.admin_delete_template(db, template_id, admin)


@admin_router.get("/settings")
def admin_get_survey_settings(
    db: Session = Depends(get_db),
    admin: User = Depends(check_survey_read),
):
    """조사·설문 앱 전역 비즈니스 설정을 조회합니다."""
    return {"settings": service.get_survey_settings(db)}


@admin_router.put("/settings")
def admin_update_survey_settings(
    payload: Dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    admin: User = Depends(check_survey_write),
):
    """조사·설문 앱 전역 비즈니스 설정을 저장합니다."""
    return admin_service.admin_update_survey_settings(db, payload, admin)


@admin_router.post("/campaigns/{campaign_id}/resolve-vehicle")
def admin_resolve_vehicle_responses(
    campaign_id: int,
    payload: Dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    admin: User = Depends(check_survey_write),
):
    """차량별 복수 응답에 대해 1건 채택(PICK) 또는 이견 문항 선택(UNION)으로 최종 확정합니다."""
    return admin_service.admin_resolve_vehicle_responses(db, campaign_id, payload, admin)
