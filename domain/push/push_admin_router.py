"""
============================================================================
[푸시 알림 구독·큐 Thin 관리자 라우터 (domain/push/push_admin_router.py)]
============================================================================
- 비즈니스 로직 및 DB 처리는 `push_admin_service.py`에 전담 위임합니다.
"""

from typing import Optional

from fastapi import APIRouter, Body, Depends, Query
from sqlalchemy.orm import Session

from core.deps import require_app_permission
from database import get_db
from domain.push import push_admin_service
from models import User

router = APIRouter(tags=["Admin Push"])

check_push_admin = require_app_permission("pushs", action="read")
check_push_admin_write = require_app_permission("pushs", action="write")


@router.get("/push/subscriptions")
def list_push_subscriptions(
    db: Session = Depends(get_db),
    admin: User = Depends(check_push_admin),
):
    """모든 푸시 구독 목록 조회"""
    return push_admin_service.list_subscriptions_with_meta(db)


@router.post("/push/send")
def admin_send_push(
    payload: dict = Body(...),
    db: Session = Depends(get_db),
    admin: User = Depends(check_push_admin_write),
):
    """관리자 전체 푸시 WEB_PUSH 비동기 작업 큐 등록"""
    return push_admin_service.queue_broadcast_push(db, payload)


@router.delete("/push/subscriptions")
def delete_all_push_subscriptions(
    db: Session = Depends(get_db),
    admin: User = Depends(check_push_admin_write),
):
    """전체 푸시 구독 기기 목록 일괄 초기화"""
    return push_admin_service.delete_all_subscriptions(db)


@router.delete("/push/subscriptions/{sub_id}")
def delete_push_subscription(
    sub_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(check_push_admin_write),
):
    """무효한 푸시 구독 정보 강제 삭제"""
    return push_admin_service.delete_subscription(db, sub_id)


@router.post("/push/subscriptions/{sub_id}/test")
def test_push_subscription(
    sub_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(check_push_admin_write),
):
    """단일 구독 기기 테스트 푸시 WEB_PUSH 큐(P1) 등록"""
    return push_admin_service.queue_test_push(db, sub_id)


@router.get("/push/tasks")
def list_push_tasks(
    delivery_filter: Optional[str] = Query(default=None),
    limit: int = Query(default=40, ge=1, le=100),
    db: Session = Depends(get_db),
    admin: User = Depends(check_push_admin),
):
    """WEB_PUSH 작업 큐 목록, 실행 결과 및 24시간 요약 집계 조회"""
    return push_admin_service.list_web_push_tasks(db, delivery_filter=delivery_filter, limit=limit)


@router.post("/push/tasks/{task_id}/resend")
def resend_push_task(
    task_id: int,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    admin: User = Depends(check_push_admin_write),
):
    """기존 WEB_PUSH 작업 기반 실패 기기만/전체 재발송 큐 등록"""
    return push_admin_service.queue_resend_task(
        db,
        task_id=task_id,
        scope=str((body or {}).get("scope") or "failed_only"),
    )
