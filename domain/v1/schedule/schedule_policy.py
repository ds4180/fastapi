"""
============================================================================
[일정 관리 권한·가시성 정책 모듈 (domain/v1/schedule/schedule_policy.py)]
============================================================================
💡 역할 (SSOT):
- 일정 카테고리별 최소 조회(read)·작성(write) 랭크 및 스코프(scope) 매핑을 단일 진실 원천으로 관리합니다.
- 서비스 계층에서 하드코딩된 등급 분기(예: `rank >= 2`, `is_tier2`)를 제거하고,
  모든 조회/등록/수정/삭제 권한 검증을 이 모듈의 순수 정책 함수로 일원화합니다.

📌 등급별 조회/작성 기준:
- HOLIDAY    (공휴일)     : 조회 Lv.0+ / 작성·관리 Lv.3+
- PERSONAL   (개인 일정)  : 조회 Lv.1+ (본인) / 작성 Lv.1+
- ATTENDANCE (근태 기록)  : 조회 Lv.1+ (본인) / 작성 Lv.1+
- GLOBAL     (전사 공지)  : 조회 Lv.1+ / 작성·관리 Lv.3+
- OFFICE     (사무실 일정): 조회 Lv.3+ / 작성·관리 Lv.3+
"""

from dataclasses import dataclass
from typing import Any, Dict, List
from fastapi import HTTPException


@dataclass(frozen=True)
class ScheduleCategoryRule:
    """일정 카테고리별 권한 및 공개 범위 규칙"""
    category: str
    scope: str          # PERSONAL | OFFICE | GLOBAL
    min_read_rank: int  # 조회 가능 최소 랭크
    min_write_rank: int # 등록/수정/삭제 가능 최소 랭크
    owner_only: bool    # 본인 소유 일정만 조회 가능한지 여부


# 단일 진실 원천(SSOT) 카테고리 정책 테이블
SCHEDULE_CATEGORY_RULES: Dict[str, ScheduleCategoryRule] = {
    "HOLIDAY": ScheduleCategoryRule(
        category="HOLIDAY",
        scope="GLOBAL",
        min_read_rank=0,
        min_write_rank=3,
        owner_only=False,
    ),
    "PERSONAL": ScheduleCategoryRule(
        category="PERSONAL",
        scope="PERSONAL",
        min_read_rank=1,
        min_write_rank=1,
        owner_only=True,
    ),
    "ATTENDANCE": ScheduleCategoryRule(
        category="ATTENDANCE",
        scope="PERSONAL",
        min_read_rank=1,
        min_write_rank=1,
        owner_only=True,
    ),
    "GLOBAL": ScheduleCategoryRule(
        category="GLOBAL",
        scope="GLOBAL",
        min_read_rank=1,
        min_write_rank=3,
        owner_only=False,
    ),
    "OFFICE": ScheduleCategoryRule(
        category="OFFICE",
        scope="OFFICE",
        min_read_rank=3,
        min_write_rank=3,
        owner_only=False,
    ),
}

# 기준 랭크 상수 (외부 참조 및 정책 일관성 유지용)
MIN_PERSONAL_RANK = 1  # 개인 일정 · 근태 기록 · 전사 공지 · 본인 결근계
MIN_OFFICE_RANK = 3    # 사무실 일정 · 사무실 직원 결근계 · 공용 일정 관리


def normalize_category(category: str | None) -> str:
    """카테고리 문자열을 대문자 표준값으로 정규화합니다."""
    return (category or "PERSONAL").strip().upper()


def get_category_rule(category: str | None) -> ScheduleCategoryRule:
    """카테고리에 해당하는 정책 규칙을 반환합니다 (미정의 카테고리는 PERSONAL 폴백)."""
    norm = normalize_category(category)
    return SCHEDULE_CATEGORY_RULES.get(norm, SCHEDULE_CATEGORY_RULES["PERSONAL"])


def derive_scope(category: str | None) -> str:
    """카테고리로부터 저장 스코프(PERSONAL / OFFICE / GLOBAL)를 도출합니다."""
    return get_category_rule(category).scope


def get_readable_shared_categories(rank: int) -> List[str]:
    """해당 랭크가 조회 가능한 공용(비소유자) 카테고리 목록을 반환합니다."""
    return [
        rule.category
        for rule in SCHEDULE_CATEGORY_RULES.values()
        if not rule.owner_only and rank >= rule.min_read_rank
    ]


def get_readable_personal_categories(rank: int) -> List[str]:
    """해당 랭크가 조회 가능한 본인 전용 카테고리 목록을 반환합니다."""
    return [
        rule.category
        for rule in SCHEDULE_CATEGORY_RULES.values()
        if rule.owner_only and rank >= rule.min_read_rank
    ]


def get_writable_categories(rank: int) -> List[str]:
    """해당 랭크가 생성/변경할 수 있는 카테고리 목록을 반환합니다."""
    return [
        rule.category
        for rule in SCHEDULE_CATEGORY_RULES.values()
        if rank >= rule.min_write_rank
    ]


def build_schedule_permissions(rank: int) -> Dict[str, Any]:
    """프론트엔드 UI 및 서비스 계층에서 공통 사용할 권한 스냅샷을 생성합니다."""
    can_view_personal = rank >= MIN_PERSONAL_RANK
    can_view_global = rank >= SCHEDULE_CATEGORY_RULES["GLOBAL"].min_read_rank
    can_view_office = rank >= MIN_OFFICE_RANK
    can_manage_office = rank >= MIN_OFFICE_RANK

    readable_categories = [
        rule.category
        for rule in SCHEDULE_CATEGORY_RULES.values()
        if rank >= rule.min_read_rank
    ]
    writable_categories = get_writable_categories(rank)

    return {
        "can_view_personal": can_view_personal,
        "can_view_global": can_view_global,
        "can_view_office": can_view_office,
        "can_manage_office": can_manage_office,
        "can_view_my_dayoffs": can_view_personal,
        "can_view_office_dayoffs": can_view_office,
        "can_use_background_mode": can_manage_office,
        "readable_categories": readable_categories,
        "writable_categories": writable_categories,
    }


def assert_can_create_category(rank: int, category: str) -> None:
    """일정 생성 또는 카테고리 변경 시 등급 권한을 검증합니다."""
    rule = get_category_rule(category)
    if rank < rule.min_write_rank:
        raise HTTPException(
            status_code=403,
            detail=f"해당 일정 유형({rule.category}) 등록·변경은 Lv.{rule.min_write_rank} 이상 권한이 필요합니다.",
        )


def assert_can_modify_schedule(rank: int, user_id: int, schedule_obj: Any) -> None:
    """기존 일정 수정·삭제 시 소유자 또는 공용 일정 관리 권한을 검증합니다."""
    rule = get_category_rule(getattr(schedule_obj, "category", None))

    # 1) 본인 소유 일정이라도 해당 카테고리 최소 작성 랭크를 충족해야 수정·삭제 가능
    if schedule_obj.user_id == user_id:
        if rank < rule.min_write_rank:
            raise HTTPException(
                status_code=403,
                detail=f"해당 일정 유형({rule.category}) 수정·삭제는 Lv.{rule.min_write_rank} 이상 권한이 필요합니다.",
            )
        return

    # 2) 타인이 작성한 공용 일정(OFFICE/GLOBAL/HOLIDAY)은 해당 카테고리 관리 권한자(Lv.3+)만 수정·삭제 가능
    if not rule.owner_only and rank >= rule.min_write_rank:
        return

    raise HTTPException(status_code=403, detail="해당 일정을 수정·삭제할 권한이 없습니다.")
