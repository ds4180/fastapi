"""
============================================================================
[관리자 웹 푸시 구독·큐·재발송 비즈니스 서비스 (domain/push/push_admin_service.py)]
============================================================================
- 구독 목록 조회/삭제/전체초기화/단건테스트, 전체 푸시 큐 등록,
  WEB_PUSH 큐 목록·실행결과·실패상세 조회 및 실패 기기 재발송을 전담합니다.
"""

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from sqlalchemy import desc
from sqlalchemy.orm import Session, joinedload

import models
from domain.push.push_service import _classify_delivery_status, enqueue_web_push
from models import SystemTask, User


def _compute_task_delivery_status(task: SystemTask) -> str:
    status = (task.status or "").upper()
    if status in ("PENDING", "RUNNING", "CANCELLED"):
        return status
    if status == "FAILED":
        return "ALL_FAILED"
    result = task.result if isinstance(task.result, dict) else {}
    if result.get("delivery_status"):
        return str(result["delivery_status"])
    sent = int(result.get("sent") or 0)
    failed = int(result.get("failed") or 0)
    total = int(result.get("total") or (sent + failed))
    return _classify_delivery_status(total, sent, failed)


def _format_iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() if dt else None


def list_subscriptions_with_meta(db: Session) -> List[Dict[str, Any]]:
    subs = (
        db.query(models.PushSubscription)
        .join(models.User, models.PushSubscription.user_id == models.User.id)
        .all()
    )
    user_ids = {s.user_id for s in subs if s.user_id is not None}
    users_by_id: Dict[int, User] = {}
    if user_ids:
        for u in (
            db.query(User)
            .options(joinedload(User.profile))
            .filter(User.id.in_(user_ids))
            .all()
        ):
            users_by_id[u.id] = u

    result = []
    for s in subs:
        user = users_by_id.get(s.user_id)
        profile = user.profile if user else None

        ep_lower = (s.endpoint or "").lower()
        if "fcm.googleapis.com" in ep_lower or "google" in ep_lower:
            browser_type, browser_icon, badge_color = (
                "Chrome / Android",
                "mdi:google-chrome",
                "bg-blue-50 text-blue-700 border-blue-200",
            )
        elif "mozilla" in ep_lower or "firefox" in ep_lower:
            browser_type, browser_icon, badge_color = (
                "Firefox",
                "mdi:firefox",
                "bg-amber-50 text-amber-700 border-amber-200",
            )
        elif "apple" in ep_lower or "safari" in ep_lower:
            browser_type, browser_icon, badge_color = (
                "Safari / iOS",
                "mdi:apple-safari",
                "bg-purple-50 text-purple-700 border-purple-200",
            )
        elif "microsoft" in ep_lower or "edge" in ep_lower:
            browser_type, browser_icon, badge_color = (
                "Microsoft Edge",
                "mdi:microsoft-edge",
                "bg-cyan-50 text-cyan-700 border-cyan-200",
            )
        else:
            browser_type, browser_icon, badge_color = (
                "Web Push Standard",
                "mdi:cellphone-wireless",
                "bg-slate-50 text-slate-700 border-slate-200",
            )

        result.append(
            {
                "id": s.id,
                "user_id": s.user_id,
                "username": user.username if user else "Unknown",
                "real_name": (user.real_name if user and user.real_name else "")
                or (user.username if user else ""),
                "primary_group": profile.primary_group if profile and profile.primary_group else "소속 미정",
                "rank_level": profile.rank_level if profile else 0,
                "endpoint": s.endpoint,
                "endpoint_preview": s.endpoint[:75] + "..." if len(s.endpoint) > 75 else s.endpoint,
                "browser_type": browser_type,
                "browser_icon": browser_icon,
                "badge_color": badge_color,
            }
        )
    return result


def queue_broadcast_push(db: Session, payload: dict) -> Dict[str, Any]:
    title = payload.get("title", "공지사항")
    body = payload.get("body", "")
    url = payload.get("url") or "/"
    if not body:
        raise HTTPException(status_code=400, detail="메시지 본문을 입력해주세요.")

    target_count = db.query(models.PushSubscription).count()
    task_id = enqueue_web_push(
        mode="all",
        payload={"title": title, "body": body, "url": url},
        db=db,
        priority=1,
    )
    return {
        "message": "queued",
        "queued": True,
        "task_id": task_id,
        "target_count": target_count,
        "sent_count": target_count,
    }


