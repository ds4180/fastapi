"""
============================================================================
[앱·게시판·페이지 4단계 권한 관제 서비스 (domain/system/auth_permission_admin_service.py)]
============================================================================
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

from fastapi import HTTPException, status
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from domain.system.group_policy_service import get_group_manage_settings
from domain.v1.admin.auth_group_schema import (
    AppPermissionItemRes,
    AppPermissionsUpdateReq,
    InstancePermissionItemRes,
    InstancePermissionUpdateReq,
)
from models import AppRegistry, BoardConfig, Page


def _apply_group_acl_fields(obj: Any, req: Any) -> None:
    if req.allow_groups is not None:
        obj.allow_groups = req.allow_groups
        flag_modified(obj, "allow_groups")
    if req.deny_groups is not None:
        obj.deny_groups = req.deny_groups
        flag_modified(obj, "deny_groups")


def list_app_permissions(db: Session) -> List[AppPermissionItemRes]:
    apps = db.query(AppRegistry).order_by(AppRegistry.app_id).all()
    return [
        AppPermissionItemRes(
            app_id=a.app_id,
            name=a.name,
            title=a.title,
            description=a.description,
            app_type=a.app_type,
            min_read_rank=a.min_read_rank,
            min_write_rank=a.min_write_rank,
            allow_groups=a.allow_groups or [],
            deny_groups=a.deny_groups or [],
        )
        for a in apps
    ]


def update_app_permission_item(
    db: Session,
    app_id: str,
    req: AppPermissionsUpdateReq,
) -> Tuple[AppRegistry, AppPermissionItemRes]:
    app = db.query(AppRegistry).filter(AppRegistry.app_id == app_id).first()
    if not app:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="앱을 찾을 수 없습니다.")

    if req.min_read_rank is not None:
        app.min_read_rank = req.min_read_rank
    if req.min_write_rank is not None:
        app.min_write_rank = req.min_write_rank
    _apply_group_acl_fields(app, req)

    db.commit()
    db.refresh(app)

    res = AppPermissionItemRes(
        app_id=app.app_id,
        name=app.name,
        title=app.title,
        description=app.description,
        app_type=app.app_type,
        min_read_rank=app.min_read_rank,
        min_write_rank=app.min_write_rank,
        allow_groups=app.allow_groups or [],
        deny_groups=app.deny_groups or [],
    )
    return app, res


def list_all_instance_permissions(db: Session) -> List[InstancePermissionItemRes]:
    settings = get_group_manage_settings(db)
    page_write_rank = int(settings.get("default_page_write_rank", 9))

    result: List[InstancePermissionItemRes] = []

    for b in db.query(BoardConfig).order_by(BoardConfig.id).all():
        result.append(
            InstancePermissionItemRes(
                target_id=str(b.id),
                instance_type="BOARD",
                app_type="INSTANCE",
                title=f"{b.name} 게시판",
                slug=b.slug,
                parent_engine="게시판 (board)",
                icon="mdi:clipboard-text-outline",
                min_read_rank=b.min_read_rank,
                min_write_rank=b.min_write_rank,
                allow_groups=b.allow_groups or [],
                deny_groups=b.deny_groups or [],
            )
        )

    for p in db.query(Page).filter(Page.is_deleted == False).order_by(Page.id).all():
        result.append(
            InstancePermissionItemRes(
                target_id=str(p.id),
                instance_type="PAGE",
                app_type="CUSTOM",
                title=f"{p.title} 페이지",
                slug=p.slug,
                parent_engine="페이지 (page)",
                icon="mdi:file-document-edit-outline",
                min_read_rank=p.min_rank if p.min_rank is not None else 0,
                min_write_rank=page_write_rank,
                allow_groups=p.allow_groups or [],
                deny_groups=p.deny_groups or [],
            )
        )

    for a in db.query(AppRegistry).filter(AppRegistry.app_type != "INSTANCE").order_by(AppRegistry.app_id).all():
        result.append(
            InstancePermissionItemRes(
                target_id=a.app_id,
                instance_type="APP",
                app_type=a.app_type or "SYSTEM",
                title=a.name,
                slug=a.app_id,
                frontend_route=a.frontend_route,
                parent_engine=f"단일 앱 ({a.app_type})",
                icon=a.icon_default or "mdi:apps",
                min_read_rank=a.min_read_rank,
                min_write_rank=a.min_write_rank,
                allow_groups=a.allow_groups or [],
                deny_groups=a.deny_groups or [],
            )
        )

    return result


def update_instance_permission_item(
    db: Session,
    instance_type: str,
    target_id: str,
    req: InstancePermissionUpdateReq,
) -> Tuple[InstancePermissionItemRes, Dict[str, Any]]:
    settings = get_group_manage_settings(db)
    page_write_rank = int(settings.get("default_page_write_rank", 9))
    type_upper = instance_type.upper()

    if type_upper == "BOARD":
        board = db.query(BoardConfig).filter(BoardConfig.id == int(target_id)).first()
        if not board:
            raise HTTPException(status_code=404, detail="게시판 인스턴스를 찾을 수 없습니다.")

        if req.min_read_rank is not None:
            board.min_read_rank = req.min_read_rank
        if req.min_write_rank is not None:
            board.min_write_rank = req.min_write_rank
        _apply_group_acl_fields(board, req)

        db.commit()
        db.refresh(board)
        res = InstancePermissionItemRes(
            target_id=str(board.id),
            instance_type="BOARD",
            app_type="INSTANCE",
            title=f"{board.name} 게시판",
            slug=board.slug,
            parent_engine="게시판 (board)",
            icon="mdi:clipboard-text-outline",
            min_read_rank=board.min_read_rank,
            min_write_rank=board.min_write_rank,
            allow_groups=board.allow_groups or [],
            deny_groups=board.deny_groups or [],
        )
        audit_meta = {
            "resource_type": "board_config",
            "resource_id": str(board.id),
            "title": f"게시판 권한 변경: [{board.name}] (R:{board.min_read_rank}/W:{board.min_write_rank})",
            "meta": {"board_id": board.id, "min_read_rank": board.min_read_rank, "min_write_rank": board.min_write_rank},
        }
        return res, audit_meta

    if type_upper == "PAGE":
        page_obj = db.query(Page).filter(Page.id == int(target_id)).first()
        if not page_obj:
            raise HTTPException(status_code=404, detail="페이지 인스턴스를 찾을 수 없습니다.")

        if req.min_read_rank is not None:
            page_obj.min_rank = req.min_read_rank
        _apply_group_acl_fields(page_obj, req)

        db.commit()
        db.refresh(page_obj)
        res = InstancePermissionItemRes(
            target_id=str(page_obj.id),
            instance_type="PAGE",
            app_type="CUSTOM",
            title=f"{page_obj.title} 페이지",
            slug=page_obj.slug,
            parent_engine="페이지 (page)",
            icon="mdi:file-document-edit-outline",
            min_read_rank=page_obj.min_rank if page_obj.min_rank is not None else 0,
            min_write_rank=page_write_rank,
            allow_groups=page_obj.allow_groups or [],
            deny_groups=page_obj.deny_groups or [],
        )
        audit_meta = {
            "resource_type": "page",
            "resource_id": str(page_obj.id),
            "title": f"페이지 권한 변경: [{page_obj.title}] (Rank:{page_obj.min_rank})",
            "meta": {"page_id": page_obj.id, "min_rank": page_obj.min_rank},
        }
        return res, audit_meta

    if type_upper == "APP":
        app = db.query(AppRegistry).filter(AppRegistry.app_id == target_id).first()
        if not app:
            raise HTTPException(status_code=404, detail="앱을 찾을 수 없습니다.")

        if req.min_read_rank is not None:
            app.min_read_rank = req.min_read_rank
        if req.min_write_rank is not None:
            app.min_write_rank = req.min_write_rank
        _apply_group_acl_fields(app, req)

        db.commit()
        db.refresh(app)
        res = InstancePermissionItemRes(
            target_id=app.app_id,
            instance_type="APP",
            app_type=app.app_type or "SYSTEM",
            title=app.name,
            slug=app.app_id,
            frontend_route=app.frontend_route,
            parent_engine=f"단일 앱 ({app.app_type})",
            icon=app.icon_default or "mdi:apps",
            min_read_rank=app.min_read_rank,
            min_write_rank=app.min_write_rank,
            allow_groups=app.allow_groups or [],
            deny_groups=app.deny_groups or [],
        )
        audit_meta = {
            "resource_type": "app_registry",
            "resource_id": str(app.app_id),
            "title": f"앱 권한 변경: [{app.name}] ({app.app_id}, R:{app.min_read_rank}/W:{app.min_write_rank})",
            "meta": {"app_id": app.app_id, "min_read_rank": app.min_read_rank, "min_write_rank": app.min_write_rank},
        }
        return res, audit_meta

    raise HTTPException(status_code=400, detail=f"지원하지 않는 인스턴스 유형입니다: {instance_type}")
