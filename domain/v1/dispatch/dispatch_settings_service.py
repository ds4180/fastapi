"""
============================================================================
[차량 배차 전역 설정·예고 공개 정책 서비스 (domain/v1/dispatch/dispatch_settings_service.py)]
============================================================================
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy.orm import Session

from models import SystemConfig

KST = ZoneInfo("Asia/Seoul")

DISPATCH_SETTINGS_KEY = "dispatch_settings"

DEFAULT_ROUTE_FLEET_RULES: List[Dict[str, Any]] = [
    {"keywords": ["121", "122"], "fleet_key": "121/122"},
    {"keywords": ["291", "292", "293"], "fleet_key": "291/292/293"},
]

DEFAULT_DRIVER_ASSIGN_COLORS: Dict[str, Dict[str, Any]] = {
    "reserve": {"enabled": True, "bg_color": "#dbeafe", "text_color": "#1e40af"},
    "cross": {"enabled": True, "bg_color": "#fde68a", "text_color": "#78350f"},
}

DEFAULT_DISPATCH_SETTINGS: Dict[str, Any] = {
    # 1. 배차 예고(사전 공개) 설정
    "preview_enabled": True,
    "preview_force_open": False,
    "preview_start_offset": 3,
    "preview_days": 5,
    "preview_open_time": "17:00",
    "preview_pause_message": "배차 조정 중으로 예고 열람이 일시 중지되었습니다.",
    # 2. 명일 배차 자동 고지 & 푸시 알림 설정
    "auto_announce_enabled": False,
    "auto_announce_time": "17:00",
    "auto_announce_push": True,
    "auto_announce_skip_if_confirmed": True,
    "auto_announce_title_template": "[명일 배차 고지] {target_date}",
    "auto_announce_body_template": "{target_date} 배차가 확정 고지되었습니다. 배차표에서 차량과 로번을 확인해 주세요.",
    "reannounce_title_template": "[명일 배차 변경 재공지] {target_date}",
    "reannounce_body_template": "{target_date} 배차가 수정되어 재배포되었습니다. 변경된 차량과 로번을 반드시 다시 확인해 주세요.",
    "announce_sender_min_rank": 4,
    # 2-1. 배차 확인(D-day/D-1) 및 예고(D+2+) 공개 정책 설정
    "confirm_d_day_always_open": True,
    "confirm_d1_require_announced": True,
    "preview_allow_draft": True,
    # 3. 노선-차량 매핑 & 표시·색상 설정
    "route_fleet_rules": DEFAULT_ROUTE_FLEET_RULES,
    "show_substitute_columns": True,
    "driver_assign_colors": DEFAULT_DRIVER_ASSIGN_COLORS,
    # 4. 투입 기사 공정배분 & 정합성 검증 설정
    "max_weekly_work_days": 4,
    "weekly_basis": "calendar_week",
    "min_rest_hours": 8,
    "night_metric_mode": "turn_count",
    "night_route_turn_rules": [],
    "night_morning_end": "06:00",
    "night_evening_start": "21:00",
    "stats_include_draft": True,
    "enable_validation_blink": True,
    "warn_prev_day_work": True,
}


def _now_kst() -> datetime:
    """한국 표준시(Asia/Seoul) 기준 현재 시각을 반환합니다."""
    try:
        return datetime.now(KST)
    except Exception:
        return datetime.now(timezone(timedelta(hours=9)))


def _normalize_hhmm(val: Any, fallback: str = "17:00") -> str:
    s = str(val or "").strip()
    if re.match(r"^([01]\d|2[0-3]):[0-5]\d$", s):
        return s
    return fallback


def _clamp_int(val: Any, min_val: int, max_val: int, fallback: int) -> int:
    try:
        return max(min_val, min(max_val, int(val)))
    except (TypeError, ValueError):
        return fallback


def _normalize_hex_color(val: Any, fallback: str) -> str:
    s = str(val or "").strip()
    if re.match(r"^#[0-9a-fA-F]{6}$", s):
        return s.lower()
    return fallback


def _normalize_assign_colors(raw: Any) -> Dict[str, Dict[str, Any]]:
    src = raw if isinstance(raw, dict) else {}
    result: Dict[str, Dict[str, Any]] = {}
    for key, defaults in DEFAULT_DRIVER_ASSIGN_COLORS.items():
        item = src.get(key) if isinstance(src.get(key), dict) else {}
        result[key] = {
            "enabled": bool(item.get("enabled", defaults["enabled"])),
            "bg_color": _normalize_hex_color(item.get("bg_color"), defaults["bg_color"]),
            "text_color": _normalize_hex_color(item.get("text_color"), defaults["text_color"]),
        }
    return result


def _normalize_night_route_rules(raw: Any) -> List[Dict[str, Any]]:
    clean: List[Dict[str, Any]] = []
    if not isinstance(raw, list):
        return clean
    for item in raw:
        if not isinstance(item, dict):
            continue
        kw = str(item.get("route_keyword") or "").strip()
        seqs = sorted(
            {int(x) for x in (item.get("turn_seqs") or []) if str(x).strip().isdigit() and int(x) > 0}
        )
        if kw and seqs:
            clean.append({"route_keyword": kw, "turn_seqs": seqs})
    return clean


def get_dispatch_settings(db: Session) -> Dict[str, Any]:
    """배차 앱 전역 설정을 SystemConfig에서 조회합니다."""
    row = db.query(SystemConfig).filter(SystemConfig.key == DISPATCH_SETTINGS_KEY).first()
    raw = row.value if row and isinstance(row.value, dict) else {}
    merged = {**DEFAULT_DISPATCH_SETTINGS, **raw}
    for legacy_key in ("night_turn_seqs", "night_include_last_turn", "disciplined_drivers"):
        merged.pop(legacy_key, None)
    merged["preview_enabled"] = bool(merged.get("preview_enabled", True))
    merged["preview_force_open"] = bool(merged.get("preview_force_open", False))
    merged["preview_start_offset"] = _clamp_int(merged.get("preview_start_offset"), 0, 30, 3)
    merged["preview_days"] = _clamp_int(merged.get("preview_days"), 1, 30, 5)
    merged["preview_open_time"] = _normalize_hhmm(merged.get("preview_open_time"), "17:00")
    merged["preview_pause_message"] = (
        str(merged.get("preview_pause_message") or "").strip()
        or DEFAULT_DISPATCH_SETTINGS["preview_pause_message"]
    )
    merged["auto_announce_enabled"] = bool(merged.get("auto_announce_enabled", False))
    merged["auto_announce_time"] = _normalize_hhmm(merged.get("auto_announce_time"), "17:00")
    merged["auto_announce_push"] = bool(merged.get("auto_announce_push", True))
    merged["auto_announce_skip_if_confirmed"] = bool(merged.get("auto_announce_skip_if_confirmed", True))
    merged["auto_announce_title_template"] = (
        str(merged.get("auto_announce_title_template") or "").strip()
        or DEFAULT_DISPATCH_SETTINGS["auto_announce_title_template"]
    )
    merged["auto_announce_body_template"] = (
        str(merged.get("auto_announce_body_template") or "").strip()
        or DEFAULT_DISPATCH_SETTINGS["auto_announce_body_template"]
    )
    merged["reannounce_title_template"] = (
        str(merged.get("reannounce_title_template") or "").strip()
        or DEFAULT_DISPATCH_SETTINGS["reannounce_title_template"]
    )
    merged["reannounce_body_template"] = (
        str(merged.get("reannounce_body_template") or "").strip()
        or DEFAULT_DISPATCH_SETTINGS["reannounce_body_template"]
    )
    merged["announce_sender_min_rank"] = _clamp_int(merged.get("announce_sender_min_rank"), 1, 10, 4)
    merged["confirm_d_day_always_open"] = bool(merged.get("confirm_d_day_always_open", True))
    merged["confirm_d1_require_announced"] = bool(merged.get("confirm_d1_require_announced", True))
    merged["preview_allow_draft"] = bool(merged.get("preview_allow_draft", True))
    merged["show_substitute_columns"] = bool(merged.get("show_substitute_columns", True))
    rules = merged.get("route_fleet_rules")
    if not isinstance(rules, list) or len(rules) == 0:
        merged["route_fleet_rules"] = DEFAULT_ROUTE_FLEET_RULES
    merged["driver_assign_colors"] = _normalize_assign_colors(merged.get("driver_assign_colors"))
    merged["max_weekly_work_days"] = _clamp_int(merged.get("max_weekly_work_days"), 1, 7, 4)
    merged["weekly_basis"] = (
        "rolling_7d" if merged.get("weekly_basis") == "rolling_7d" else "calendar_week"
    )
    merged["min_rest_hours"] = _clamp_int(merged.get("min_rest_hours"), 0, 24, 8)
    merged["night_metric_mode"] = (
        "time_range" if merged.get("night_metric_mode") == "time_range" else "turn_count"
    )
    merged["night_route_turn_rules"] = _normalize_night_route_rules(
        merged.get("night_route_turn_rules")
    )
    merged["night_morning_end"] = _normalize_hhmm(merged.get("night_morning_end"), "06:00")
    merged["night_evening_start"] = _normalize_hhmm(merged.get("night_evening_start"), "21:00")
    merged["stats_include_draft"] = bool(merged.get("stats_include_draft", True))
    merged["enable_validation_blink"] = bool(merged.get("enable_validation_blink", True))
    merged["warn_prev_day_work"] = bool(merged.get("warn_prev_day_work", True))
    return merged


def save_dispatch_settings(db: Session, payload: Dict[str, Any]) -> Dict[str, Any]:
    """배차 앱 전역 설정을 SystemConfig에 저장합니다."""
    from domain.v1.dispatch.dispatch_resource_service import invalidate_driver_work_stats_cache

    raw_rules = payload.get("route_fleet_rules")
    clean_rules: List[Dict[str, Any]] = []
    if isinstance(raw_rules, list):
        for item in raw_rules:
            if not isinstance(item, dict):
                continue
            fkey = str(item.get("fleet_key") or "").strip()
            kws = [str(k).strip() for k in (item.get("keywords") or []) if str(k).strip()]
            if fkey and kws:
                clean_rules.append({"keywords": kws, "fleet_key": fkey})
    if not clean_rules:
        clean_rules = DEFAULT_ROUTE_FLEET_RULES

    clean: Dict[str, Any] = {
        "preview_enabled": bool(payload.get("preview_enabled", True)),
        "preview_force_open": bool(payload.get("preview_force_open", False)),
        "preview_start_offset": _clamp_int(payload.get("preview_start_offset"), 0, 30, 3),
        "preview_days": _clamp_int(payload.get("preview_days"), 1, 30, 5),
        "preview_open_time": _normalize_hhmm(payload.get("preview_open_time"), "17:00"),
        "preview_pause_message": (
            str(payload.get("preview_pause_message") or "").strip()
            or DEFAULT_DISPATCH_SETTINGS["preview_pause_message"]
        ),
        "auto_announce_enabled": bool(payload.get("auto_announce_enabled", False)),
        "auto_announce_time": _normalize_hhmm(payload.get("auto_announce_time"), "17:00"),
        "auto_announce_push": bool(payload.get("auto_announce_push", True)),
        "auto_announce_skip_if_confirmed": bool(payload.get("auto_announce_skip_if_confirmed", True)),
        "auto_announce_title_template": (
            str(payload.get("auto_announce_title_template") or "").strip()
            or DEFAULT_DISPATCH_SETTINGS["auto_announce_title_template"]
        ),
        "auto_announce_body_template": (
            str(payload.get("auto_announce_body_template") or "").strip()
            or DEFAULT_DISPATCH_SETTINGS["auto_announce_body_template"]
        ),
        "reannounce_title_template": (
            str(payload.get("reannounce_title_template") or "").strip()
            or DEFAULT_DISPATCH_SETTINGS["reannounce_title_template"]
        ),
        "reannounce_body_template": (
            str(payload.get("reannounce_body_template") or "").strip()
            or DEFAULT_DISPATCH_SETTINGS["reannounce_body_template"]
        ),
        "announce_sender_min_rank": _clamp_int(payload.get("announce_sender_min_rank"), 1, 10, 4),
        "confirm_d_day_always_open": bool(payload.get("confirm_d_day_always_open", True)),
        "confirm_d1_require_announced": bool(payload.get("confirm_d1_require_announced", True)),
        "preview_allow_draft": bool(payload.get("preview_allow_draft", True)),
        "route_fleet_rules": clean_rules,
        "show_substitute_columns": bool(payload.get("show_substitute_columns", True)),
        "driver_assign_colors": _normalize_assign_colors(payload.get("driver_assign_colors")),
        "max_weekly_work_days": _clamp_int(payload.get("max_weekly_work_days"), 1, 7, 4),
        "weekly_basis": "rolling_7d" if payload.get("weekly_basis") == "rolling_7d" else "calendar_week",
        "min_rest_hours": _clamp_int(payload.get("min_rest_hours"), 0, 24, 8),
        "night_metric_mode": "time_range" if payload.get("night_metric_mode") == "time_range" else "turn_count",
        "night_route_turn_rules": _normalize_night_route_rules(payload.get("night_route_turn_rules")),
        "night_morning_end": _normalize_hhmm(payload.get("night_morning_end"), "06:00"),
        "night_evening_start": _normalize_hhmm(payload.get("night_evening_start"), "21:00"),
        "stats_include_draft": bool(payload.get("stats_include_draft", True)),
        "enable_validation_blink": bool(payload.get("enable_validation_blink", True)),
        "warn_prev_day_work": bool(payload.get("warn_prev_day_work", True)),
    }

    row = db.query(SystemConfig).filter(SystemConfig.key == DISPATCH_SETTINGS_KEY).first()
    if row:
        row.value = clean
    else:
        db.add(
            SystemConfig(
                key=DISPATCH_SETTINGS_KEY,
                value=clean,
                description="차량 배차 앱 전역 비즈니스 설정 (예고·자동고지·매핑)",
            )
        )
    db.commit()
    invalidate_driver_work_stats_cache()
    return clean


def compute_preview_window(settings: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    """배차 예고 공개 범위(offsets 및 날짜 목록)를 계산합니다.

    정책(공개 시각 전 전체 잠금):
    - preview_enabled=False: 예고 일시 중지 (전체 잠금)
    - preview_force_open=False 이고 현재 시각(KST) < preview_open_time:
      해당일 공개 시각 이전이므로 예고 전체 잠금 (offsets=[], allowed_dates=[])
    - preview_force_open=True 또는 현재 시각(KST) >= preview_open_time:
      설정한 preview_start_offset ~ preview_start_offset + preview_days - 1 전체 공개
    """
    cur = now if now is not None else _now_kst()
    if cur.tzinfo is not None:
        cur = cur.astimezone(KST)
    today = cur.date()
    now_hhmm = cur.strftime("%H:%M")

    open_time = _normalize_hhmm(
        settings.get("preview_open_time"),
        DEFAULT_DISPATCH_SETTINGS["preview_open_time"],
    )

    if not settings.get("preview_enabled", True):
        return {
            "is_paused": True,
            "is_force_open": False,
            "open_time": open_time,
            "min_offset": None,
            "max_offset": None,
            "offsets": [],
            "allowed_dates": [],
            "reason": settings.get("preview_pause_message") or DEFAULT_DISPATCH_SETTINGS["preview_pause_message"],
        }

    start_offset = int(settings.get("preview_start_offset", DEFAULT_DISPATCH_SETTINGS["preview_start_offset"]))
    days = int(settings.get("preview_days", DEFAULT_DISPATCH_SETTINGS["preview_days"]))
    force_open = bool(settings.get("preview_force_open", False))

    if not force_open and now_hhmm < open_time:
        return {
            "is_paused": False,
            "is_force_open": False,
            "open_time": open_time,
            "min_offset": None,
            "max_offset": None,
            "offsets": [],
            "allowed_dates": [],
            "reason": f"배차 예고는 매일 {open_time} 이후부터 확인할 수 있습니다.",
        }

    max_offset = start_offset + days - 1
    if max_offset < start_offset:
        offsets: List[int] = []
    else:
        offsets = list(range(start_offset, max_offset + 1))

    allowed_dates = [(today + timedelta(days=off)).isoformat() for off in offsets]
    if not offsets:
        reason = f"배차 예고는 매일 {open_time} 이후부터 확인할 수 있습니다."
    else:
        reason = f"조회 가능 범위: 오늘 기준 +{offsets[0]}일 ~ +{offsets[-1]}일"

    return {
        "is_paused": False,
        "is_force_open": force_open,
        "open_time": open_time,
        "min_offset": offsets[0] if offsets else None,
        "max_offset": offsets[-1] if offsets else None,
        "offsets": offsets,
        "allowed_dates": allowed_dates,
        "reason": reason,
    }


def verify_custom_preview_access(db: Session, target_date: date) -> None:
    """일반 사원용 배차 조회 날짜 접근 가능 여부를 검증합니다."""
    now_kst = _now_kst()
    today = now_kst.date()
    tomorrow = today + timedelta(days=1)
    settings = get_dispatch_settings(db)
    if target_date in (today, tomorrow):
        return
    win = compute_preview_window(settings, now=now_kst)
    if win["is_paused"]:
        raise HTTPException(status_code=403, detail=win["reason"])
    if target_date.isoformat() not in win["allowed_dates"]:
        raise HTTPException(
            status_code=403,
            detail=f"{target_date.isoformat()} 배차 예고는 아직 공개 전입니다. ({win['reason']})",
        )
