"""add options JSONB column to page table

Revision ID: c8d9e2f3a410
Revises: b4c8e1d92f71
Create Date: 2026-12-07 11:50:00.000000

- page 테이블에 푸터 연결(footer_slug) 및 커스텀 JSONB 속성 저장용 options 컬럼 추가
- 이미 컬럼이 존재하는 환경(로컬 등)에서도 안전하게 통과하도록 idempotent 처리
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "c8d9e2f3a410"
down_revision: Union[str, Sequence[str], None] = "b4c8e1d92f71"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("page"):
        return

    cols = {c["name"] for c in inspector.get_columns("page")}
    if "options" not in cols:
        if bind.dialect.name == "postgresql":
            op.add_column(
                "page",
                sa.Column(
                    "options",
                    postgresql.JSONB(astext_type=sa.Text()),
                    nullable=False,
                    server_default=sa.text("'{}'::jsonb"),
                ),
            )
        else:
            op.add_column(
                "page",
                sa.Column(
                    "options",
                    sa.JSON(),
                    nullable=False,
                    server_default=sa.text("'{}'"),
                ),
            )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("page"):
        return
    cols = {c["name"] for c in inspector.get_columns("page")}
    if "options" in cols:
        op.drop_column("page", "options")