def delete_all_subscriptions(db: Session) -> Dict[str, Any]:
    deleted_count = db.query(models.PushSubscription).delete(synchronize_session=False)
    db.commit()
    return {"message": "success", "deleted_count": deleted_count}


def delete_subscription(db: Session, sub_id: int) -> Dict[str, str]:
    sub = db.query(models.PushSubscription).filter(models.PushSubscription.id == sub_id).first()
    if not sub:
        raise HTTPException(status_code=404, detail="구독 정보를 찾을 수 없습니다.")
    db.delete(sub)
    db.commit()
    return {"message": "success"}


def queue_test_push(db: Session, sub_id: int) -> Dict[str, Any]:
    sub = db.query(models.PushSubscription).filter(models.PushSubscription.id == sub_id).first()
    if not sub:
        raise HTTPException(status_code=404, detail="구독 정보를 찾을 수 없습니다.")

    task_id = enqueue_web_push(
        mode="subscriptions",
        payload={
            "subscription_ids": [sub.id],
            "title": "🔔 푸시 수신 테스트",
            "body": f"기기(#{sub.id})의 웹 푸시 수신 상태를 확인하는 테스트 알림입니다.",
            "url": "/",
            "is_test": True,
        },
        db=db,
        priority=1,
    )
    return {"message": "queued", "queued": True, "task_id": task_id, "target_count": 1}


def list_web_push_tasks(
    db: Session,
    delivery_filter: Optional[str] = None,
    limit: int = 40,
) -> Dict[str, Any]:
    recent_tasks = (
        db.query(SystemTask)
        .filter(SystemTask.task_type == "WEB_PUSH")
        .order_by(desc(SystemTask.id))
        .limit(200)
        .all()
    )

    since_24h = datetime.now() - timedelta(hours=24)
    summary = {
        "total": len(recent_tasks),
        "pending_count": 0,
        "running_count": 0,
        "all_sent_count": 0,
        "partial_failed_count": 0,
        "all_failed_count": 0,
        "sent_24h": 0,
        "failed_24h": 0,
        "cleaned_24h": 0,
    }

    detail_user_ids: set[int] = set()
    active_sub_ids = {row[0] for row in db.query(models.PushSubscription.id).all()}

    classified: list[tuple[SystemTask, str]] = []
    for t in recent_tasks:
        ds = _compute_task_delivery_status(t)
        classified.append((t, ds))

        if ds == "PENDING":
            summary["pending_count"] += 1
        elif ds == "RUNNING":
            summary["running_count"] += 1
        elif ds == "ALL_SENT":
            summary["all_sent_count"] += 1
        elif ds == "PARTIAL_FAILED":
            summary["partial_failed_count"] += 1
        elif ds == "ALL_FAILED":
            summary["all_failed_count"] += 1

        res = t.result if isinstance(t.result, dict) else {}
        if t.created_at and t.created_at >= since_24h:
            summary["sent_24h"] += int(res.get("sent") or 0)
            summary["failed_24h"] += int(res.get("failed") or 0)
            summary["cleaned_24h"] += int(res.get("cleaned") or 0)

        for fd in res.get("failed_details") or []:
            if isinstance(fd, dict) and fd.get("user_id") is not None:
                detail_user_ids.add(int(fd["user_id"]))

    user_map: Dict[int, str] = {}
    if detail_user_ids:
        for uid, real_name, username in (
            db.query(User.id, User.real_name, User.username)
            .filter(User.id.in_(detail_user_ids))
            .all()
        ):
            user_map[uid] = (real_name or "").strip() or username or f"User#{uid}"

    filter_key = (delivery_filter or "all").strip().lower()
    items = []
    for t, ds in classified:
        if filter_key == "active" and ds not in ("PENDING", "RUNNING"):
            continue
        elif filter_key == "all_sent" and ds != "ALL_SENT":
            continue
        elif filter_key == "partial_failed" and ds != "PARTIAL_FAILED":
            continue
        elif filter_key == "all_failed" and ds != "ALL_FAILED":
            continue

        payload = t.payload if isinstance(t.payload, dict) else {}
        res = t.result if isinstance(t.result, dict) else {}
        sent = int(res.get("sent") or 0)
        failed = int(res.get("failed") or 0)
        cleaned = int(res.get("cleaned") or 0)
        total = int(res.get("total") or (sent + failed))

        raw_failed_sub_ids = [int(sid) for sid in (res.get("failed_sub_ids") or []) if sid is not None]
        retryable_failed_sub_ids = [sid for sid in raw_failed_sub_ids if sid in active_sub_ids]

        enriched_details = []
        for fd in res.get("failed_details") or []:
            if not isinstance(fd, dict):
                continue
            uid = fd.get("user_id")
            sid = fd.get("sub_id")
            enriched_details.append(
                {
                    "sub_id": sid,
                    "user_id": uid,
                    "user_label": user_map.get(int(uid), f"User#{uid}") if uid is not None else "알 수 없음",
                    "status_code": fd.get("status_code"),
                    "cleaned": bool(fd.get("cleaned")),
                    "still_registered": (int(sid) in active_sub_ids) if sid is not None else False,
                    "error": fd.get("error") or "",
                }
            )

        items.append(
            {
                "id": t.id,
                "status": t.status,
                "delivery_status": ds,
                "priority": t.priority,
                "progress_pct": t.progress_pct,
                "retry_count": t.retry_count,
                "max_retries": t.max_retries,
                "worker_id": t.worker_id,
                "mode": payload.get("mode", "all"),
                "title": payload.get("title") or "알림",
                "body": payload.get("body") or "",
                "url": payload.get("url") or "/",
                "retry_of_task_id": payload.get("retry_of_task_id"),
                "retry_scope": payload.get("retry_scope"),
                "is_test": bool(payload.get("is_test")),
                "payload": payload,
                "result": {
                    "total": total,
                    "sent": sent,
                    "failed": failed,
                    "cleaned": cleaned,
                    "status_summary": res.get("status_summary") or {},
                    "failed_sub_ids": raw_failed_sub_ids,
                    "retryable_failed_count": len(retryable_failed_sub_ids),
                    "failed_details": enriched_details,
                },
                "error_message": t.error_log,
                "created_at": _format_iso(t.created_at),
                "started_at": _format_iso(t.started_at),
                "completed_at": _format_iso(t.completed_at),
            }
        )
        if len(items) >= limit:
            break

    return {"summary": summary, "items": items}


