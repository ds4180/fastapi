"""
============================================================================
[태스크·스케줄러 기본 메타데이터 및 기본 정책 (domain/system/task_policy_defaults.py)]
============================================================================
"""

from __future__ import annotations

from typing import Any, Dict, List

DEFAULT_TASK_METADATA: Dict[str, Dict[str, Any]] = {
    "DISPATCH_AUTO_ANNOUNCE": {
        "label": "명일 배차 자동 확정·고지",
        "description": "설정된 D-1 배차 공개 시각 도래 시 명일 배차를 자동 확정하고 승무원에게 알림·웹푸시를 발송합니다.",
        "category": "배차/동기화",
        "icon": "solar:bus-bold-duotone",
        "example": {},
    },
    "DYNAMIC_GROUP_REFRESH": {
        "label": "오늘 운행·휴무 기사 그룹 동기화",
        "description": "당일 배차 및 승인된 휴무 일정과 대조하여 알림 타겟팅용 동적 승무원 그룹을 최신화합니다.",
        "category": "배차/동기화",
        "icon": "solar:users-group-two-rounded-bold-duotone",
        "example": {},
    },
    "CHECK_MINIAPP_ALARMS": {
        "label": "미니앱 리마인더 알람 감시·발송",
        "description": "예약 시각이 도래한 미니앱 개인/업무 알람을 감지하여 백그라운드 Web Push 및 실시간 신호를 보냅니다.",
        "category": "알림/리마인더",
        "icon": "solar:bell-bing-bold-duotone",
        "example": {},
    },
    "SYSTEM_WATCHDOG_INSPECTION": {
        "label": "시스템 이상징후 자율 감시 (Watchdog)",
        "description": "워커 연속 실패, 보안 침해 로그, 긴급 지시 미확인 지연 등 전사 이상 징후를 주기적으로 점검합니다.",
        "category": "보안/관제",
        "icon": "solar:shield-check-bold-duotone",
        "example": {},
    },
    "DATA_RETENTION_GC": {
        "label": "전사 만료 이력·Redis 메모리 청소",
        "description": "보존 기한이 지난 감사로그, 만료 세션, 완료 태스크 이력 및 Redis 고아 키를 자동 정리합니다.",
        "category": "정리/보관",
        "icon": "solar:database-bold-duotone",
        "example": {},
    },
    "MEDIA_GC": {
        "label": "미디어 스토리지 가비지 컬렉션",
        "description": "고립 파일, 유령 레코드, 만료된 삭제 격리(.DEL_) 파일 및 시한부 원본 이미지를 안전하게 정리합니다.",
        "category": "정리/보관",
        "icon": "solar:broom-bold-duotone",
        "example": {"indices": [1, 2, 3, 4, 5, 6]},
    },
    "THUMB_GEN": {
        "label": "고해상도 사진 썸네일 생성",
        "description": "업로드된 원본 이미지를 모바일·웹에서 초고속으로 서빙하기 위한 WebP 축소판(SM/MD/LG)을 생성합니다.",
        "category": "미디어",
        "icon": "solar:gallery-wide-bold-duotone",
        "example": {"asset_id": 1},
    },
    "MEDIA_BACKUP": {
        "label": "중요 사진·파일 안전 백업",
        "description": "선택된 미디어 자산을 관리자 개인 보관함(ADMIN_BACKUPS)으로 복제하여 안전하게 백업합니다.",
        "category": "정리/보관",
        "icon": "solar:box-archive-bold-duotone",
        "example": {"asset_ids": [1, 2], "target_user_id": 1},
    },
    "MEDIA_ISOLATE": {
        "label": "삭제 파일 숨김 검역·격리",
        "description": "소프트 삭제된 파일과 썸네일 세트에 .DEL_ 접두어를 부여하여 외부 접근으로부터 즉시 격리합니다.",
        "category": "보안/관제",
        "icon": "solar:shield-warning-bold-duotone",
        "example": {"file_path": "/app/uploads/PUBLIC/sample.jpg", "asset_id": 1},
    },
    "WEB_PUSH": {
        "label": "웹 푸시 알림 순차 발송",
        "description": "배차·휴무·공지·설문·게시판 등에서 발생한 Web Push를 큐에서 우선순위에 따라 순차 발송합니다.",
        "category": "알림/소통",
        "icon": "solar:bell-bing-bold-duotone",
        "example": {"mode": "users", "user_ids": [1], "title": "사내 알림", "body": "내용", "url": "/"},
    },
}

