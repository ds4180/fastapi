"""
==============================================================================
[위젯 레지스트리 관리자 라우터 (domain/v1/admin/routers/widget_admin_router.py)]
==============================================================================
- /v1/admin/widgets (GET/POST/PUT/DELETE): 최고 관리자(Lv.9 ROOT) 전용 읽기·쓰기
- /v1/admin/widgets/runtime (GET): SafeHtml 런타임 하이드레이션용 경량 정책 조회 (비로그인/일반회원 포함)
"""

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from core.audit import safe_log_audit
from core.deps import get_current_user, get_current_user_optional
from database import get_db
from domain.system.widget_policy_service import (
    create_custom_widget,
    delete_custom_widget,
    get_runtime_widget_policies,
    get_widget_policies,
    reset_widget_policies,
    update_widget_policy,
)
from models import User

router = APIRouter()


def require_root_l9(current_user: User = Depends(get_current_user)) -> User:
    """Lv.9(ROOT) 전용 엄격 인가 가드 (읽기/쓰기 모두 L9만 허용)"""
    if current_user.rank() < 9:
        raise HTTPException(
            status_code=403,
            detail="위젯 레지스트리 관리는 최고 관리자(Lv.9)만 접근할 수 있습니다.",
        )
    return current_user


class WidgetCreatePayload(BaseModel):
    widget_id: str = Field(..., min_length=2, max_length=49)
    engine_id: str = Field(default="html-template")
    label: str = Field(..., min_length=1, max_length=80)
    category: Optional[str] = None
    icon: Optional[str] = None
    description: Optional[str] = ""
    is_active: bool = True
    min_read_rank: int = Field(default=0, ge=0, le=9)
    show_in_editor: bool = True
    default_props: Dict[str, Any] = Field(default_factory=dict)
    html_template: str = ""
    sample_html: str = ""


class WidgetPolicyUpdate(BaseModel):
    label: Optional[str] = None
    is_active: Optional[bool] = None
    min_read_rank: Optional[int] = Field(default=None, ge=0, le=9)
    show_in_editor: Optional[bool] = None
    default_props: Optional[Dict[str, Any]] = None
    html_template: Optional[str] = None
    sample_html: Optional[str] = None
    description: Optional[str] = None


@router.get("/widgets/runtime")
def get_widgets_runtime_api(
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional),
):
    """SafeHtml 런타임 하이드레이션용 위젯 활성/권한 정책 조회"""
    user_rank = current_user.rank() if current_user else 0
    return {
        "user_rank": user_rank,
        "policies": get_runtime_widget_policies(db, user_rank),
    }


@router.get("/widgets")
def list_widgets_admin_api(
    db: Session = Depends(get_db),
    admin: User = Depends(require_root_l9),
):
    """[Lv.9 전용] 전체 위젯 레지스트리 카탈로그 및 정책 조회"""
    widgets = get_widget_policies(db)
    return {
        "widgets": widgets,
        "summary": {
            "total": len(widgets),
            "active": sum(1 for w in widgets if w["is_active"]),
            "live": sum(1 for w in widgets if w["category"] == "live"),
            "in_editor": sum(1 for w in widgets if w["show_in_editor"]),
        },
    }


@router.post("/widgets")
def create_widget_admin_api(
    payload: WidgetCreatePayload,
    db: Session = Depends(get_db),
    admin: User = Depends(require_root_l9),
):
    """[Lv.9 전용] 커스텀 위젯(기존 엔진 프리셋 또는 HTML 템플릿) 신규 등록"""
    try:
        created = create_custom_widget(db, payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    safe_log_audit(
        db=db,
        app_id="widgets",
        log_type="SECURITY",
        action="WIDGET_CREATED",
        title=f"신규 커스텀 위젯 등록: {created['label']} ({created['widget_id']})",
        user=admin,
        resource_type="widget_registry",
        resource_id=created["widget_id"],
        message=f"엔진={created['engine_id']}, 최소열람=Lv.{created['min_read_rank']}",
        metadata=created,
    )
    return created


@router.put("/widgets/{widget_id}")
def update_widget_admin_api(
    widget_id: str,
    payload: WidgetPolicyUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_root_l9),
):
    """[Lv.9 전용] 개별 위젯 활성화·권한·기본옵션·HTML 템플릿 수정"""
    try:
        updated = update_widget_policy(db, widget_id, payload.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    safe_log_audit(
        db=db,
        app_id="widgets",
        log_type="SECURITY",
        action="WIDGET_POLICY_UPDATED",
        title=f"위젯 정책 변경: {updated['label']} ({widget_id})",
        user=admin,
        resource_type="widget_registry",
        resource_id=widget_id,
        message=f"활성={updated['is_active']}, 최소열람=Lv.{updated['min_read_rank']}, 에디터노출={updated['show_in_editor']}",
        metadata=updated,
    )
    return updated


@router.delete("/widgets/{widget_id}")
def delete_widget_admin_api(
    widget_id: str,
    db: Session = Depends(get_db),
    admin: User = Depends(require_root_l9),
):
    """[Lv.9 전용] 관리자 등록 커스텀 위젯 삭제"""
    try:
        delete_custom_widget(db, widget_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    safe_log_audit(
        db=db,
        app_id="widgets",
        log_type="SECURITY",
        action="WIDGET_DELETED",
        title=f"커스텀 위젯 삭제: {widget_id}",
        user=admin,
        resource_type="widget_registry",
        resource_id=widget_id,
        message=f"커스텀 위젯({widget_id})을 삭제했습니다.",
    )
    return {"ok": True, "widget_id": widget_id}


@router.post("/widgets/reset")
def reset_widgets_admin_api(
    db: Session = Depends(get_db),
    admin: User = Depends(require_root_l9),
):
    """[Lv.9 전용] 내장 위젯 정책 기본값 초기화 (커스텀 위젯은 유지)"""
    widgets = reset_widget_policies(db)
    safe_log_audit(
        db=db,
        app_id="widgets",
        log_type="SECURITY",
        action="WIDGET_POLICY_RESET",
        title="위젯 레지스트리 정책 기본값 초기화",
        user=admin,
        resource_type="widget_registry",
        resource_id="all",
        message="내장 위젯 정책을 기본값으로 초기화했습니다.",
    )
    return {"widgets": widgets}
