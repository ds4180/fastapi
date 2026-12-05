"""add post_service_entry unified table and migrate reaction/read_receipt data

Revision ID: d4a2b7e19c53
Revises: c3f1a8d92e41
Create Date: 2026-12-05 21:22:00.000000

- 공용 서비스 앱 통합 원장 테이블 `post_service_entry` 생성
- 기존 `post_reaction` -> `post_service_entry(service_id='reaction')` 무손실 데이터 복사
- 기존 `post_read` -> `post_service_entry(service_id='read_receipt')` 무손실 데이터 복사
- 기존 `post_reaction`, `post_read` 테이블은 삭제하지 않고 그대로 보존합니다.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d4a2b7e19c53"
down_revision: Union[str, Sequence[str], None] = "c3f1a8d92e41"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not inspector.has_table("post_service_entry"):
        op.create_table(
            "post_service_entry",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("post_id", sa.Integer(), sa.ForeignKey("post.id", ondelete="CASCADE"), nullable=False),
            sa.Column("service_id", sa.String(length=40), nullable=False),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("value_str", sa.String(length=120), nullable=True),
            sa.Column("value_num", sa.Integer(), nullable=True),
            sa.Column("payload_json", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("post_id", "service_id", "user_id", name="uq_post_service_user"),
        )
        op.create_index("ix_post_service_entry_id", "post_service_entry", ["id"])
        op.create_index("ix_post_service_entry_post_id", "post_service_entry", ["post_id"])
        op.create_index("ix_post_service_entry_service_id", "post_service_entry", ["service_id"])
        op.create_index("ix_post_service_entry_user_id", "post_service_entry", ["user_id"])
        op.create_index("ix_post_service_lookup", "post_service_entry", ["post_id", "service_id"])

    # 1) 기존 post_reaction 데이터 복사 (원본 테이블 유지)
    if inspector.has_table("post_reaction"):
        op.execute(
            sa.text(
                """
                INSERT INTO post_service_entry (post_id, service_id, user_id, value_str, created_at, updated_at)
                SELECT pr.post_id, 'reaction', pr.user_id, pr.reaction_type, NOW(), NOW()
                FROM post_reaction pr
                INNER JOIN post p ON p.id = pr.post_id
                INNER JOIN users u ON u.id = pr.user_id
                ON CONFLICT (post_id, service_id, user_id) DO NOTHING
                """
            )
        )

    # 2) 기존 post_read 데이터 복사 (원본 테이블 유지)
    if inspector.has_table("post_read"):
        op.execute(
            sa.text(
                """
                INSERT INTO post_service_entry (post_id, service_id, user_id, value_str, value_num, payload_json, created_at, updated_at)
                SELECT
                    r.post_id,
                    'read_receipt',
                    r.user_id,
                    'READ',
                    COALESCE(r.read_count, 1),
                    json_build_object(
                        'first_read_at', to_char(COALESCE(r.first_read_at, NOW()), 'YYYY-MM-DD"T"HH24:MI:SS'),
                        'last_read_at', to_char(COALESCE(r.last_read_at, r.first_read_at, NOW()), 'YYYY-MM-DD"T"HH24:MI:SS'),
                        'device_category', r.device_category
                    ),
                    COALESCE(r.first_read_at, NOW()),
                    COALESCE(r.last_read_at, r.first_read_at, NOW())
                FROM post_read r
                INNER JOIN post p ON p.id = r.post_id
                INNER JOIN users u ON u.id = r.user_id
                ON CONFLICT (post_id, service_id, user_id) DO NOTHING
                """
            )
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("post_service_entry"):
        op.drop_table("post_service_entry")
