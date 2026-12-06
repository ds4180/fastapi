"""
============================================================================
[현장 조사·설문 라우터 비즈니스/관제 서비스 (domain/v1/custom/survey/survey_admin_service.py)]
============================================================================
- survey_router.py 의 직접 DB 조회 및 비즈니스 오케스트레이션 로직을 전담합니다.
"""

from datetime import datetime
import re
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote

from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from core.audit import safe_log_audit
from models import SurveyCampaign, SurveyResponse, User

from . import survey_schema as schema
from . import survey_service as service


def notify_survey_targets(
    db: Session,
    *,
    campaign: SurveyCampaign,
    sender: User,
    target_user_ids: List[int],
    title: str,
    message: str,
    background_tasks: BackgroundTasks,
) -> None:
    if not target_user_ids:
        return
    from core.notify import safe_notify
    from domain.push.push_service import (
        is_push_domain_enabled,
        dispatch_push_async,
        send_push_to_users,
    )

    push_enabled = is_push_domain_enabled(db, "survey_request")
    target_url = f"/v1/custom/survey/{campaign.id}"
    plain_message = (
        re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", message or "")).strip()
        or "새로운 조사 양식이 배포되었습니다. 확인 후 작성해 주세요."
    )
    if len(plain_message) > 140:
        plain_message = plain_message[:137] + "..."

    safe_notify(
        db=db,
        category="NOTIFICATION",
        title=title,
        message=plain_message,
        sender=sender,
        target_user_ids=target_user_ids,
        level=2,
        link=target_url,
        background_tasks=background_tasks,
        extra_payload={"campaign_id": campaign.id, "send_web_push": False},
    )

    if push_enabled and campaign.options.get("push_on_open", True):
        dispatch_push_async(
            send_push_to_users,
            user_ids=target_user_ids,
            title=title,
            body=plain_message,
            url=target_url,
        )


def _get_active_campaign_or_404(
    db: Session,
    campaign_id: int,
    detail: str = "캠페인을 찾을 수 없습니다.",
) -> SurveyCampaign:
    campaign = (
        db.query(SurveyCampaign)
        .filter(SurveyCampaign.id == campaign_id, SurveyCampaign.is_deleted == False)
        .first()
    )
    if not campaign:
        raise HTTPException(status_code=404, detail=detail)
    return campaign


def _get_user_campaign_responses(
    db: Session,
    campaign_id: int,
    user_id: int,
) -> List[SurveyResponse]:
    return (
        db.query(SurveyResponse)
        .filter(
            SurveyResponse.campaign_id == campaign_id,
            SurveyResponse.user_id == user_id,
            SurveyResponse.is_deleted == False,
        )
        .order_by(SurveyResponse.submitted_at.desc())
        .all()
    )


# ============================================================================
# 1. 사용자 참여 & 서비스앱(SERVICE) 서비스 로직
# ============================================================================
def list_my_surveys(
    db: Session,
    current_user: User,
    *,
    include_closed: bool,
    is_admin: bool,
) -> Dict[str, Any]:
    allowed_statuses = ["OPEN", "CLOSED"] if include_closed else ["OPEN"]
    campaigns = (
        db.query(SurveyCampaign)
        .filter(
            SurveyCampaign.is_deleted == False,
            SurveyCampaign.status.in_(allowed_statuses),
        )
        .order_by(SurveyCampaign.status.desc(), SurveyCampaign.created_at.desc())
        .all()
    )

    my_rows = (
        db.query(SurveyResponse)
        .filter(
            SurveyResponse.user_id == current_user.id,
            SurveyResponse.is_deleted == False,
        )
        .order_by(SurveyResponse.submitted_at.desc())
        .all()
    )
    my_by_campaign: Dict[int, List[Dict[str, Any]]] = {}
    for r in my_rows:
        my_by_campaign.setdefault(r.campaign_id, []).append(service.serialize_response(r))

    result = []
    for c in campaigns:
        my_list = my_by_campaign.get(c.id, [])
        if not service.is_user_targeted(c, current_user) and not my_list and not is_admin:
            continue
        t_status = service.build_campaign_target_status(db, c)
        result.append(
            service.serialize_campaign(
                c,
                response_count=t_status["completed_count"],
                target_count=t_status["target_count"],
                my_response=my_list[0] if my_list else None,
                my_responses=my_list,
            )
        )

    return {
        "campaigns": result,
        "vehicle_context": service.get_vehicle_context(current_user),
    }


