"""
============================================================================
[통합 서비스 앱 원장 비즈니스 레이어 (domain/v1/service_entry/service_entry_service.py)]
============================================================================
- 단일 `post_service_entry` 테이블 위에서 10종의 게시판 연동 서비스 앱을 통합 처리합니다:
  signature, attendance, vote, approval, rating, checklist, bookmark, subscribe, share, report
- 모든 요청은 `enforce_post_service_permission`으로 게시판 바인딩 권한을 검증합니다.
"""

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from core.audit import safe_log_audit
from domain.v1.admin.service_service import enforce_post_service_permission
from models import BiometricAuthLog, Post, PostServiceEntry, User

SUPPORTED_SERVICE_IDS = {
    "signature",
    "attendance",
    "vote",
    "approval",
    "rating",
    "checklist",
    "bookmark",
    "subscribe",
    "share",
    "report",
}


def _validate_service_id(service_id: str) -> str:
    sid = (service_id or "").strip().lower()
    if sid not in SUPPORTED_SERVICE_IDS:
        raise HTTPException(status_code=400, detail=f"지원하지 않는 서비스 유형입니다: {sid}")
    return sid


def _get_active_post_or_404(db: Session, post_id: int) -> Post:
    post = db.query(Post).filter(Post.id == post_id, Post.is_deleted == False).first()
    if not post:
        raise HTTPException(status_code=404, detail="게시물을 찾을 수 없습니다.")
    return post


def _serialize_entry(entry: PostServiceEntry, user: Optional[User]) -> Dict[str, Any]:
    payload = entry.payload_json if isinstance(entry.payload_json, dict) else {}
    return {
        "id": entry.id,
        "user_id": entry.user_id,
        "username": user.username if user else "",
        "real_name": user.real_name if user else "",
        "display_name": (user.real_name or user.username) if user else f"User #{entry.user_id}",
        "value_str": entry.value_str,
        "value_num": entry.value_num,
        "payload": payload,
        "created_at": entry.created_at.isoformat() if entry.created_at else None,
        "updated_at": entry.updated_at.isoformat() if entry.updated_at else None,
    }


def _build_summary(db: Session, service_id: str, post_id: int, current_user: Optional[User]) -> Dict[str, Any]:
    rows = (
        db.query(PostServiceEntry, User)
        .join(User, PostServiceEntry.user_id == User.id)
        .filter(
            PostServiceEntry.post_id == post_id,
            PostServiceEntry.service_id == service_id,
        )
        .order_by(PostServiceEntry.updated_at.desc())
        .all()
    )

    uid = current_user.id if current_user else None
    entries = [_serialize_entry(e, u) for e, u in rows]
    my_entry = next((x for x in entries if x["user_id"] == uid), None) if uid is not None else None

    base: Dict[str, Any] = {
        "service_id": service_id,
        "post_id": post_id,
        "total_count": len(entries),
        "my_entry": my_entry,
    }

    if service_id == "signature":
        signed_user_ids = {e.user_id for e, _ in rows}
        unsigned_q = db.query(User)
        if signed_user_ids:
            unsigned_q = unsigned_q.filter(~User.id.in_(signed_user_ids))
        unsigned_users = [
            {
                "user_id": u.id,
                "username": u.username,
                "real_name": u.real_name,
                "display_name": u.real_name or u.username,
            }
            for u in unsigned_q.order_by(User.id.asc()).all()
        ]
        total_users = len(entries) + len(unsigned_users)
        base.update(
            {
                "signed_count": len(entries),
                "unsigned_count": len(unsigned_users),
                "sign_rate": round((len(entries) / total_users) * 100, 1) if total_users > 0 else 0.0,
                "signers": entries,
                "unsigned_users": unsigned_users,
            }
        )
        return base

    if service_id == "attendance":
        counts = {"ATTEND": 0, "ABSENT": 0, "MAYBE": 0}
        for e in entries:
            st = (e.get("value_str") or "ATTEND").upper()
            if st in counts:
                counts[st] += 1
        base.update({"counts": counts, "entries": entries})
        return base

    if service_id == "vote":
        counts: Dict[str, int] = {}
        for e in entries:
            payload = e.get("payload") or {}
            choices = payload.get("choices")
            if isinstance(choices, list) and choices:
                for ch in choices:
                    key = str(ch)
                    counts[key] = counts.get(key, 0) + 1
            elif e.get("value_str"):
                key = str(e["value_str"])
                counts[key] = counts.get(key, 0) + 1
        base.update({"counts": counts, "entries": entries})
        return base

    if service_id == "approval":
        counts = {"APPROVED": 0, "REJECTED": 0, "PENDING": 0}
        for e in entries:
            st = (e.get("value_str") or "PENDING").upper()
            if st in counts:
                counts[st] += 1
        latest_status = entries[0]["value_str"] if entries else "PENDING"
        base.update({"latest_status": latest_status, "counts": counts, "entries": entries})
        return base

    if service_id == "rating":
        dist = {str(i): 0 for i in range(1, 6)}
        scores: List[int] = []
        for e in entries:
            n = e.get("value_num")
            if isinstance(n, int) and 1 <= n <= 5:
                dist[str(n)] += 1
                scores.append(n)
        avg = round(sum(scores) / len(scores), 2) if scores else 0.0
        base.update({"average": avg, "distribution": dist, "entries": entries})
        return base

    if service_id == "checklist":
        progresses = [int(e["value_num"]) for e in entries if isinstance(e.get("value_num"), int)]
        avg_progress = round(sum(progresses) / len(progresses)) if progresses else 0
        base.update({"avg_progress": avg_progress, "entries": entries})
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
        # 일반 사용자에게는 본인 신고 여부만 노출, 관리자(Lv.4+)에게는 전체 신고 목록 노출
        is_admin = bool(current_user and current_user.rank() >= 4)
        base.update(
            {
                "reported": my_entry is not None,
                "entries": entries if is_admin else [],
            }
        )
        return base

    return base