DEFAULT_CORE_SCHEDULES: List[Dict[str, Any]] = [
    {
        "task_type": "DYNAMIC_GROUP_REFRESH",
        "unique_key": "cron:dynamic_group_refresh",
        "label": "오늘 운행·휴무 기사 그룹 동기화",
        "enabled": True,
        "mode": "cron",
        "cron_expression": "0 7 * * *",
        "repeat_interval": None,
        "priority": 3,
        "payload": {},
        "tags": ["core", "dynamic_group", "cron"],
    },
    {
        "task_type": "SYSTEM_WATCHDOG_INSPECTION",
        "unique_key": "cron:system_watchdog_inspection",
        "label": "시스템 이상징후 자율 감시 (Watchdog)",
        "enabled": True,
        "mode": "interval",
        "cron_expression": None,
        "repeat_interval": 300,
        "priority": 2,
        "payload": {},
        "tags": ["core", "watchdog", "cron"],
    },
    {
        "task_type": "DATA_RETENTION_GC",
        "unique_key": "cron:data_retention_gc",
        "label": "전사 만료 이력·Redis 메모리 청소",
        "enabled": True,
        "mode": "cron",
        "cron_expression": "0 3 * * *",
        "repeat_interval": None,
        "priority": 8,
        "payload": {},
        "tags": ["core", "retention", "gc", "cron"],
    },
    {
        "task_type": "MEDIA_GC",
        "unique_key": "cron:media_gc",
        "label": "미디어 스토리지 가비지 컬렉션",
        "enabled": True,
        "mode": "cron",
        "cron_expression": "0 4 * * *",
        "repeat_interval": None,
        "priority": 8,
        "payload": {"indices": [1, 2, 3, 4, 5, 6]},
        "tags": ["core", "media", "gc", "cron"],
    },
    {
        "task_type": "CHECK_MINIAPP_ALARMS",
        "unique_key": "cron:check_miniapp_alarms",
        "label": "미니앱 리마인더 알람 감시·발송",
        "enabled": True,
        "mode": "interval",
        "cron_expression": None,
        "repeat_interval": 60,
        "priority": 1,
        "payload": {},
        "tags": ["core", "miniapp", "alarm", "cron"],
    },
    {
        "task_type": "DISPATCH_AUTO_ANNOUNCE",
        "unique_key": "cron:dispatch_auto_announce",
        "label": "명일 배차 자동 확정·고지 감시",
        "enabled": True,
        "mode": "interval",
        "cron_expression": None,
        "repeat_interval": 60,
        "priority": 2,
        "payload": {},
        "tags": ["core", "dispatch", "announce", "cron"],
    },
]

DEFAULT_CRON_PRESETS: List[Dict[str, str]] = [
    {"label": "매일 새벽 3시 (야간 청소)", "cron": "0 3 * * *", "desc": "이용자가 적은 새벽에 시스템 정리"},
    {"label": "매일 새벽 4시 (미디어 GC)", "cron": "0 4 * * *", "desc": "스토리지 미아/만료 파일 정리"},
    {"label": "매일 아침 7시 (출근 전 준비)", "cron": "0 7 * * *", "desc": "오늘 운행 기사님 단체방 준비"},
    {"label": "매 시간 정각마다", "cron": "0 * * * *", "desc": "1시간 주기 정기 상태 점검"},
    {"label": "10분마다 주기적 반복", "cron": "*/10 * * * *", "desc": "실시간에 준하는 고빈도 동기화"},
]

DEFAULT_TASK_SETTINGS: Dict[str, Any] = {
    "worker_enabled": True,
    "worker_poll_interval_sec": 2,
    "reclaim_check_interval_sec": 60,
    "bootstrap_heal_stuck_sec": 600,
    "default_priority": 5,
    "default_max_retries": 3,
    "default_timeout_sec": 300,
    "retry_backoff_base_sec": 10,
    "retry_backoff_max_sec": 300,
    "completed_retention_days": 30,
    "watchdog_fail_alert_enabled": True,
    "watchdog_fail_threshold": 3,
    "core_schedules": [dict(item) for item in DEFAULT_CORE_SCHEDULES],
    "ui_auto_refresh_default": True,
    "ui_auto_refresh_sec": 10,
    "ui_page_limit": 50,
    "cron_presets": [dict(item) for item in DEFAULT_CRON_PRESETS],
}