def _build_survey_detail_payload(
    db: Session,
    campaign: SurveyCampaign,
    current_user: User,
    ensure_readable_fn: Callable[[Session, SurveyCampaign, User, List[SurveyResponse]], None],
) -> Dict[str, Any]:
    my_rows = _get_user_campaign_responses(db, campaign.id, current_user.id)
    ensure_readable_fn(db, campaign, current_user, my_rows)
    serialized = [service.serialize_response(r) for r in my_rows]
    target_status = service.build_campaign_target_status(db, campaign)
    return {
        "campaign": service.serialize_campaign(
            campaign,
            response_count=target_status["completed_count"],
            target_count=target_status["target_count"],
            my_response=serialized[0] if serialized else None,
            my_responses=serialized,
            target_status=target_status,
        ),
        "vehicle_context": service.get_vehicle_context(current_user),
    }


def get_survey_by_code(
    db: Session,
    code: str,
    current_user: User,
    *,
    ensure_readable_fn: Callable[[Session, SurveyCampaign, User, List[SurveyResponse]], None],
) -> Dict[str, Any]:
    campaign = (
        db.query(SurveyCampaign)
        .filter(SurveyCampaign.code == code, SurveyCampaign.is_deleted == False)
        .first()
    )
    if not campaign:
        raise HTTPException(status_code=404, detail="해당 코드의 조사 양식을 찾을 수 없습니다.")
    return _build_survey_detail_payload(db, campaign, current_user, ensure_readable_fn)


def get_survey_detail(
    db: Session,
    campaign_id: int,
    current_user: User,
    *,
    ensure_readable_fn: Callable[[Session, SurveyCampaign, User, List[SurveyResponse]], None],
) -> Dict[str, Any]:
    campaign = _get_active_campaign_or_404(db, campaign_id, detail="조사 양식을 찾을 수 없습니다.")
    return _build_survey_detail_payload(db, campaign, current_user, ensure_readable_fn)


def submit_survey_response(
    db: Session,
    campaign_id: int,
    payload: schema.SurveySubmitPayload,
    current_user: User,
    *,
    is_admin_write: bool,
) -> Dict[str, Any]:
    campaign = _get_active_campaign_or_404(db, campaign_id, detail="조사 양식을 찾을 수 없습니다.")

    settings = service.get_survey_settings(db)
    is_admin_submit = is_admin_write and settings.get("allow_untargeted_admin_submit", True)
    if not service.is_user_targeted(campaign, current_user) and not is_admin_submit:
        raise HTTPException(status_code=403, detail="이 조사의 참여 대상이 아닙니다.")

    row = service.upsert_response(
        db,
        campaign,
        current_user,
        vehicle_no=payload.vehicle_no,
        answers=payload.answers,
        status_val=payload.status,
        source_app_id=payload.source_app_id,
        source_ref_id=payload.source_ref_id,
    )
    safe_log_audit(
        db=db,
        app_id="survey",
        log_type="CHANGE",
        action="SURVEY_SUBMIT",
        title=f"[조사제출] {campaign.title}",
        user=current_user,
        resource_type="survey_response",
        resource_id=str(row.id),
        message=f"'{current_user.real_name or current_user.username}'이(가) 조사 '{campaign.title}' 응답을 저장했습니다."
        + (f" (차량 {row.vehicle_no})" if row.vehicle_no else ""),
    )
    return {
        "message": "응답이 저장되었습니다.",
        "response": service.serialize_response(row),
    }