def get_service_entry_summary(
    db: Session,
    service_id: str,
    post_id: int,
    current_user: Optional[User],
) -> Dict[str, Any]:
    sid = _validate_service_id(service_id)
    post = _get_active_post_or_404(db, post_id)
    enforce_post_service_permission(db, post, current_user, sid, action="read")
    return _build_summary(db, sid, post_id, current_user)


def upsert_service_entry(
    db: Session,
    service_id: str,
    post_id: int,
    current_user: User,
    value_str: Optional[str] = None,
    value_num: Optional[int] = None,
    payload: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    sid = _validate_service_id(service_id)
    post = _get_active_post_or_404(db, post_id)
    enforce_post_service_permission(db, post, current_user, sid, action="write")

    now = datetime.now()
    clean_payload: Dict[str, Any] = dict(payload) if isinstance(payload, dict) else {}

    existing = (
        db.query(PostServiceEntry)
        .filter(
            PostServiceEntry.post_id == post_id,
            PostServiceEntry.service_id == sid,
            PostServiceEntry.user_id == current_user.id,
        )
        .first()
    )

    # --- 서비스별 비즈니스 검증 및 정규화 ---
    if sid == "signature":
        method = "biometric" if (clean_payload.get("method") == "biometric" or value_str == "BIOMETRIC") else "button"
        device_name = str(clean_payload.get("device_name") or "").strip() or None
        if method == "biometric":
            cutoff = now - timedelta(seconds=120)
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
            if not device_name and recent_bio.device_name:
                device_name = recent_bio.device_name
        value_str = "BIOMETRIC" if method == "biometric" else "SIGNED"
        clean_payload["method"] = method
        if device_name:
            clean_payload["device_name"] = device_name
        clean_payload["signed_at"] = now.isoformat(timespec="seconds")

    elif sid == "attendance":
        st = (value_str or "ATTEND").strip().upper()
        if st not in {"ATTEND", "ABSENT", "MAYBE"}:
            raise HTTPException(status_code=400, detail="유효하지 않은 참석 상태입니다.")
        max_cap = clean_payload.get("max_capacity")
        if st == "ATTEND" and isinstance(max_cap, int) and max_cap > 0:
            current_attends = (
                db.query(PostServiceEntry)
                .filter(
                    PostServiceEntry.post_id == post_id,
                    PostServiceEntry.service_id == sid,
                    PostServiceEntry.value_str == "ATTEND",
                    PostServiceEntry.user_id != current_user.id,
                )
                .count()
            )
            if current_attends >= max_cap:
                raise HTTPException(status_code=409, detail=f"참석 정원({max_cap}명)이 마감되었습니다.")
        value_str = st

    elif sid == "vote":
        choices = clean_payload.get("choices")
        if isinstance(choices, list) and choices:
            cleaned_choices = [str(c).strip() for c in choices if str(c).strip()]
            if not cleaned_choices:
                raise HTTPException(status_code=400, detail="투표 항목을 선택해 주세요.")
            clean_payload["choices"] = cleaned_choices
            value_str = cleaned_choices[0][:120]
        elif value_str and value_str.strip():
            value_str = value_str.strip()[:120]
            clean_payload["choices"] = [value_str]
        else:
            raise HTTPException(status_code=400, detail="투표 항목을 선택해 주세요.")

    elif sid == "approval":
        st = (value_str or "APPROVED").strip().upper()
        if st not in {"APPROVED", "REJECTED", "PENDING"}:
            raise HTTPException(status_code=400, detail="유효하지 않은 결재 상태입니다.")
        value_str = st
        clean_payload["decided_at"] = now.isoformat(timespec="seconds")

    elif sid == "rating":
        score = int(value_num or 0)
        if score < 1 or score > 5:
            raise HTTPException(status_code=400, detail="별점은 1~5 사이의 정수여야 합니다.")
        value_num = score
        value_str = str(score)

    elif sid == "checklist":
        checked = clean_payload.get("checked")
        if not isinstance(checked, list):
            checked = []
        total_items = max(len(checked), int(clean_payload.get("total_items") or len(checked) or 1))
        done_items = sum(1 for x in checked if bool(x))
        value_num = int(round((done_items / total_items) * 100)) if total_items > 0 else 0
        value_str = f"{done_items}/{total_items}"

    elif sid in {"bookmark", "subscribe"}:
        # 토글 동작: 이미 있으면 삭제 후 반환
        if existing:
            db.delete(existing)
            db.commit()
            return _build_summary(db, sid, post_id, current_user)
        value_str = "BOOKMARKED" if sid == "bookmark" else "SUBSCRIBED"

    elif sid == "share":
        if existing:
            existing.value_num = int(existing.value_num or 1) + 1
            existing.value_str = (value_str or "LINK").strip().upper()[:40]
            existing.updated_at = now
            db.commit()
            return _build_summary(db, sid, post_id, current_user)
        value_num = 1
        value_str = (value_str or "LINK").strip().upper()[:40]

    elif sid == "report":
        reason = (value_str or "부적절한 게시물").strip()[:120]
        value_str = reason

    # --- 업서트 저장 ---
    if existing:
        existing.value_str = value_str
        existing.value_num = value_num
        existing.payload_json = clean_payload
        existing.updated_at = now
    else:
        db.add(
            PostServiceEntry(
                post_id=post_id,
                service_id=sid,
                user_id=current_user.id,
                value_str=value_str,
                value_num=value_num,
                payload_json=clean_payload,
                created_at=now,
                updated_at=now,
            )
        )
    db.commit()

    # 중요 업무·보안 이벤트는 감사로그 연동
    post_title = getattr(post, "title", None) or f"게시글 #{post_id}"
    if sid == "signature":
        safe_log_audit(
            db=db,
            app_id="board",
            log_type="CHANGE",
            action="POST_SIGNATURE",
            title=f"게시글 전자서명 ({clean_payload.get('method', 'button')}): {post_title}",
            user=current_user,
            resource_type="post",
            resource_id=str(post_id),
            metadata=clean_payload,
        )
    elif sid == "approval":
        safe_log_audit(
            db=db,
            app_id="board",
            log_type="CHANGE",
            action="POST_APPROVAL",
            title=f"게시글 결재 ({value_str}): {post_title}",
            user=current_user,
            resource_type="post",
            resource_id=str(post_id),
            metadata={"status": value_str, "comment": clean_payload.get("comment", "")},
        )
    elif sid == "report":
        safe_log_audit(
            db=db,
            app_id="board",
            log_type="SECURITY",
            severity="WARN",
            action="POST_REPORT",
            title=f"게시글 신고 접수: {post_title}",
            user=current_user,
            resource_type="post",
            resource_id=str(post_id),
            message=f"사유: {value_str} / 상세: {clean_payload.get('detail', '')}",
            metadata={"reason": value_str, "detail": clean_payload.get("detail", "")},
        )

    return _build_summary(db, sid, post_id, current_user)


def delete_service_entry(
    db: Session,
    service_id: str,
    post_id: int,
    current_user: User,
) -> Dict[str, Any]:
    sid = _validate_service_id(service_id)
    post = _get_active_post_or_404(db, post_id)
    enforce_post_service_permission(db, post, current_user, sid, action="write")

    existing = (
        db.query(PostServiceEntry)
        .filter(
            PostServiceEntry.post_id == post_id,
            PostServiceEntry.service_id == sid,
            PostServiceEntry.user_id == current_user.id,
        )
        .first()
    )
    if existing:
        db.delete(existing)
        db.commit()
    return _build_summary(db, sid, post_id, current_user)
