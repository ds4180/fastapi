"""
============================================================================
[차량 배차 비즈니스 로직 파사드 (domain/v1/dispatch/dispatch_service.py)]
============================================================================
단일 책임 서비스 모듈을 통합·재노출(re-export)하는 오케스트레이터 파사드입니다.
- dispatch_settings_service : 전역 설정, 예고 공개 범위/접근 검증, KST 시각 유틸
- dispatch_resource_service : 차량/기사 리소스, Redis 캐시, 순환 로번, 기사 운행통계·상세
- dispatch_announce_service : 날짜별 공개 상태 머신(SSOT), 자동/수동 고지 및 푸시 알림
"""

from __future__ import annotations

from typing import Any, Dict

from sqlalchemy.orm import Session

from domain.v1.dispatch.dispatch_settings_service import (
    DEFAULT_DISPATCH_SETTINGS,
    DEFAULT_DRIVER_ASSIGN_COLORS,
    DEFAULT_ROUTE_FLEET_RULES,
    DISPATCH_SETTINGS_KEY,
    KST,
    _clamp_int,
    _normalize_assign_colors,
    _normalize_hex_color,
    _normalize_hhmm,
    _normalize_night_route_rules,
    _now_kst,
    compute_preview_window,
    get_dispatch_settings,
    save_dispatch_settings,
    verify_custom_preview_access,
)
from domain.v1.dispatch.dispatch_resource_service import (
    DISPATCH_STATS_CACHE_PREFIX,
    DISPATCH_STATS_CACHE_TTL,
    DISPATCH_TIMETABLE_ROTATION_CACHE_KEY,
    DISPATCH_TIMETABLE_ROTATION_TTL,
    _calc_night_minutes,
    _calc_overlap_minutes,
    _parse_hhmm_to_min,
    build_driver_work_stats,
    build_timetable_rotation_resolver,
    get_dispatch_resources,
    get_driver_dispatch_detail,
    invalidate_driver_work_stats_cache,
    invalidate_timetable_rotation_cache,
    redis_client,
    resolve_route_fleet,
)
from domain.v1.dispatch.dispatch_announce_service import (
    DISPATCH_AUTO_ANNOUNCE_STATE_KEY,
    DISPATCH_PUBLISHED_DATES_KEY,
    _check_and_run_auto_announce_impl,
    announce_tomorrow_dispatch,
    filter_custom_dispatch_rows,
    get_dispatch_date_state,
    get_published_dates_map,
    is_date_published,
    set_date_published,
)


def check_and_run_auto_announce(db: Session) -> Dict[str, Any]:
    """
    1분 주기 크론에서 호출되어 설정된 자동 고지 시각(D-1 xx:yy)에 명일 배차를 최초 1회 자동 공개합니다.
    - 이미 공개 중(published=True)이거나 공개 취소 이력이 있는(was_published=True) 날짜는
      자동 재공개하지 않으며, 반드시 관리자가 수동 [재공개] 버튼으로만 처리합니다.
    - 전 노선 확정 완료(confirmed=True) 상태일 때만 실행됩니다.
    """
    return _check_and_run_auto_announce_impl(
        db,
        get_settings_fn=get_dispatch_settings,
        now_fn=_now_kst,
        get_date_state_fn=get_dispatch_date_state,
        announce_fn=announce_tomorrow_dispatch,
    )


__all__ = [
    # Settings & preview policy
    "KST",
    "_now_kst",
    "DISPATCH_SETTINGS_KEY",
    "DEFAULT_ROUTE_FLEET_RULES",
    "DEFAULT_DRIVER_ASSIGN_COLORS",
    "DEFAULT_DISPATCH_SETTINGS",
    "_normalize_hhmm",
    "_clamp_int",
    "_normalize_hex_color",
    "_normalize_assign_colors",
    "_normalize_night_route_rules",
    "get_dispatch_settings",
    "save_dispatch_settings",
    "compute_preview_window",
    "verify_custom_preview_access",
    # Resources, cache, rotation & driver stats
    "redis_client",
    "DISPATCH_STATS_CACHE_PREFIX",
    "DISPATCH_STATS_CACHE_TTL",
    "DISPATCH_TIMETABLE_ROTATION_CACHE_KEY",
    "DISPATCH_TIMETABLE_ROTATION_TTL",
    "invalidate_driver_work_stats_cache",
    "invalidate_timetable_rotation_cache",
    "resolve_route_fleet",
    "get_dispatch_resources",
    "_parse_hhmm_to_min",
    "_calc_overlap_minutes",
    "_calc_night_minutes",
    "build_timetable_rotation_resolver",
    "build_driver_work_stats",
    "get_driver_dispatch_detail",
    # Publish state machine & announce/push
    "DISPATCH_AUTO_ANNOUNCE_STATE_KEY",
    "DISPATCH_PUBLISHED_DATES_KEY",
    "get_published_dates_map",
    "is_date_published",
    "get_dispatch_date_state",
    "set_date_published",
    "filter_custom_dispatch_rows",
    "announce_tomorrow_dispatch",
    "check_and_run_auto_announce",
]