# ============================================================================
# 2. 관리자 관제·빌더·통계·과거이력 서비스 로직
# ============================================================================
def admin_list_campaigns(
    db: Session,
    *,
    status: Optional[str] = None,
    category: Optional[str] = None,
    year: Optional[int] = None,
    keyword: Optional[str] = None,
) -> Dict[str, Any]:
    q = db.query(SurveyCampaign).filter(SurveyCampaign.is_deleted == False)
    if status:
        q = q.filter(SurveyCampaign.status == status)
    if category:
        q = q.filter(SurveyCampaign.category == category)
    if year:
        q = q.filter(func.extract("year", SurveyCampaign.created_at) == year)
    if keyword and keyword.strip():
        kw = f"%{keyword.strip()}%"
        q = q.filter((SurveyCampaign.title.ilike(kw)) | (SurveyCampaign.code.ilike(kw)))

    campaigns = q.order_by(SurveyCampaign.created_at.desc(), SurveyCampaign.id.desc()).all()

    counts_rows = (
        db.query(
            SurveyResponse.campaign_id,
            func.count(SurveyResponse.id),
        )
        .filter(SurveyResponse.is_deleted == False, SurveyResponse.status == "SUBMITTED")
        .group_by(SurveyResponse.campaign_id)
        .all()
    )
    issue_rows = (
        db.query(
            SurveyResponse.campaign_id,
            func.count(SurveyResponse.id),
        )
        .filter(
            SurveyResponse.is_deleted == False,
            SurveyResponse.status == "SUBMITTED",
            SurveyResponse.has_issue == True,
        )
        .group_by(SurveyResponse.campaign_id)
        .all()
    )
    count_map = {cid: cnt for cid, cnt in counts_rows}
    issue_map = {cid: cnt for cid, cnt in issue_rows}

    result = []
    for c in campaigns:
        if c.submit_scope == "VEHICLE":
            t_status = service.build_campaign_target_status(db, c)
            t_count = t_status["target_count"]
            r_count = t_status["completed_count"]
        else:
            target_users = service.resolve_campaign_target_users(db, c)
            t_count = len(target_users)
            r_count = count_map.get(c.id, 0)
        result.append(
            service.serialize_campaign(
                c,
                response_count=r_count,
                target_count=t_count,
                issue_count=issue_map.get(c.id, 0),
            )
        )
    return {"campaigns": result}


def admin_create_campaign(
    db: Session,
    payload: schema.SurveyCampaignCreate,
    admin: User,
    background_tasks: BackgroundTasks,
) -> Dict[str, Any]:
    code = (payload.code or "").strip() or service.generate_campaign_code(payload.title)
    if db.query(SurveyCampaign).filter(SurveyCampaign.code == code).first():
        raise HTTPException(status_code=400, detail=f"이미 사용 중인 캠페인 코드입니다: {code}")

    c = SurveyCampaign(
        code=code,
        title=payload.title.strip(),
        category=payload.category,
        description=payload.description,
        submit_scope=payload.submit_scope,
        target_type=payload.target_type,
        target_groups=payload.target_groups,
        target_user_ids=payload.target_user_ids,
        form_schema=payload.form_schema,
        schema_version=1,
        options=payload.options or {"allow_edit": True, "push_on_open": True},
        status=payload.status,
        start_at=payload.start_at,
        due_at=payload.due_at,
        created_by=admin.id,
    )
    db.add(c)
    db.commit()
    db.refresh(c)

    safe_log_audit(
        db=db,
        app_id="survey",
        log_type="CHANGE",
        action="SURVEY_CREATE",
        title=f"조사 양식 생성: {c.title}",
        user=admin,
        resource_type="survey_campaign",
        resource_id=str(c.id),
        message=f"관리자 '{admin.username}'이(가) 조사 캠페인 '{c.title}'({c.code})를 생성했습니다.",
    )

    if c.status == "OPEN":
        target_ids = [u.id for u in service.resolve_campaign_target_users(db, c)]
        notify_survey_targets(
            db,
            campaign=c,
            sender=admin,
            target_user_ids=target_ids,
            title=f"[현장 조사 요청] {c.title}",
            message=c.description or "새로운 조사 양식이 배포되었습니다. 확인 후 작성해 주세요.",
            background_tasks=background_tasks,
        )

    return {"message": "생성되었습니다.", "campaign": service.serialize_campaign(c)}


def admin_update_campaign(
    db: Session,
    campaign_id: int,
    payload: schema.SurveyCampaignUpdate,
    admin: User,
) -> Dict[str, Any]:
    c = _get_active_campaign_or_404(db, campaign_id)

    if payload.code and payload.code.strip() != c.code:
        dup = db.query(SurveyCampaign).filter(SurveyCampaign.code == payload.code.strip()).first()
        if dup:
            raise HTTPException(status_code=400, detail="이미 사용 중인 캠페인 코드입니다.")
        c.code = payload.code.strip()

    schema_changed = payload.form_schema is not None and payload.form_schema != c.form_schema
    for attr in (
        "title",
        "category",
        "description",
        "submit_scope",
        "target_type",
        "target_groups",
        "target_user_ids",
        "form_schema",
        "options",
        "status",
        "start_at",
        "due_at",
    ):
        val = getattr(payload, attr)
        if val is not None:
            setattr(c, attr, val)

    if schema_changed:
        c.schema_version = (c.schema_version or 1) + 1
    c.updated_at = datetime.now()
    db.commit()
    db.refresh(c)

    safe_log_audit(
        db=db,
        app_id="survey",
        log_type="CHANGE",
        action="SURVEY_UPDATE",
        title=f"조사 양식 수정: {c.title}",
        user=admin,
        resource_type="survey_campaign",
        resource_id=str(c.id),
    )
    return {"message": "수정되었습니다.", "campaign": service.serialize_campaign(c)}


