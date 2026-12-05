"""
==============================================================================
[위젯 레지스트리 정책 서비스 (domain/system/widget_policy_service.py)]
==============================================================================
- 기본 내장 위젯 5종(board-recent, slider, chart, pdf-embed, video-embed)과
  관리자(Lv.9)가 UI에서 직접 등록하는 커스텀 위젯(기존 엔진 프리셋 / HTML 템플릿)을
  SystemConfig(key="widget_registry")에 영구 저장하고 런타임 정책을 제공합니다.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List

from sqlalchemy.orm import Session

from models import SystemConfig

WIDGET_REGISTRY_CONFIG_KEY = "widget_registry"
WIDGET_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,48}$")
SUPPORTED_ENGINES = {
    "board-recent",
    "kpi-grid",
    "tabs",
    "schedule-upcoming",
    "slider",
    "chart",
    "pdf-embed",
    "video-embed",
    "html-template",
}

DEFAULT_WIDGET_POLICIES: List[Dict[str, Any]] = [
    {
        "widget_id": "board-recent",
        "engine_id": "board-recent",
        "is_builtin": True,
        "label": "최신 게시물 (실시간)",
        "category": "live",
        "icon": "ph:newspaper-bold",
        "selector": '[data-widget="board-recent"]',
        "description": "지정한 게시판 슬러그의 최신 게시물 목록을 실시간 API로 불러와 표시합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {"slug": "notice", "limit": 5, "layout": "list"},
        "html_template": "",
        "sample_html": '<div data-widget="board-recent" data-slug="notice" data-limit="5" data-title="📢 최신 공지사항"></div>',
    },
    {
        "widget_id": "kpi-grid",
        "engine_id": "kpi-grid",
        "is_builtin": True,
        "label": "KPI / 현황 숫자 카드",
        "category": "data",
        "icon": "ph:chart-line-up-bold",
        "selector": '[data-widget="kpi-grid"]',
        "description": "공지·대시보드 페이지 상단에 핵심 지표 2~4개를 반응형 숫자 카드로 배치합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {
            "title": "금월 운영 현황",
            "items": [
                {"label": "금월 무사고", "value": "28일", "sub": "목표 30일", "tone": "emerald", "icon": "ph:shield-check-bold"},
                {"label": "정상 운행률", "value": "99.4%", "sub": "전월 대비 +0.2%", "tone": "blue", "icon": "ph:bus-bold"},
                {"label": "공지 확인률", "value": "94%", "sub": "전 직원 기준", "tone": "violet", "icon": "ph:check-circle-bold"},
                {"label": "대기 민원", "value": "0건", "sub": "전원 처리 완료", "tone": "amber", "icon": "ph:bell-ringing-bold"},
            ],
        },
        "html_template": "",
        "sample_html": '<div data-widget="kpi-grid" data-title="📊 금월 운영 현황"></div>',
    },
    {
        "widget_id": "tabs",
        "engine_id": "tabs",
        "is_builtin": True,
        "label": "탭 / 단계별 매뉴얼",
        "category": "layout",
        "icon": "ph:tabs-bold",
        "selector": '[data-widget="tabs"]',
        "description": "긴 안내문이나 업무 매뉴얼을 깔끔한 탭 또는 단계별(steps) UI로 전환해 보여줍니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {
            "title": "업무 이용 가이드",
            "mode": "steps",
            "items": [
                {"label": "로그인", "content": "<p>부여받은 아이디와 비밀번호 또는 생체인증(패스키)으로 로그인합니다.</p>"},
                {"label": "배차 확인", "content": "<p>하단 퀵 메뉴에서 <strong>배차표</strong>를 열어 오늘 노선과 차량을 확인합니다.</p>"},
                {"label": "공지·일정", "content": "<p>중요 공지사항과 다가오는 사내 일정을 수시로 확인합니다.</p>"},
            ],
        },
        "html_template": "",
        "sample_html": '<div data-widget="tabs" data-mode="steps" data-title="📘 업무 이용 가이드"></div>',
    },
    {
        "widget_id": "schedule-upcoming",
        "engine_id": "schedule-upcoming",
        "is_builtin": True,
        "label": "일정 미니 위젯 (실시간)",
        "category": "live",
        "icon": "ph:calendar-dots-bold",
        "selector": '[data-widget="schedule-upcoming"]',
        "description": "다가오는 사내 일정 N건을 실시간 조회하여 D-Day 배지와 함께 자동 표시합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {"title": "📅 다가오는 사내 일정", "limit": 5, "days": 30, "category": "ALL"},
        "html_template": "",
        "sample_html": '<div data-widget="schedule-upcoming" data-limit="5" data-days="30" data-title="📅 다가오는 사내 일정"></div>',
    },
    {
        "widget_id": "slider",
        "engine_id": "slider",
        "is_builtin": True,
        "label": "이미지 슬라이더",
        "category": "media",
        "icon": "ph:slideshow-bold",
        "selector": "[data-tiptap-slider]",
        "description": "여러 장의 사진을 반응형 스와이프 슬라이더(SM/MD/LG 단계별 썸네일 + 라이트박스)로 표시합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {"aspect": "16/9", "autoplay": False, "showThumbs": True},
        "html_template": "",
        "sample_html": '<div data-tiptap-slider="true" data-title="현장 사진" data-aspect="16/9" data-show-thumbs="true" data-images=\'[]\'></div>',
    },
    {
        "widget_id": "chart",
        "engine_id": "chart",
        "is_builtin": True,
        "label": "데이터 차트",
        "category": "data",
        "icon": "ph:chart-bar-bold",
        "selector": "[data-tiptap-chart]",
        "description": "막대·선·원형·도넛 Chart.js 데이터 시각화 블록을 본문에 렌더링합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {"chartType": "bar", "showLegend": True},
        "html_template": "",
        "sample_html": '<div data-tiptap-chart="true" data-chart-type="bar" data-title="월별 현황" data-labels="1월, 2월, 3월, 4월" data-values="12, 28, 19, 35"></div>',
    },
    {
        "widget_id": "pdf-embed",
        "engine_id": "pdf-embed",
        "is_builtin": True,
        "label": "PDF 썸네일 카드",
        "category": "media",
        "icon": "ph:file-pdf-bold",
        "selector": "[data-pdf-embed]",
        "description": "Gmail 스타일 PDF 1페이지 썸네일 카드와 PWA 안전 모달 미리보기를 제공합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {"subtitle": "PDF 문서"},
        "html_template": "",
        "sample_html": '<div data-pdf-embed="/api/media/serve/1" data-title="안내문.pdf"></div>',
    },
    {
        "widget_id": "video-embed",
        "engine_id": "video-embed",
        "is_builtin": True,
        "label": "동영상 스트리밍 카드",
        "category": "media",
        "icon": "ph:video-camera-bold",
        "selector": "[data-video-embed]",
        "description": "16:9 첫 프레임 썸네일 카드와 HTTP 206 스트리밍 모달 플레이어를 제공합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {"subtitle": "동영상"},
        "html_template": "",
        "sample_html": '<div data-video-embed="/api/media/serve/1" data-title="현장영상.mp4"></div>',
    },
]

BUILTIN_IDS = {w["widget_id"] for w in DEFAULT_WIDGET_POLICIES}


def _clamp_rank(val: Any, default: int = 0) -> int:
    try:
        return max(0, min(9, int(val)))
    except (TypeError, ValueError):
        return default


def _load_store(db: Session) -> Dict[str, Any]:
    row = db.query(SystemConfig).filter(SystemConfig.key == WIDGET_REGISTRY_CONFIG_KEY).first()
    if not row or not row.value:
        return {"overrides": {}, "custom": {}}
    try:
        raw = json.loads(row.value)
        if not isinstance(raw, dict):
            return {"overrides": {}, "custom": {}}
        # 구버전(평면 overrides dict) 하위 호환
        if "overrides" in raw or "custom" in raw:
            return {
                "overrides": raw.get("overrides") if isinstance(raw.get("overrides"), dict) else {},
                "custom": raw.get("custom") if isinstance(raw.get("custom"), dict) else {},
            }
        return {"overrides": raw, "custom": {}}
    except (TypeError, ValueError):
        return {"overrides": {}, "custom": {}}


def _save_store(db: Session, store: Dict[str, Any]) -> None:
    payload = json.dumps(store, ensure_ascii=False)
    row = db.query(SystemConfig).filter(SystemConfig.key == WIDGET_REGISTRY_CONFIG_KEY).first()
    if row:
        row.value = payload
    else:
        row = SystemConfig(
            key=WIDGET_REGISTRY_CONFIG_KEY,
            value=payload,
            description="위젯 레지스트리(SafeHtml 동적 위젯) 활성화·권한·프리셋·HTML 템플릿 거버넌스 설정",
        )
        db.add(row)
    db.commit()


def get_widget_policies(db: Session) -> List[Dict[str, Any]]:
    """기본 내장 위젯 5종 + 관리자 등록 커스텀 위젯 전체를 병합 반환합니다."""
    store = _load_store(db)
    overrides = store["overrides"]
    custom_map = store["custom"]

    merged: List[Dict[str, Any]] = []
    for base in DEFAULT_WIDGET_POLICIES:
        wid = base["widget_id"]
        ov = overrides.get(wid) or {}
        merged.append(
            {
                **base,
                "description": str(ov.get("description") or base["description"]),
                "is_active": bool(ov.get("is_active", base["is_active"])),
                "min_read_rank": _clamp_rank(ov.get("min_read_rank", base["min_read_rank"]), base["min_read_rank"]),
                "show_in_editor": bool(ov.get("show_in_editor", base["show_in_editor"])),
                "default_props": ov.get("default_props")
                if isinstance(ov.get("default_props"), dict)
                else dict(base["default_props"]),
                "html_template": str(ov.get("html_template") or base["html_template"]),
                "sample_html": str(ov.get("sample_html") or base["sample_html"]),
            }
        )

    for wid, item in custom_map.items():
        if not isinstance(item, dict) or wid in BUILTIN_IDS:
            continue
        engine_id = item.get("engine_id") if item.get("engine_id") in SUPPORTED_ENGINES else "html-template"
        merged.append(
            {
                "widget_id": wid,
                "engine_id": engine_id,
                "is_builtin": False,
                "label": str(item.get("label") or wid),
                "category": str(item.get("category") or ("layout" if engine_id == "html-template" else "live")),
                "icon": str(item.get("icon") or ("ph:code-block-bold" if engine_id == "html-template" else "ph:puzzle-piece-bold")),
                "selector": f'[data-widget="{wid}"]',
                "description": str(item.get("description") or "관리자 등록 커스텀 위젯"),
                "is_active": bool(item.get("is_active", True)),
                "min_read_rank": _clamp_rank(item.get("min_read_rank", 0), 0),
                "show_in_editor": bool(item.get("show_in_editor", True)),
                "default_props": item.get("default_props") if isinstance(item.get("default_props"), dict) else {},
                "html_template": str(item.get("html_template") or ""),
                "sample_html": str(item.get("sample_html") or f'<div data-widget="{wid}"></div>'),
            }
        )

    return merged


def create_custom_widget(db: Session, payload: Dict[str, Any]) -> Dict[str, Any]:
    wid = str(payload.get("widget_id") or "").strip().lower()
    if not WIDGET_ID_RE.match(wid):
        raise ValueError("위젯 ID는 영문 소문자·숫자·하이픈(-)·언더스코어(_) 2~49자로 입력하세요.")
    if wid in BUILTIN_IDS:
        raise ValueError(f"기본 내장 위젯 ID({wid})와 중복됩니다.")

    store = _load_store(db)
    if wid in store["custom"]:
        raise ValueError(f"이미 등록된 커스텀 위젯 ID입니다: {wid}")

    engine_id = str(payload.get("engine_id") or "html-template").strip()
    if engine_id not in SUPPORTED_ENGINES:
        raise ValueError(f"지원하지 않는 엔진 유형입니다: {engine_id}")

    label = str(payload.get("label") or wid).strip()
    category = str(payload.get("category") or ("layout" if engine_id == "html-template" else "live")).strip()
    default_props = payload.get("default_props") if isinstance(payload.get("default_props"), dict) else {}
    html_template = str(payload.get("html_template") or "").strip()
    sample_html = str(payload.get("sample_html") or "").strip() or f'<div data-widget="{wid}"></div>'

    store["custom"][wid] = {
        "widget_id": wid,
        "engine_id": engine_id,
        "label": label,
        "category": category,
        "icon": str(payload.get("icon") or ("ph:code-block-bold" if engine_id == "html-template" else "ph:puzzle-piece-bold")),
        "description": str(payload.get("description") or "").strip() or f"{engine_id} 기반 커스텀 위젯",
        "is_active": bool(payload.get("is_active", True)),
        "min_read_rank": _clamp_rank(payload.get("min_read_rank", 0), 0),
        "show_in_editor": bool(payload.get("show_in_editor", True)),
        "default_props": default_props,
        "html_template": html_template,
        "sample_html": sample_html,
    }
    _save_store(db, store)

    for item in get_widget_policies(db):
        if item["widget_id"] == wid:
            return item
    raise ValueError("커스텀 위젯 등록에 실패했습니다.")


def update_widget_policy(db: Session, widget_id: str, patch: Dict[str, Any]) -> Dict[str, Any]:
    store = _load_store(db)
    is_builtin = widget_id in BUILTIN_IDS
    if not is_builtin and widget_id not in store["custom"]:
        raise ValueError(f"등록되지 않은 위젯 ID입니다: {widget_id}")

    target_dict = store["overrides"] if is_builtin else store["custom"]
    current = dict(target_dict.get(widget_id) or {})

    if "label" in patch and isinstance(patch["label"], str) and patch["label"].strip():
        current["label"] = patch["label"].strip()
    if "is_active" in patch and patch["is_active"] is not None:
        current["is_active"] = bool(patch["is_active"])
    if "min_read_rank" in patch and patch["min_read_rank"] is not None:
        current["min_read_rank"] = _clamp_rank(patch["min_read_rank"], 0)
    if "show_in_editor" in patch and patch["show_in_editor"] is not None:
        current["show_in_editor"] = bool(patch["show_in_editor"])
    if "default_props" in patch and isinstance(patch["default_props"], dict):
        current["default_props"] = patch["default_props"]
    if "html_template" in patch and isinstance(patch["html_template"], str):
        current["html_template"] = patch["html_template"].strip()
    if "sample_html" in patch and isinstance(patch["sample_html"], str):
        current["sample_html"] = patch["sample_html"].strip()
    if "description" in patch and isinstance(patch["description"], str):
        current["description"] = patch["description"].strip()

    target_dict[widget_id] = current
    _save_store(db, store)

    for item in get_widget_policies(db):
        if item["widget_id"] == widget_id:
            return item
    raise ValueError(f"위젯 갱신 실패: {widget_id}")


def delete_custom_widget(db: Session, widget_id: str) -> None:
    if widget_id in BUILTIN_IDS:
        raise ValueError("기본 내장 위젯은 삭제할 수 없습니다. 비활성화(OFF)를 사용해 주세요.")
    store = _load_store(db)
    if widget_id not in store["custom"]:
        raise ValueError(f"등록되지 않은 커스텀 위젯입니다: {widget_id}")
    del store["custom"][widget_id]
    _save_store(db, store)


def reset_widget_policies(db: Session) -> List[Dict[str, Any]]:
    store = _load_store(db)
    store["overrides"] = {}
    _save_store(db, store)
    return get_widget_policies(db)


def get_runtime_widget_policies(db: Session, user_rank: int) -> Dict[str, Dict[str, Any]]:
    """SafeHtml 런타임 하이드레이션용 경량 정책 맵 반환 (내장 + 커스텀 위젯 모두 포함)"""
    policies = get_widget_policies(db)
    result: Dict[str, Dict[str, Any]] = {}
    for w in policies:
        is_active = bool(w["is_active"])
        min_rank = int(w["min_read_rank"])
        allowed = is_active and (user_rank >= 9 or user_rank >= min_rank)
        result[w["widget_id"]] = {
            "engine_id": w["engine_id"],
            "is_builtin": bool(w.get("is_builtin", False)),
            "is_active": is_active,
            "min_read_rank": min_rank,
            "allowed": allowed,
            "show_in_editor": bool(w["show_in_editor"]),
            "default_props": w["default_props"],
            "html_template": w.get("html_template") or "",
        }
    return result
