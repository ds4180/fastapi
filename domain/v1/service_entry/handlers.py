"""
============================================================================
[통합 서비스 원장 Strategy 핸들러 레지스트리 (domain/v1/service_entry/handlers.py)]
============================================================================
- 게시판(post) 서비스앱과 CMS 페이지(page) 위젯이 공유하는 서비스별 검증·정규화·집계·감사로그 규칙을
  단일 핸들러 인터페이스(ServiceHandler)로 캡슐화합니다.
- 중요 보안·업무 이벤트(signature, confirm, approval, report)만 AuditLog에 기록하여
  일상 UI 인터랙션(좋아요/북마크/공유 등)으로 인한 관제 로그 오염을 원천 차단합니다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy.orm import Session

from domain.v1.service_entry.service_entry_config import (
    DEFAULT_APPROVE_MIN_RANK,
    REPORT_ADMIN_MIN_RANK,
    get_eligible_target_users,
    verify_recent_biometric_auth,
)
from models import PostServiceEntry, User


@dataclass
class MutationResult:
    action: str = "upsert"  # "upsert" | "delete" | "noop"
    value_str: Optional[str] = None
    value_num: Optional[int] = None
    payload: Dict[str, Any] = field(default_factory=dict)
    audit_event: Optional[Dict[str, Any]] = None


class BaseServiceHandler:
    service_id: str = ""

    def normalize_and_validate(
        self,
        db: Session,
        host_type: str,
        host_key: str,
        current_user: User,
        existing: Optional[PostServiceEntry],
        value_str: Optional[str],
        value_num: Optional[int],
        payload: Dict[str, Any],
        server_config: Dict[str, Any],
        label_title: str,
        now: datetime,
    ) -> MutationResult:
        return MutationResult(value_str=value_str, value_num=value_num, payload=payload)

    def build_summary(
        self,
        db: Session,
        host_type: str,
        host_key: str,
        entries: List[Dict[str, Any]],
        my_entry: Optional[Dict[str, Any]],
        current_user: Optional[User],
        host_obj: Any = None,
    ) -> Dict[str, Any]:
        return {}


class SignatureHandler(BaseServiceHandler):
    service_id = "signature"

    def normalize_and_validate(
        self, db, host_type, host_key, current_user, existing,
        value_str, value_num, payload, server_config, label_title, now
    ) -> MutationResult:
        require_bio = bool(server_config.get("require_biometric"))
        method = (
            "biometric"
            if (require_bio or payload.get("method") == "biometric" or value_str == "BIOMETRIC")
            else "button"
        )
        device_name = str(payload.get("device_name") or "").strip() or None
        if method == "biometric":
            device_name = verify_recent_biometric_auth(db, current_user.id, device_name)

        clean = dict(payload)
        clean["method"] = method
        if device_name:
            clean["device_name"] = device_name
        clean["signed_at"] = now.isoformat(timespec="seconds")

        val_str = "BIOMETRIC" if method == "biometric" else "SIGNED"
        return MutationResult(
            action="upsert",
            value_str=val_str,
            value_num=None,
            payload=clean,
            audit_event={
                "app_id": "board" if host_type == "post" else "page",
                "log_type": "CHANGE",
                "action": "POST_SIGNATURE" if host_type == "post" else "PAGE_SIGNATURE",
                "title": f"전자서명 ({method}): {label_title}",
                "resource_type": "post" if host_type == "post" else "page_widget",
                "resource_id": host_key,
                "metadata": clean,
            },
        )

    def build_summary(self, db, host_type, host_key, entries, my_entry, current_user, host_obj=None) -> Dict[str, Any]:
        signed_user_ids = {int(e["user_id"]) for e in entries if e.get("user_id") is not None}
        unsigned_users = get_eligible_target_users(db, signed_user_ids, host_obj=host_obj, host_type=host_type)
        total_users = len(entries) + len(unsigned_users)
        return {
            "signed_count": len(entries),
            "unsigned_count": len(unsigned_users),
            "sign_rate": round((len(entries) / total_users) * 100, 1) if total_users > 0 else 0.0,
            "signers": entries,
            "unsigned_users": unsigned_users,
        }


class ConfirmHandler(BaseServiceHandler):
    """페이지 필독 확인 / 지문인식 필독 서명 핸들러 (host_type='page')"""
    service_id = "confirm"

    def normalize_and_validate(
        self, db, host_type, host_key, current_user, existing,
        value_str, value_num, payload, server_config, label_title, now
    ) -> MutationResult:
        method = "biometric" if (payload.get("method") == "biometric" or value_str == "BIOMETRIC") else "button"
        device_name = str(payload.get("device_name") or "").strip() or None
        if method == "biometric":
            device_name = verify_recent_biometric_auth(db, current_user.id, device_name)

        # 이미 동일 수준 이상으로 확인된 경우 중복 기록 방지 (일반 확인 -> 지문 서명 업그레이드만 허용)
        if existing is not None:
            existing_payload = existing.payload_json if isinstance(existing.payload_json, dict) else {}
            existing_method = existing_payload.get("method") or ("biometric" if existing.value_str == "BIOMETRIC" else "button")
            if existing_method == "biometric" or method == "button":
                return MutationResult(action="noop")

        clean = dict(payload)
        clean["method"] = method
        clean["device_name"] = device_name
        clean["title"] = label_title
        clean["username"] = getattr(current_user, "username", None)
        clean["real_name"] = getattr(current_user, "real_name", None)
        clean["confirmed_at"] = now.isoformat(timespec="seconds")

        method_label = "지문인식 서명" if method == "biometric" else "필독 확인"
        return MutationResult(
            action="upsert",
            value_str="BIOMETRIC" if method == "biometric" else "CONFIRMED",
            value_num=None,
            payload=clean,
            audit_event={
                "app_id": "page",
                "log_type": "CHANGE",
                "action": "PAGE_READ_CONFIRM",
                "title": f"{method_label}: {label_title} ({host_key})",
                "resource_type": "page_confirm",
                "resource_id": host_key,
                "metadata": clean,
            },
        )

    def build_summary(self, db, host_type, host_key, entries, my_entry, current_user, host_obj=None) -> Dict[str, Any]:
        my_payload = (my_entry.get("payload") or {}) if my_entry else {}
        return {
            "confirm_key": host_key,
            "confirmed": my_entry is not None,
            "method": my_payload.get("method", "button") if my_entry else None,
            "device_name": my_payload.get("device_name") if my_entry else None,
            "confirmed_at": my_entry.get("updated_at") if my_entry else None,
            "total_count": len(entries),
        }


class AttendanceHandler(BaseServiceHandler):
    service_id = "attendance"

    def normalize_and_validate(
        self, db, host_type, host_key, current_user, existing,
        value_str, value_num, payload, server_config, label_title, now
    ) -> MutationResult:
        st = (value_str or "ATTEND").strip().upper()
        if st not in {"ATTEND", "ABSENT", "MAYBE"}:
            raise HTTPException(status_code=400, detail="유효하지 않은 참석 상태입니다.")

        # 서버측 설정(ServiceApp.config 또는 위젯 정책)의 정원 제한을 우선 적용
        raw_cap = server_config.get("max_capacity")
        if raw_cap is None:
            raw_cap = server_config.get("maxCapacity")
        try:
            max_cap = int(raw_cap or 0)
        except (TypeError, ValueError):
            max_cap = 0

        if st == "ATTEND" and max_cap > 0:
            current_attends = (
                db.query(PostServiceEntry)
                .filter(
                    PostServiceEntry.host_type == host_type,
                    PostServiceEntry.host_key == host_key,
                    PostServiceEntry.service_id == self.service_id,
                    PostServiceEntry.value_str == "ATTEND",
                    PostServiceEntry.user_id != current_user.id,
                )
                .count()
            )
            if current_attends >= max_cap:
                raise HTTPException(status_code=409, detail=f"참석 정원({max_cap}명)이 마감되었습니다.")

        clean = {k: v for k, v in payload.items() if k != "max_capacity"}
        return MutationResult(action="upsert", value_str=st, value_num=None, payload=clean)

    def build_summary(self, db, host_type, host_key, entries, my_entry, current_user, host_obj=None) -> Dict[str, Any]:
        counts = {"ATTEND": 0, "ABSENT": 0, "MAYBE": 0}
        for e in entries:
            st = (e.get("value_str") or "ATTEND").upper()
            if st in counts:
                counts[st] += 1
        return {"counts": counts, "entries": entries}


class VoteHandler(BaseServiceHandler):
    service_id = "vote"

    def normalize_and_validate(
        self, db, host_type, host_key, current_user, existing,
        value_str, value_num, payload, server_config, label_title, now
    ) -> MutationResult:
        clean = dict(payload)
        choices = clean.get("choices")
        if isinstance(choices, list) and choices:
            cleaned_choices = [str(c).strip() for c in choices if str(c).strip()]
            if not cleaned_choices:
                raise HTTPException(status_code=400, detail="투표 항목을 선택해 주세요.")
            # 서버 설정이 단일 선택(multiple=False)이면 첫 항목만 허용
            if server_config.get("multiple") is False and len(cleaned_choices) > 1:
                cleaned_choices = [cleaned_choices[0]]
            clean["choices"] = cleaned_choices
            val_str = cleaned_choices[0][:120]
        elif value_str and value_str.strip():
            val_str = value_str.strip()[:120]
            clean["choices"] = [val_str]
        else:
            raise HTTPException(status_code=400, detail="투표 항목을 선택해 주세요.")
        return MutationResult(action="upsert", value_str=val_str, value_num=None, payload=clean)

    def build_summary(self, db, host_type, host_key, entries, my_entry, current_user, host_obj=None) -> Dict[str, Any]:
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
        return {"counts": counts, "entries": entries}


class ApprovalHandler(BaseServiceHandler):
    service_id = "approval"

    def normalize_and_validate(
        self, db, host_type, host_key, current_user, existing,
        value_str, value_num, payload, server_config, label_title, now
    ) -> MutationResult:
        # 서버측 설정 기반 최소 결재 등급 강제 (클라이언트 전송값 신뢰 금지)
        if host_type == "page":
            raw_rank = server_config.get("approveRank", server_config.get("min_approve_rank", DEFAULT_APPROVE_MIN_RANK))
            try:
                req_rank = max(1, min(9, int(raw_rank)))
            except (TypeError, ValueError):
                req_rank = DEFAULT_APPROVE_MIN_RANK
            if current_user.rank() < req_rank:
                raise HTTPException(
                    status_code=403,
                    detail=f"결재 권한이 없습니다. (최소 Lv.{req_rank} 이상 필요)",
                )

        st = (value_str or "APPROVED").strip().upper()
        if st not in {"APPROVED", "REJECTED", "PENDING"}:
            raise HTTPException(status_code=400, detail="유효하지 않은 결재 상태입니다.")

        comment_text = str(payload.get("comment") or "").strip()[:300]
        clean = {
            "status": st,
            "comment": comment_text,
            "title": label_title,
            "decided_at": now.isoformat(timespec="seconds"),
        }
        status_kr = "승인" if st == "APPROVED" else "반려" if st == "REJECTED" else "보류"
        return MutationResult(
            action="upsert",
            value_str=st,
            value_num=None,
            payload=clean,
            audit_event={
                "app_id": "board" if host_type == "post" else "page",
                "log_type": "CHANGE",
                "action": "POST_APPROVAL" if host_type == "post" else "PAGE_APPROVAL",
                "title": f"{'게시글' if host_type == 'post' else '페이지'} 결재 ({status_kr}): {label_title}",
                "resource_type": "post" if host_type == "post" else "page_approval",
                "resource_id": host_key,
                "message": comment_text or None,
                "metadata": {"status": st, "comment": comment_text},
            },
        )

    def build_summary(self, db, host_type, host_key, entries, my_entry, current_user, host_obj=None) -> Dict[str, Any]:
        counts = {"APPROVED": 0, "REJECTED": 0, "PENDING": 0}
        normalized_entries = []
        for e in entries:
            st = (e.get("value_str") or "PENDING").upper()
            if st in counts:
                counts[st] += 1
            p = e.get("payload") or {}
            normalized_entries.append(
                {
                    **e,
                    "status": st,
                    "comment": p.get("comment") or "",
                    "decided_at": e.get("updated_at"),
                }
            )
        latest_status = normalized_entries[0]["status"] if normalized_entries else "PENDING"
        my_norm = next((x for x in normalized_entries if my_entry and x["user_id"] == my_entry["user_id"]), None)
        return {
            "approval_key": host_key,
            "latest_status": latest_status,
            "counts": counts,
            "entries": normalized_entries,
            "my_entry": my_norm,
        }


class RatingHandler(BaseServiceHandler):
    service_id = "rating"

    def normalize_and_validate(
        self, db, host_type, host_key, current_user, existing,
        value_str, value_num, payload, server_config, label_title, now
    ) -> MutationResult:
        try:
            score = int(value_num or 0)
        except (TypeError, ValueError):
            score = 0
        if score < 1 or score > 5:
            raise HTTPException(status_code=400, detail="별점은 1~5 사이의 정수여야 합니다.")
        return MutationResult(action="upsert", value_str=str(score), value_num=score, payload=dict(payload))

    def build_summary(self, db, host_type, host_key, entries, my_entry, current_user, host_obj=None) -> Dict[str, Any]:
        dist = {str(i): 0 for i in range(1, 6)}
        scores: List[int] = []
        for e in entries:
            n = e.get("value_num")
            if isinstance(n, int) and 1 <= n <= 5:
                dist[str(n)] += 1
                scores.append(n)
        avg = round(sum(scores) / len(scores), 2) if scores else 0.0
        return {"average": avg, "distribution": dist, "entries": entries}


class ChecklistHandler(BaseServiceHandler):
    service_id = "checklist"

    def normalize_and_validate(
        self, db, host_type, host_key, current_user, existing,
        value_str, value_num, payload, server_config, label_title, now
    ) -> MutationResult:
        clean = dict(payload)
        checked = clean.get("checked")
        if not isinstance(checked, list):
            checked = []
        total_items = max(len(checked), int(clean.get("total_items") or len(checked) or 1))
        done_items = sum(1 for x in checked if bool(x))
        pct = int(round((done_items / total_items) * 100)) if total_items > 0 else 0
        return MutationResult(action="upsert", value_str=f"{done_items}/{total_items}", value_num=pct, payload=clean)

    def build_summary(self, db, host_type, host_key, entries, my_entry, current_user, host_obj=None) -> Dict[str, Any]:
        progresses = [int(e["value_num"]) for e in entries if isinstance(e.get("value_num"), int)]
        avg_progress = round(sum(progresses) / len(progresses)) if progresses else 0
        return {"avg_progress": avg_progress, "entries": entries}


class ToggleFlagHandler(BaseServiceHandler):
    def __init__(self, service_id: str, flag_name: str, active_value: str):
        self.service_id = service_id
        self.flag_name = flag_name
        self.active_value = active_value

    def normalize_and_validate(
        self, db, host_type, host_key, current_user, existing,
        value_str, value_num, payload, server_config, label_title, now
    ) -> MutationResult:
        if existing is not None:
            return MutationResult(action="delete")
        return MutationResult(action="upsert", value_str=self.active_value, value_num=None, payload=dict(payload))

    def build_summary(self, db, host_type, host_key, entries, my_entry, current_user, host_obj=None) -> Dict[str, Any]:
        return {self.flag_name: my_entry is not None}


class ReactionHandler(BaseServiceHandler):
    service_id = "reaction"

    def normalize_and_validate(
        self, db, host_type, host_key, current_user, existing,
        value_str, value_num, payload, server_config, label_title, now
    ) -> MutationResult:
        rtype = (value_str or "like").strip().lower()[:40]
        if existing is not None and (existing.value_str or "").lower() == rtype:
            return MutationResult(action="delete")
        return MutationResult(action="upsert", value_str=rtype, value_num=None, payload=dict(payload))

    def build_summary(self, db, host_type, host_key, entries, my_entry, current_user, host_obj=None) -> Dict[str, Any]:
        counts: Dict[str, int] = {}
        reactors = []
        for e in entries:
            v = str(e.get("value_str") or "").strip().lower()
            if v:
                counts[v] = counts.get(v, 0) + 1
                reactors.append(
                    {
                        "user_id": e.get("user_id"),
                        "display_name": e.get("display_name") or "회원",
                        "reaction_type": v,
                    }
                )
        return {
            "counts": counts,
            "my_reaction": my_entry["value_str"] if my_entry else None,
            "total": sum(counts.values()),
            "reactors": reactors,
        }


class ShareHandler(BaseServiceHandler):
    service_id = "share"

    def normalize_and_validate(
        self, db, host_type, host_key, current_user, existing,
        value_str, value_num, payload, server_config, label_title, now
    ) -> MutationResult:
        prev_cnt = int(existing.value_num or 0) if existing else 0
        channel = (value_str or "LINK").strip().upper()[:40]
        return MutationResult(action="upsert", value_str=channel, value_num=prev_cnt + 1, payload=dict(payload))

    def build_summary(self, db, host_type, host_key, entries, my_entry, current_user, host_obj=None) -> Dict[str, Any]:
        total_shares = sum(int(e.get("value_num") or 1) for e in entries)
        return {"total_shares": total_shares}


class ReportHandler(BaseServiceHandler):
    service_id = "report"

    def normalize_and_validate(
        self, db, host_type, host_key, current_user, existing,
        value_str, value_num, payload, server_config, label_title, now
    ) -> MutationResult:
        default_reason = "부적절한 게시물" if host_type == "post" else "부적절한 페이지"
        reason = (value_str or default_reason).strip()[:120]
        detail = str(payload.get("detail") or "").strip()[:500]
        clean = {"detail": detail}
        return MutationResult(
            action="upsert",
            value_str=reason,
            value_num=None,
            payload=clean,
            audit_event={
                "app_id": "board" if host_type == "post" else "page",
                "log_type": "SECURITY",
                "severity": "WARN",
                "action": "POST_REPORT" if host_type == "post" else "PAGE_REPORT",
                "title": f"{'게시글' if host_type == 'post' else '페이지'} 신고 접수: {label_title}",
                "resource_type": "post" if host_type == "post" else "page_widget",
                "resource_id": host_key,
                "message": f"사유: {reason} / 상세: {detail}",
                "metadata": {"reason": reason, "detail": detail},
            },
        )

    def build_summary(self, db, host_type, host_key, entries, my_entry, current_user, host_obj=None) -> Dict[str, Any]:
        is_admin = bool(current_user and current_user.rank() >= REPORT_ADMIN_MIN_RANK)
        return {
            "reported": my_entry is not None,
            "entries": entries if is_admin else [],
        }


SERVICE_HANDLERS: Dict[str, BaseServiceHandler] = {
    "signature": SignatureHandler(),
    "confirm": ConfirmHandler(),
    "attendance": AttendanceHandler(),
    "vote": VoteHandler(),
    "approval": ApprovalHandler(),
    "rating": RatingHandler(),
    "checklist": ChecklistHandler(),
    "bookmark": ToggleFlagHandler("bookmark", "bookmarked", "BOOKMARKED"),
    "subscribe": ToggleFlagHandler("subscribe", "subscribed", "SUBSCRIBED"),
    "reaction": ReactionHandler(),
    "share": ShareHandler(),
    "report": ReportHandler(),
}


def get_service_handler(service_id: str) -> BaseServiceHandler:
    handler = SERVICE_HANDLERS.get(service_id)
    if not handler:
        raise HTTPException(status_code=400, detail=f"지원하지 않는 서비스 유형입니다: {service_id}")
    return handler