def queue_resend_task(db: Session, task_id: int, scope: str = "failed_only") -> Dict[str, Any]:
    task = (
        db.query(SystemTask)
        .filter(SystemTask.id == task_id, SystemTask.task_type == "WEB_PUSH")
        .first()
    )
    if not task:
        raise HTTPException(status_code=404, detail="해당 푸시 작업을 찾을 수 없습니다.")

    orig_payload = dict(task.payload) if isinstance(task.payload, dict) else {}
    orig_result = task.result if isinstance(task.result, dict) else {}
    norm_scope = (scope or "failed_only").strip().lower()

    if norm_scope not in ("failed_only", "all"):
        raise HTTPException(status_code=400, detail="scope는 'failed_only' 또는 'all'이어야 합니다.")

    if norm_scope == "failed_only":
        raw_failed_ids = [int(sid) for sid in (orig_result.get("failed_sub_ids") or []) if sid is not None]
        if not raw_failed_ids:
            raise HTTPException(
                status_code=400,
                detail="재발송할 실패 기기 목록이 없습니다. (이미 만료 정리되었거나 이전 버전 기록입니다.)",
            )
        valid_ids = [
            row[0]
            for row in db.query(models.PushSubscription.id)
            .filter(models.PushSubscription.id.in_(raw_failed_ids))
            .all()
        ]
        if not valid_ids:
            raise HTTPException(
                status_code=400,
                detail="실패했던 기기가 모두 구독 해제/정리되어 재발송 대상이 없습니다.",
            )
        new_task_id = enqueue_web_push(
            mode="subscriptions",
            payload={
                "subscription_ids": valid_ids,
                "title": orig_payload.get("title") or "알림",
                "body": orig_payload.get("body") or "",
                "url": orig_payload.get("url") or "/",
                "retry_of_task_id": task.id,
                "retry_scope": "failed_only",
            },
            db=db,
            priority=1,
        )
        return {
            "message": "queued",
            "queued": True,
            "task_id": new_task_id,
            "scope": "failed_only",
            "target_count": len(valid_ids),
        }

    orig_mode = str(orig_payload.pop("mode", "all"))
    orig_payload["retry_of_task_id"] = task.id
    orig_payload["retry_scope"] = "all"
    new_task_id = enqueue_web_push(
        mode=orig_mode,
        payload=orig_payload,
        db=db,
        priority=1,
    )
    return {
        "message": "queued",
        "queued": True,
        "task_id": new_task_id,
        "scope": "all",
        "target_count": None,
    }