def admin_delete_campaign(
    db: Session,
    campaign_id: int,
    admin: User,
) -> Dict[str, Any]:
    c = _get_active_campaign_or_404(db, campaign_id)
    c.is_deleted = True
    c.updated_at = datetime.now()
    db.commit()
    safe_log_audit(
        db=db,
        app_id="survey",
        log_type="CHANGE",
        action="SURVEY_DELETE",
        title=f"조사 삭제(소프트): {c.title}",
        user=admin,
        resource_type="survey_campaign",
        resource_id=str(c.id),
    )
    return {"message": "삭제되었습니다."}


def admin_publish_campaign(
    db: Session,
    campaign_id: int,
    admin: User,
    background_tasks: BackgroundTasks,
) -> Dict[str, Any]:
    c = _get_active_campaign_or_404(db, campaign_id)
    c.status = "OPEN"
    if not c.start_at:
        c.start_at = datetime.now()
    c.updated_at = datetime.now()
    db.commit()

    target_ids = [u.id for u in service.resolve_campaign_target_users(db, c)]
    notify_survey_targets(
        db,
        campaign=c,
        sender=admin,
        target_user_ids=target_ids,
        title=f"[현장 조사 요청] {c.title}",
        message=c.description or "새로운 조사 양식이 배포되었습니다. 확인 후 작성해 주세요.",
        background_tasks=background_tasks,
    )
    safe_log_audit(
        db=db,
        app_id="survey",
        log_type="CHANGE",
        action="SURVEY_PUBLISH",
        title=f"조사 배포: {c.title} ({len(target_ids)}명)",
        user=admin,
        resource_type="survey_campaign",
        resource_id=str(c.id),
    )
    return {"message": f"조사가 배포되었습니다. (대상 {len(target_ids)}명)", "target_count": len(target_ids)}


def admin_close_campaign(
    db: Session,
    campaign_id: int,
    admin: User,
) -> Dict[str, Any]:
    c = _get_active_campaign_or_404(db, campaign_id)
    c.status = "CLOSED"
    c.updated_at = datetime.now()
    db.commit()
    safe_log_audit(
        db=db,
        app_id="survey",
        log_type="CHANGE",
        action="SURVEY_CLOSE",
        title=f"조사 마감: {c.title}",
        user=admin,
        resource_type="survey_campaign",
        resource_id=str(c.id),
    )
    return {"message": "조사가 마감되었습니다."}


def admin_remind_missing_users(
    db: Session,
    campaign_id: int,
    admin: User,
    background_tasks: BackgroundTasks,
) -> Dict[str, Any]:
    c = _get_active_campaign_or_404(db, campaign_id)

    stats = service.build_campaign_stats(db, c)
    if c.submit_scope == "VEHICLE":
        missing_cnt = stats["summary"]["missing_count"]
        if missing_cnt <= 0:
            return {"message": "모든 대상 차량의 조사가 완료되었습니다.", "sent_count": 0}
        target_ids = [u.id for u in service.resolve_campaign_target_users(db, c)]
        if not target_ids:
            return {"message": "알림을 받을 작성 가능 사원이 없습니다.", "sent_count": 0}
        remind_msg = f"미작성 대상 차량이 {missing_cnt}대 남아 있습니다. 확인 후 작성을 완료해 주세요."
        result_msg = f"작성 가능 사원 {len(target_ids)}명에게 독촉 알림을 발송했습니다."
    else:
        target_ids = [u["id"] for u in stats["summary"]["missing_users"]]
        if not target_ids:
            return {"message": "미제출자가 없습니다.", "sent_count": 0}
        remind_msg = "아직 제출하지 않은 조사 양식이 있습니다. 확인 후 작성을 완료해 주세요."
        result_msg = f"미제출자 {len(target_ids)}명에게 독촉 알림을 발송했습니다."

    notify_survey_targets(
        db,
        campaign=c,
        sender=admin,
        target_user_ids=target_ids,
        title=f"[미제출 독촉] {c.title}",
        message=remind_msg,
        background_tasks=background_tasks,
    )
    safe_log_audit(
        db=db,
        app_id="survey",
        log_type="CHANGE",
        action="SURVEY_REMIND",
        title=f"미제출 독촉 발송: {c.title} ({len(target_ids)}명)",
        user=admin,
        resource_type="survey_campaign",
        resource_id=str(c.id),
    )
    return {"message": result_msg, "sent_count": len(target_ids)}


