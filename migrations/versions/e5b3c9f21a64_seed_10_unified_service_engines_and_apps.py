"""seed 10 unified service engines and service apps

Revision ID: e5b3c9f21a64
Revises: d4a2b7e19c53
Create Date: 2026-12-05 21:42:00.000000

- 통합 원장(post_service_entry) 기반 10종 서비스 엔진(ServiceEngine) 및 기본 서비스 앱(ServiceApp) 시드
- signature, attendance, vote, approval, rating, checklist, bookmark, subscribe, share, report
"""
from typing import Sequence, Union
import json

from alembic import op
import sqlalchemy as sa


revision: str = "e5b3c9f21a64"
down_revision: Union[str, Sequence[str], None] = "d4a2b7e19c53"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


ENGINES = [
    ("basic_signature_v1", "signature", "1.0.0", "SignatureEngine", {"title": "전자 서명 확인", "require_biometric": False}, "전자 서명 (일반/지문)"),
    ("basic_attendance_v1", "attendance", "1.0.0", "AttendanceEngine", {"title": "신청 · 참석 여부", "max_capacity": 0}, "참석 · 신청 여부"),
    ("basic_vote_v1", "vote", "1.0.0", "VoteEngine", {"title": "간편 투표", "options": ["찬성", "반대", "보류"], "multiple": False}, "간편 투표"),
    ("basic_approval_v1", "approval", "1.0.0", "ApprovalEngine", {"title": "승인 · 결재"}, "승인 · 결재"),
    ("basic_rating_v1", "rating", "1.0.0", "RatingEngine", {"title": "별점 · 평가"}, "별점 · 평가"),
    ("basic_checklist_v1", "checklist", "1.0.0", "ChecklistServiceEngine", {"title": "게시글 체크리스트", "items": ["내용 전체 확인 완료", "관련 첨부파일 검토 완료", "후속 조치 사항 숙지 완료"]}, "게시글 체크리스트"),
    ("basic_bookmark_v1", "bookmark", "1.0.0", "BookmarkEngine", {"label": "북마크"}, "북마크 · 스크랩"),
    ("basic_subscribe_v1", "subscribe", "1.0.0", "SubscribeEngine", {"label": "알림 구독"}, "알림 구독"),
    ("basic_share_v1", "share", "1.0.0", "ShareEngine", {"label": "공유하기"}, "공유하기"),
    ("basic_report_v1", "report", "1.0.0", "ReportEngine", {"label": "신고"}, "게시글 신고"),
]


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("service_engine") or not inspector.has_table("service_app"):
        return

    for eng_id, reg_id, ver, plugin, default_cfg, app_name in ENGINES:
        # 1) ServiceEngine idempotent upsert
        exists_eng = bind.execute(
            sa.text("SELECT 1 FROM service_engine WHERE id = :id"),
            {"id": eng_id},
        ).fetchone()
        if not exists_eng:
            bind.execute(
                sa.text(
                    """
                    INSERT INTO service_engine (id, registry_id, version, frontend_plugin, config_schema, is_active, created_at)
                    VALUES (:id, :reg_id, :ver, :plugin, CAST(:schema AS json), true, NOW())
                    """
                ),
                {
                    "id": eng_id,
                    "reg_id": reg_id,
                    "ver": ver,
                    "plugin": plugin,
                    "schema": json.dumps(default_cfg, ensure_ascii=False),
                },
            )

        # 2) ServiceApp idempotent insert (engine_id 기준 중복 방지)
        exists_app = bind.execute(
            sa.text("SELECT 1 FROM service_app WHERE engine_id = :eng_id"),
            {"eng_id": eng_id},
        ).fetchone()
        if not exists_app:
            bind.execute(
                sa.text(
                    """
                    INSERT INTO service_app (name, engine_id, config, is_active, created_at)
                    VALUES (:name, :eng_id, CAST(:cfg AS json), true, NOW())
                    """
                ),
                {
                    "name": app_name,
                    "eng_id": eng_id,
                    "cfg": json.dumps(default_cfg, ensure_ascii=False),
                },
            )


def downgrade() -> None:
    bind = op.get_bind()
    eng_ids = [e[0] for e in ENGINES]
    for eid in eng_ids:
        bind.execute(sa.text("DELETE FROM service_app WHERE engine_id = :eid"), {"eid": eid})
        bind.execute(sa.text("DELETE FROM service_engine WHERE id = :eid"), {"eid": eid})
