"""
============================================================================
[경량 UI·신고 서비스 핸들러 (domain/v1/service_entry/simple_handlers.py)]
============================================================================
"""

from __future__ import annotations

from typing import Dict, List

from fastapi import HTTPException

from domain.v1.service_entry.handlers import BaseServiceHandler, MutationResult
from domain.v1.service_entry.service_entry_config import REPORT_ADMIN_MIN_RANK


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

    def build_summary(self, db, host_type, host_key, entries, my_entry, current_user, host_obj=None) -> Dict:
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

    def build_summary(self, db, host_type, host_key, entries, my_entry, current_user, host_obj=None) -> Dict:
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

    def build_summary(self, db, host_type, host_key, entries, my_entry, current_user, host_obj=None) -> Dict:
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

    def build_summary(self, db, host_type, host_key, entries, my_entry, current_user, host_obj=None) -> Dict:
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

    def build_summary(self, db, host_type, host_key, entries, my_entry, current_user, host_obj=None) -> Dict:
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

    def build_summary(self, db, host_type, host_key, entries, my_entry, current_user, host_obj=None) -> Dict:
        is_admin = bool(current_user and current_user.rank() >= REPORT_ADMIN_MIN_RANK)
        return {
            "reported": my_entry is not None,
            "entries": entries if is_admin else [],
        }
