"""drop legacy post_read and post_reaction tables after unified ledger cutover

Revision ID: a9e2c4f61b83
Revises: f1c4d8a7b392
Create Date: 2026-12-06 09:22:00.000000

- 최종 안전 동기화(잔여 post_reaction / post_read 레코드 → post_service_entry 무손실 백필)
- 사용 해제된 레거시 테이블 `post_read`, `post_reaction` 물리적 삭제(DROP TABLE)
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a9e2c4f61b83"
down_revision: Union[str, Sequence[str], None] = "f1c4d8a7b392"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    # 1) 최종 잔여 데이터 안전 이관 (마이그레이션~전환 사이 유입분 무손실 보존)
    if inspector.has_table("post_reaction") and inspector.has_table("post_service_entry"):
        op.execute(
            sa.text(
                """
                INSERT INTO post_service_entry (
                    host_type, host_key, post_id, service_id, user_id,
                    value_str, created_at, updated_at
                )
                SELECT
                    'post', CAST(pr.post_id AS VARCHAR), pr.post_id, 'reaction', pr.user_id,
                    pr.reaction_type, NOW(), NOW()
                FROM post_reaction pr
                INNER JOIN post p ON p.id = pr.post_id
                INNER JOIN users u ON u.id = pr.user_id
                ON CONFLICT (host_type, host_key, service_id, user_id) DO NOTHING
                """
            )
        )

    if inspector.has_table("post_read") and inspector.has_table("post_service_entry"):
        op.execute(
            sa.text(
                """
                INSERT INTO post_service_entry (
                    host_type, host_key, post_id, service_id, user_id,
                    value_str, value_num, payload_json, created_at, updated_at
                )
                SELECT
                    'post',
                    CAST(r.post_id AS VARCHAR),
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
                ON CONFLICT (host_type, host_key, service_id, user_id) DO NOTHING
                """
            )
        )

    # 2) 레거시 테이블 물리적 삭제
    if inspector.has_table("post_read"):
        op.drop_table("post_read")
    if inspector.has_table("post_reaction"):
        op.drop_table("post_reaction")


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not inspector.has_table("post_reaction"):
        op.create_table(
            "post_reaction",
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), primary_key=True),
            sa.Column("post_id", sa.Integer(), sa.ForeignKey("post.id"), primary_key=True),
            sa.Column("reaction_type", sa.String(), nullable=False),
        )

    if not inspector.has_table("post_read"):
        op.create_table(
            "post_read",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("post_id", sa.Integer(), sa.ForeignKey("post.id"), nullable=False),
            sa.Column("first_read_at", sa.DateTime(), nullable=True),
            sa.Column("last_read_at", sa.DateTime(), nullable=True),
            sa.Column("read_count", sa.Integer(), nullable=True),
            sa.Column("device_category", sa.String(), nullable=True),
            sa.UniqueConstraint("user_id", "post_id", name="uq_user_post_read"),
        )
