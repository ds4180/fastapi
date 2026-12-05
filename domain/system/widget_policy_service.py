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
    "read-confirm",
    "biometric-confirm",
    "approval",
    "reaction",
    "attendance",
    "vote",
    "rating",
    "bookmark",
    "subscribe",
    "share",
    "report",
    "my-status",
    "alert-banner",
    "page-toc",
    "countdown",
    "timeline",
    "checklist",
    "faq",
    "link-grid",
    "chart-advanced",
    "slider",
    "chart",
    "pdf-embed",
    "video-embed",
    "html-embed",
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
        "widget_id": "read-confirm",
        "engine_id": "read-confirm",
        "is_builtin": True,
        "label": "필독 확인 버튼",
        "category": "live",
        "icon": "ph:check-square-offset-bold",
        "selector": '[data-widget="read-confirm"]',
        "description": "공지·규정 페이지 하단에 숙지 확인 버튼을 배치하고 확인자 수와 완료 시각을 AuditLog에 기록합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {
            "key": "notice-default",
            "title": "공지사항 필독 확인",
            "description": "위 내용을 모두 읽고 숙지하셨다면 아래 버튼을 눌러 확인을 완료해 주세요.",
            "buttonText": "위 내용을 확인했습니다",
        },
        "html_template": "",
        "sample_html": '<div data-widget="read-confirm" data-key="notice-2026-01" data-title="안전운행 수칙 필독 확인" data-button-text="숙지 완료 확인"></div>',
    },
    {
        "widget_id": "biometric-confirm",
        "engine_id": "biometric-confirm",
        "is_builtin": True,
        "label": "지문인식 필독 서명",
        "category": "live",
        "icon": "ph:fingerprint-bold",
        "selector": '[data-widget="biometric-confirm"]',
        "description": "WebAuthn Passkey 지문·생체인증 서명을 통과해야 완료되는 고신뢰 필독 확인 위젯입니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {
            "key": "bio-notice-default",
            "title": "지문인식 필독 전자서명",
            "description": "중요 규정·안전지침 확인을 위해 등록된 기기의 지문(생체인증)으로 서명해 주세요.",
            "buttonText": "지문인식으로 확인 서명",
        },
        "html_template": "",
        "sample_html": '<div data-widget="biometric-confirm" data-key="safety-sign-2026" data-title="중요 안전지침 지문 서명" data-button-text="지문으로 확인 서명"></div>',
    },
    {
        "widget_id": "approval",
        "engine_id": "approval",
        "is_builtin": True,
        "label": "승인 · 결재 위젯",
        "category": "live",
        "icon": "ph:stamp-bold",
        "selector": '[data-widget="approval"]',
        "description": "페이지 본문에 승인·반려·보류 결재 박스와 결재 의견 이력을 배치합니다 (AuditLog PAGE_APPROVAL 연동).",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {
            "key": "page-approval-default",
            "title": "📋 문서 승인 · 결재",
            "approveRank": 4,
        },
        "html_template": "",
        "sample_html": '<div data-widget="approval" data-key="doc-approval-2026" data-title="📋 운영안 승인 · 결재" data-approve-rank="4"></div>',
    },
    {
        "widget_id": "reaction",
        "engine_id": "reaction",
        "is_builtin": True,
        "label": "좋아요 · 반응 위젯",
        "category": "live",
        "icon": "ph:thumbs-up-bold",
        "selector": '[data-widget="reaction"]',
        "description": "페이지 본문에 좋아요·싫어요 반응 버튼과 실시간 카운트를 배치합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {"key": "page-reaction-default", "title": "👍 이 페이지가 도움이 되셨나요?", "showDislike": True},
        "html_template": "",
        "sample_html": '<div data-widget="reaction" data-key="guide-react-1" data-title="👍 이 안내가 도움이 되셨나요?"></div>',
    },
    {
        "widget_id": "attendance",
        "engine_id": "attendance",
        "is_builtin": True,
        "label": "참석 · 신청 여부 위젯",
        "category": "live",
        "icon": "ph:calendar-check-bold",
        "selector": '[data-widget="attendance"]',
        "description": "행사·교육 페이지에 참석/미정/불참 응답 버튼과 정원·응답자 명단을 배치합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {"key": "event-attend-default", "title": "🗓️ 행사 참석 여부 신청", "maxCapacity": 0},
        "html_template": "",
        "sample_html": '<div data-widget="attendance" data-key="event-2026-01" data-title="🗓️ 정기 안전교육 참석 신청" data-max-capacity="30"></div>',
    },
    {
        "widget_id": "vote",
        "engine_id": "vote",
        "is_builtin": True,
        "label": "간편 투표 위젯",
        "category": "live",
        "icon": "ph:chart-bar-horizontal-bold",
        "selector": '[data-widget="vote"]',
        "description": "페이지 안에 찬반·다지선다 실시간 투표 및 득표율 막대그래프를 배치합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {"key": "page-vote-default", "title": "🗳️ 의견 투표", "options": ["찬성", "반대", "보류"], "multiple": False},
        "html_template": "",
        "sample_html": '<div data-widget="vote" data-key="vote-2026-01" data-title="🗳️ 하계 워크숍 희망 일정"></div>',
    },
    {
        "widget_id": "rating",
        "engine_id": "rating",
        "is_builtin": True,
        "label": "별점 · 평가 위젯",
        "category": "live",
        "icon": "ph:star-fill",
        "selector": '[data-widget="rating"]',
        "description": "1~5점 별점 평가와 평균 별점·참여 인원을 실시간 표시합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {"key": "page-rating-default", "title": "⭐ 만족도 별점 평가"},
        "html_template": "",
        "sample_html": '<div data-widget="rating" data-key="rating-2026-01" data-title="⭐ 안내 문서 만족도 평가"></div>',
    },
    {
        "widget_id": "bookmark",
        "engine_id": "bookmark",
        "is_builtin": True,
        "label": "북마크 · 스크랩 위젯",
        "category": "live",
        "icon": "ph:bookmark-simple-bold",
        "selector": '[data-widget="bookmark"]',
        "description": "중요 페이지 북마크/스크랩 토글 버튼과 누적 수를 표시합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {"key": "page-bookmark-default", "label": "북마크"},
        "html_template": "",
        "sample_html": '<div data-widget="bookmark" data-key="doc-bm-1" data-label="이 페이지 스크랩"></div>',
    },
    {
        "widget_id": "subscribe",
        "engine_id": "subscribe",
        "is_builtin": True,
        "label": "알림 구독 위젯",
        "category": "live",
        "icon": "ph:bell-bold",
        "selector": '[data-widget="subscribe"]',
        "description": "페이지 업데이트 알림 구독 토글 버튼과 구독자 수를 표시합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {"key": "page-sub-default", "label": "업데이트 알림 받기"},
        "html_template": "",
        "sample_html": '<div data-widget="subscribe" data-key="doc-sub-1" data-label="업데이트 알림 받기"></div>',
    },
    {
        "widget_id": "share",
        "engine_id": "share",
        "is_builtin": True,
        "label": "공유하기 위젯",
        "category": "live",
        "icon": "ph:share-network-bold",
        "selector": '[data-widget="share"]',
        "description": "페이지 링크 복사·모바일 네이티브 공유 및 공유 횟수 집계를 제공합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {"key": "page-share-default", "label": "페이지 공유하기"},
        "html_template": "",
        "sample_html": '<div data-widget="share" data-key="doc-share-1" data-label="이 페이지 공유"></div>',
    },
    {
        "widget_id": "report",
        "engine_id": "report",
        "is_builtin": True,
        "label": "신고 접수 위젯",
        "category": "live",
        "icon": "ph:flag-bold",
        "selector": '[data-widget="report"]',
        "description": "오류·부적절 내용 신고 접수 및 통합 관제 보안 감사로그 자동 연동을 제공합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {"key": "page-report-default", "label": "오류/신고 접수"},
        "html_template": "",
        "sample_html": '<div data-widget="report" data-key="doc-report-1" data-label="내용 오류 신고"></div>',
    },
    {
        "widget_id": "my-status",
        "engine_id": "my-status",
        "is_builtin": True,
        "label": "내 현황 대시보드 카드",
        "category": "live",
        "icon": "ph:user-circle-check-bold",
        "selector": '[data-widget="my-status"]',
        "description": "로그인 사용자의 이름·소속·등급과 실시간 미확인 알림/지시사항 건수를 요약 카드로 표시합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {"title": "내 업무 현황"},
        "html_template": "",
        "sample_html": '<div data-widget="my-status" data-title="👋 {{user_name}}님의 오늘 현황"></div>',
    },
    {
        "widget_id": "alert-banner",
        "engine_id": "alert-banner",
        "is_builtin": True,
        "label": "실시간 긴급공지 배너",
        "category": "live",
        "icon": "ph:siren-bold",
        "selector": '[data-widget="alert-banner"]',
        "description": "현재 발령 중인 사내 긴급 공지(/api/alert/active)가 있을 때만 페이지 상단에 자동 노출합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {"limit": 3, "hideWhenEmpty": True},
        "html_template": "",
        "sample_html": '<div data-widget="alert-banner" data-limit="3"></div>',
    },
    {
        "widget_id": "page-toc",
        "engine_id": "page-toc",
        "is_builtin": True,
        "label": "페이지 자동 목차",
        "category": "layout",
        "icon": "ph:list-bullets-bold",
        "selector": '[data-widget="page-toc"]',
        "description": "본문 내 제목(h2, h3)을 자동 스캔하여 클릭 시 부드럽게 이동하는 목차 네비게이션을 생성합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {"title": "📑 이 페이지 목차", "maxDepth": 3},
        "html_template": "",
        "sample_html": '<div data-widget="page-toc" data-title="📑 문서 목차" data-max-depth="3"></div>',
    },
    {
        "widget_id": "countdown",
        "engine_id": "countdown",
        "is_builtin": True,
        "label": "디데이 / 카운트다운",
        "category": "data",
        "icon": "ph:timer-bold",
        "selector": '[data-widget="countdown"]',
        "description": "목표 일시까지 남은 일·시·분·초를 1초마다 실시간으로 카운트다운합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {
            "title": "⏳ 마감까지 남은 시간",
            "target": "2026-12-31T18:00:00+09:00",
            "doneText": "🎉 마감(완료)되었습니다.",
            "tone": "blue",
        },
        "html_template": "",
        "sample_html": '<div data-widget="countdown" data-title="⏳ 연말 정산 마감" data-target="2026-12-31T18:00:00+09:00"></div>',
    },
    {
        "widget_id": "timeline",
        "engine_id": "timeline",
        "is_builtin": True,
        "label": "타임라인 / 진행 단계",
        "category": "layout",
        "icon": "ph:git-commit-bold",
        "selector": '[data-widget="timeline"]',
        "description": "연혁, 행사 순서, 프로젝트 마일스톤을 상태(done/active/upcoming) 배지와 함께 세로 타임라인으로 표시합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {
            "title": "🗺️ 진행 타임라인",
            "items": [
                {"date": "1단계", "title": "사전 점검", "desc": "차량 및 운행 노선 사전 확인", "status": "done"},
                {"date": "2단계", "title": "현장 투입", "desc": "실시간 배차표 확인 후 운행 개시", "status": "active"},
                {"date": "3단계", "title": "종료 보고", "desc": "운행 일지 및 특이사항 마감 등록", "status": "upcoming"},
            ],
        },
        "html_template": "",
        "sample_html": '<div data-widget="timeline" data-title="🗺️ 업무 진행 단계"></div>',
    },
    {
        "widget_id": "checklist",
        "engine_id": "checklist",
        "is_builtin": True,
        "label": "인터랙티브 체크리스트",
        "category": "layout",
        "icon": "ph:list-checks-bold",
        "selector": '[data-widget="checklist"]',
        "description": "점검표·온보딩 가이드를 사용자가 직접 체크하며 진행률(%)을 확인하고 브라우저에 자동 저장합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {
            "key": "daily-check",
            "title": "✅ 출근 전 필수 점검표",
            "items": [
                "타이어 공기압 및 외관 이상 유무 확인",
                "오늘 배차표 및 노선 변경사항 확인",
                "긴급 공지사항 및 기상 특보 확인",
                "단말기 및 블랙박스 정상 작동 확인",
            ],
        },
        "html_template": "",
        "sample_html": '<div data-widget="checklist" data-key="daily-check" data-title="✅ 출근 전 필수 점검표"></div>',
    },
    {
        "widget_id": "faq",
        "engine_id": "faq",
        "is_builtin": True,
        "label": "검색형 FAQ 아코디언",
        "category": "layout",
        "icon": "ph:question-bold",
        "selector": '[data-widget="faq"]',
        "description": "자주 묻는 질문 목록에 실시간 키워드 검색과 펼치기/접기 아코디언 UI를 제공합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {
            "title": "❓ 자주 묻는 질문 (FAQ)",
            "items": [
                {"q": "지문인식(패스키)은 어디서 등록하나요?", "a": "우측 상단 내 프로필 → 보안 설정 메뉴에서 현재 기기의 지문/Face ID를 등록할 수 있습니다."},
                {"q": "휴무 신청은 며칠 전까지 가능한가요?", "a": "휴무 신청 메뉴에서 배차 확정 마감일 전까지 신청 및 변경이 가능합니다."},
                {"q": "비밀번호를 잊어버렸을 때는 어떻게 하나요?", "a": "소속 관리자에게 초기화를 요청하시면 임시 비밀번호를 발급받을 수 있습니다."},
            ],
        },
        "html_template": "",
        "sample_html": '<div data-widget="faq" data-title="❓ 자주 묻는 질문"></div>',
    },
    {
        "widget_id": "link-grid",
        "engine_id": "link-grid",
        "is_builtin": True,
        "label": "퀵링크 포털 그리드",
        "category": "layout",
        "icon": "ph:squares-four-bold",
        "selector": '[data-widget="link-grid"]',
        "description": "자주 가는 내부 메뉴나 외부 링크를 아이콘 카드 그리드(2~4열)로 배치합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {
            "title": "🚀 빠른 바로가기",
            "cols": 3,
            "items": [
                {"label": "공지사항", "desc": "사내 주요 공지 확인", "href": "/v1/board/notice", "icon": "ph:megaphone-bold", "tone": "blue"},
                {"label": "사내 일정", "desc": "월간 주요 일정표", "href": "/v1/schedule", "icon": "ph:calendar-dots-bold", "tone": "emerald"},
                {"label": "지문 보안설정", "desc": "패스키 등록 및 관리", "href": "/v1/pages/profile/biometric", "icon": "ph:fingerprint-bold", "tone": "violet"},
            ],
        },
        "html_template": "",
        "sample_html": '<div data-widget="link-grid" data-title="🚀 빠른 바로가기" data-cols="3"></div>',
    },
    {
        "widget_id": "chart-advanced",
        "engine_id": "chart-advanced",
        "is_builtin": True,
        "label": "고급 복합 차트 (Chart.js Pro)",
        "category": "data",
        "icon": "ph:chart-line-bold",
        "selector": '[data-widget="chart-advanced"]',
        "description": "이중 Y축·막대+꺾은선 복합·그라데이션 채우기·목표 기준선·데이터 라벨·표 전환·PNG 저장을 지원하는 Chart.js 고급 위젯 (예제 2종 포함).",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {
            "preset": "dual-axis-ops",
            "title": "📊 월별 운행 실적 & 정시율 추이 (이중 Y축 복합 차트)",
            "subtitle": "막대(운행 건수) + 그라데이션 꺾은선(정시율 %) + 목표 기준선(98%)",
            "height": 340,
        },
        "html_template": "",
        "sample_html": '<div data-widget="chart-advanced" data-preset="dual-axis-ops"></div>\n<div data-widget="chart-advanced" data-preset="radar-quality"></div>',
    },
    {
        "widget_id": "chart-radar",
        "engine_id": "chart-advanced",
        "is_builtin": True,
        "label": "다차원 비교 레이더 차트 (예제)",
        "category": "data",
        "icon": "ph:polygon-bold",
        "selector": '[data-widget="chart-radar"]',
        "description": "전월 대비 금월 6대 핵심 운영 지표(안전·정시·친절·정비·연비·공지이행)를 다차원 레이더 차트로 비교합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": True,
        "default_props": {
            "preset": "radar-quality",
            "title": "🕸️ 6대 핵심 운영 지표 비교 (다차원 레이더 차트)",
            "subtitle": "전월 대비 금월 안전·정시·친절·정비·연비·공지이행 종합 평가",
            "height": 340,
        },
        "html_template": "",
        "sample_html": '<div data-widget="chart-radar"></div>',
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
    {
        "widget_id": "html-embed",
        "engine_id": "html-embed",
        "is_builtin": True,
        "label": "HTML 문서 카드",
        "category": "media",
        "icon": "ph:file-html-bold",
        "selector": "[data-html-embed]",
        "description": "업로드된 .html/.htm 첨부 문서를 Gmail 스타일 카드 + PWA 안전 샌드박스 모달로 표시합니다.",
        "is_active": True,
        "min_read_rank": 0,
        "show_in_editor": False,
        "default_props": {"subtitle": "HTML 문서"},
        "html_template": "",
        "sample_html": '<div data-html-embed="/api/media/serve/1" data-title="샘플안내문.html"></div>',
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
            "label": w.get("label") or w["widget_id"],
            "category": w.get("category") or "layout",
            "icon": w.get("icon") or "ph:puzzle-piece-bold",
            "description": w.get("description") or "",
            "is_active": is_active,
            "min_read_rank": min_rank,
            "allowed": allowed,
            "show_in_editor": bool(w["show_in_editor"]),
            "default_props": w["default_props"],
            "html_template": w.get("html_template") or "",
        }
    return result