def admin_list_responses(
    db: Session,
    campaign_id: int,
    *,
    only_issue: bool = False,
    vehicle_no: Optional[str] = None,
    keyword: Optional[str] = None,
) -> Dict[str, Any]:
    c = _get_active_campaign_or_404(db, campaign_id)

    q = (
        db.query(SurveyResponse)
        .options(joinedload(SurveyResponse.user))
        .filter(SurveyResponse.campaign_id == c.id, SurveyResponse.is_deleted == False)
    )
    if only_issue:
        q = q.filter(SurveyResponse.has_issue == True)
    if vehicle_no and vehicle_no.strip():
        q = q.filter(SurveyResponse.vehicle_no.ilike(f"%{vehicle_no.strip()}%"))

    rows = q.order_by(SurveyResponse.submitted_at.desc(), SurveyResponse.id.desc()).all()
    serialized = [service.serialize_response(r) for r in rows]

    if keyword and keyword.strip():
        kw = keyword.strip().lower()
        serialized = [
            item for item in serialized
            if kw in (item["submitter_name"] or "").lower()
            or kw in (item["vehicle_no"] or "").lower()
            or kw in str(item["answers"]).lower()
        ]

    return {
        "campaign": service.serialize_campaign(c),
        "responses": serialized,
    }


def admin_get_campaign_stats(db: Session, campaign_id: int) -> Dict[str, Any]:
    c = _get_active_campaign_or_404(db, campaign_id)
    return {
        "campaign": service.serialize_campaign(c),
        "stats": service.build_campaign_stats(db, c),
    }


def admin_export_campaign_csv(db: Session, campaign_id: int) -> Tuple[str, str]:
    c = _get_active_campaign_or_404(db, campaign_id)
    csv_text = service.build_campaign_csv(db, c)
    filename = quote(f"survey_{c.code}.csv")
    return csv_text, filename


def admin_save_template(
    db: Session,
    payload: schema.SurveyTemplateSave,
    admin: User,
) -> Dict[str, Any]:
    tpl = service.save_survey_template(db, payload.model_dump(), user=admin)
    safe_log_audit(
        db=db,
        app_id="survey",
        log_type="CHANGE",
        action="SURVEY_TEMPLATE_SAVE",
        title=f"조사 템플릿 저장: {tpl['name']}",
        user=admin,
        resource_type="system_config",
        resource_id=service.SURVEY_TEMPLATES_KEY,
    )
    return {"message": f"템플릿 '{tpl['name']}'이(가) 저장되었습니다.", "template": tpl}


def admin_delete_template(
    db: Session,
    template_id: str,
    admin: User,
) -> Dict[str, Any]:
    service.delete_survey_template(db, template_id)
    safe_log_audit(
        db=db,
        app_id="survey",
        log_type="CHANGE",
        action="SURVEY_TEMPLATE_DELETE",
        title=f"조사 템플릿 삭제: {template_id}",
        user=admin,
        resource_type="system_config",
        resource_id=service.SURVEY_TEMPLATES_KEY,
    )
    return {"message": "템플릿이 삭제되었습니다."}


def admin_update_survey_settings(
    db: Session,
    payload: Dict[str, Any],
    admin: User,
) -> Dict[str, Any]:
    saved = service.save_survey_settings(db, payload)
    safe_log_audit(
        db=db,
        app_id="survey",
        log_type="CHANGE",
        action="SURVEY_SETTINGS_UPDATE",
        title="조사·설문 전역 비즈니스 설정 변경",
        user=admin,
        resource_type="system_config",
        resource_id=service.SURVEY_SETTINGS_KEY,
    )
    return {"message": "설문 설정이 저장되었습니다.", "settings": saved}


def admin_resolve_vehicle_responses(
    db: Session,
    campaign_id: int,
    payload: Dict[str, Any],
    admin: User,
) -> Dict[str, Any]:
    c = _get_active_campaign_or_404(db, campaign_id)
    res = service.resolve_vehicle_responses(db, c, admin, payload)
    safe_log_audit(
        db=db,
        app_id="survey",
        log_type="CHANGE",
        action="SURVEY_VEHICLE_RESOLVE",
        title=f"차량별 응답 확정: {c.title} ({payload.get('vehicle_no')})",
        user=admin,
        resource_type="survey_campaign",
        resource_id=str(c.id),
    )
    return res
