"""seed emoji reaction service engine and service app

Revision ID: b4c8e1d92f71
Revises: a9e2c4f61b83
Create Date: 2026-12-06 10:50:00.000000

- 반응 레지스트리(reaction) 메타데이터를 '반응 · 표정짓기'로 정비
- 기존 'basic_reaction_v1' / '좋아요싫어요' 앱은 mode='basic'으로 명시 분리
- 네이버 밴드형 8종 이모지 'emoji_reaction_v1' 엔진 및 '표정짓기 (8종 이모지)' 서비스 앱 등록
"""
from typing import Sequence, Union
import json

from alembic import op
import sqlalchemy as sa


revision: str = "b4c8e1d92f71"
down_revision: Union[str, Sequence[str], None] = "a9e2c4f61b83"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


BASIC_SCHEMA = {"mode": "basic", "show_dislike": True}
EMOJI_SCHEMA = {"mode": "emoji", "show_dislike": True}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if (
        not inspector.has_table("service_registry")
        or not inspector.has_table("service_engine")
        or not inspector.has_table("service_app")
    ):
        return

    # 1) ServiceRegistry('reaction') 보장 및 명칭/설명 정비
    reg_exists = bind.execute(
        sa.text("SELECT 1 FROM service_registry WHERE id = 'reaction'")
    ).fetchone()
    if reg_exists:
        bind.execute(
            sa.text(
                """
                UPDATE service_registry
                SET name = :name, description = :desc
                WHERE id = 'reaction'
                """
            ),
            {
                "name": "반응 · 표정짓기",
                "desc": "좋아요/싫어요 및 네이버 밴드형 8종 표정짓기(이모지 리액션)",
            },
        )
    else:
        bind.execute(
            sa.text(
                """
                INSERT INTO service_registry (id, name, description, created_at)
                VALUES ('reaction', :name, :desc, NOW())
                """
            ),
            {
                "name": "반응 · 표정짓기",
                "desc": "좋아요/싫어요 및 네이버 밴드형 8종 표정짓기(이모지 리액션)",
            },
        )

    # 2) 기존 basic_reaction_v1 엔진 스키마 및 기본 앱 config에 mode='basic' 명시 (기존 권한 등 키 보존)
    bind.execute(
        sa.text(
            """
            UPDATE service_engine
            SET config_schema = CAST(:schema AS json)
            WHERE id = 'basic_reaction_v1'
            """
        ),
        {"schema": json.dumps(BASIC_SCHEMA, ensure_ascii=False)},
    )

    basic_apps = bind.execute(
        sa.text("SELECT id, config FROM service_app WHERE engine_id = 'basic_reaction_v1'")
    ).fetchall()
    for app_id, raw_cfg in basic_apps:
        cfg = dict(raw_cfg) if isinstance(raw_cfg, dict) else {}
        if "mode" not in cfg:
            cfg["mode"] = "basic"
            cfg.setdefault("show_dislike", True)
            bind.execute(
                sa.text("UPDATE service_app SET config = CAST(:cfg AS json) WHERE id = :id"),
                {"id": app_id, "cfg": json.dumps(cfg, ensure_ascii=False)},
            )

    # 3) 신규 emoji_reaction_v1 서비스 엔진 등록 (멱등)
    exists_eng = bind.execute(
        sa.text("SELECT 1 FROM service_engine WHERE id = 'emoji_reaction_v1'")
    ).fetchone()
    if not exists_eng:
        bind.execute(
            sa.text(
                """
                INSERT INTO service_engine (id, registry_id, version, frontend_plugin, config_schema, is_active, created_at)
                VALUES ('emoji_reaction_v1', 'reaction', '1.0.0', 'ReactionEngine', CAST(:schema AS json), true, NOW())
                """
            ),
            {"schema": json.dumps(EMOJI_SCHEMA, ensure_ascii=False)},
        )

    # 4) 신규 '표정짓기 (8종 이모지)' 서비스 앱 등록 (멱등)
    exists_app = bind.execute(
        sa.text("SELECT 1 FROM service_app WHERE engine_id = 'emoji_reaction_v1'")
    ).fetchone()
    if not exists_app:
        bind.execute(
            sa.text(
                """
                INSERT INTO service_app (name, engine_id, config, is_active, created_at)
                VALUES (:name, 'emoji_reaction_v1', CAST(:cfg AS json), true, NOW())
                """
            ),
            {
                "name": "표정짓기 (8종 이모지)",
                "cfg": json.dumps(EMOJI_SCHEMA, ensure_ascii=False),
            },
        )


def downgrade() -> None:
    bind = op.get_bind()
    bind.execute(sa.text("DELETE FROM service_app WHERE engine_id = 'emoji_reaction_v1'"))
    bind.execute(sa.text("DELETE FROM service_engine WHERE id = 'emoji_reaction_v1'"))
    bind.execute(
        sa.text(
            """
            UPDATE service_registry
            SET name = '반응 (좋아요/싫어요)', description = '추천, 비추천 및 이모지 리액션 기능'
            WHERE id = 'reaction'
            """
        )
    )
