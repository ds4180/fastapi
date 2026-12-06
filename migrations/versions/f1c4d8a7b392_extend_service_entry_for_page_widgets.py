"""extend post_service_entry for polymorphic page widgets and backfill from audit_logs

Revision ID: f1c4d8a7b392
Revises: e5b3c9f21a64
Create Date: 2026-12-06 09:05:00.000000

- `post_service_entry` 테이블을 게시판(`host_type='post'`) + CMS 페이지 위젯(`host_type='page'`)
  통합 원장으로 확장 (`host_type`, `host_key`, `page_slug`, `post_id` nullable)
- 기존 `audit_logs`에 저장되었던 페이지 위젯(confirm, approval, reaction, attendance, vote,
  rating, bookmark, subscribe, share, report) 최신 상태를 무손실 이관
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f1c4d8a7b392"
down_revision: Union[str, Sequence[str], None] = "e5b3c9f21a64"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("post_service_entry"):
        return

    cols = {c["name"] for c in inspector.get_columns("post_service_entry")}
    if "host_type" not in cols:
        op.add_column(
            "post_service_entry",
            sa.Column("host_type", sa.String(length=20), nullable=False, server_default="post"),
        )
    if "host_key" not in cols:
        op.add_column(
            "post_service_entry",
            sa.Column("host_key", sa.String(length=160), nullable=False, server_default=""),
        )
    if "page_slug" not in cols:
        op.add_column(
            "post_service_entry",
            sa.Column("page_slug", sa.String(length=160), nullable=True),
        )

    # post_id nullable 전환
    op.alter_column("post_service_entry", "post_id", existing_type=sa.Integer(), nullable=True)

    # 기존 post 레코드의 host_key 백필
    op.execute(
        sa.text(
            """
            UPDATE post_service_entry
            SET host_type = 'post',
                host_key = CAST(post_id AS VARCHAR)
            WHERE post_id IS NOT NULL AND (host_key IS NULL OR host_key = '')
            """
        )
    )

    # 기존 유니크 제약 교체
    uqs = {u["name"] for u in inspector.get_unique_constraints("post_service_entry")}
    if "uq_post_service_user" in uqs:
        op.drop_constraint("uq_post_service_user", "post_service_entry", type_="unique")
    if "uq_service_entry_host_user" not in uqs:
        op.create_unique_constraint(
            "uq_service_entry_host_user",
            "post_service_entry",
            ["host_type", "host_key", "service_id", "user_id"],
        )

    idxs = {i["name"] for i in inspector.get_indexes("post_service_entry")}
    if "ix_post_service_entry_host_type" not in idxs:
        op.create_index("ix_post_service_entry_host_type", "post_service_entry", ["host_type"])
    if "ix_post_service_entry_host_key" not in idxs:
        op.create_index("ix_post_service_entry_host_key", "post_service_entry", ["host_key"])
    if "ix_post_service_entry_page_slug" not in idxs:
        op.create_index("ix_post_service_entry_page_slug", "post_service_entry", ["page_slug"])
    if "ix_service_entry_host_lookup" not in idxs:
        op.create_index(
            "ix_service_entry_host_lookup",
            "post_service_entry",
            ["host_type", "host_key", "service_id"],
        )

    # 기존 AuditLog에 기록된 페이지 위젯 최신 상태 무손실 백필 (cleared=true 제외)
    if inspector.has_table("audit_logs"):
        # 1) PAGE_READ_CONFIRM -> service_id='confirm'
        op.execute(
            sa.text(
                """
                INSERT INTO post_service_entry (
                    host_type, host_key, post_id, service_id, user_id,
                    value_str, value_num, payload_json, created_at, updated_at
                )
                SELECT
                    'page',
                    sub.resource_id,
                    NULL,
                    'confirm',
                    sub.user_id,
                    CASE WHEN COALESCE(sub.metadata->>'method', 'button') = 'biometric'
                         THEN 'BIOMETRIC' ELSE 'CONFIRMED' END,
                    NULL,
                    sub.metadata,
                    sub.created_at,
                    sub.created_at
                FROM (
                    SELECT DISTINCT ON (resource_id, user_id)
                        resource_id, user_id, metadata, created_at
                    FROM audit_logs
                    WHERE app_id = 'page'
                      AND action = 'PAGE_READ_CONFIRM'
                      AND user_id IS NOT NULL
                      AND resource_id IS NOT NULL
                    ORDER BY resource_id, user_id, created_at DESC
                ) sub
                INNER JOIN users u ON u.id = sub.user_id
                ON CONFLICT (host_type, host_key, service_id, user_id) DO NOTHING
                """
            )
        )

        # 2) PAGE_APPROVAL -> service_id='approval'
        op.execute(
            sa.text(
                """
                INSERT INTO post_service_entry (
                    host_type, host_key, post_id, service_id, user_id,
                    value_str, value_num, payload_json, created_at, updated_at
                )
                SELECT
                    'page',
                    sub.resource_id,
                    NULL,
                    'approval',
                    sub.user_id,
                    UPPER(COALESCE(sub.metadata->>'status', 'PENDING')),
                    NULL,
                    sub.metadata,
                    sub.created_at,
                    sub.created_at
                FROM (
                    SELECT DISTINCT ON (resource_id, user_id)
                        resource_id, user_id, metadata, created_at
                    FROM audit_logs
                    WHERE app_id = 'page'
                      AND action = 'PAGE_APPROVAL'
                      AND user_id IS NOT NULL
                      AND resource_id IS NOT NULL
                    ORDER BY resource_id, user_id, created_at DESC
                ) sub
                INNER JOIN users u ON u.id = sub.user_id
                ON CONFLICT (host_type, host_key, service_id, user_id) DO NOTHING
                """
            )
        )

        # 3) PAGE_WIDGET_* -> service_id = lower(suffix)
        op.execute(
            sa.text(
                """
                INSERT INTO post_service_entry (
                    host_type, host_key, post_id, service_id, user_id,
                    value_str, value_num, payload_json, created_at, updated_at
                )
                SELECT
                    'page',
                    sub.resource_id,
                    NULL,
                    LOWER(REPLACE(sub.action, 'PAGE_WIDGET_', '')),
                    sub.user_id,
                    sub.metadata->>'value_str',
                    CASE
                        WHEN (sub.metadata->>'value_num') ~ '^-?[0-9]+$'
                        THEN CAST(sub.metadata->>'value_num' AS INTEGER)
                        ELSE NULL
                    END,
                    COALESCE(sub.metadata->'payload', '{}'::jsonb),
                    sub.created_at,
                    sub.created_at
                FROM (
                    SELECT DISTINCT ON (action, resource_id, user_id)
                        action, resource_id, user_id, metadata, created_at
                    FROM audit_logs
                    WHERE app_id = 'page'
                      AND action LIKE 'PAGE_WIDGET_%'
                      AND user_id IS NOT NULL
                      AND resource_id IS NOT NULL
                    ORDER BY action, resource_id, user_id, created_at DESC
                ) sub
                INNER JOIN users u ON u.id = sub.user_id
                WHERE COALESCE(sub.metadata->>'cleared', 'false') <> 'true'
                ON CONFLICT (host_type, host_key, service_id, user_id) DO NOTHING
                """
            )
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("post_service_entry"):
        return

    op.execute(sa.text("DELETE FROM post_service_entry WHERE host_type = 'page' OR post_id IS NULL"))
    uqs = {u["name"] for u in inspector.get_unique_constraints("post_service_entry")}
    if "uq_service_entry_host_user" in uqs:
        op.drop_constraint("uq_service_entry_host_user", "post_service_entry", type_="unique")
    if "uq_post_service_user" not in uqs:
        op.create_unique_constraint(
            "uq_post_service_user",
            "post_service_entry",
            ["post_id", "service_id", "user_id"],
        )
    op.alter_column("post_service_entry", "post_id", existing_type=sa.Integer(), nullable=False)
    idxs = {i["name"] for i in inspector.get_indexes("post_service_entry")}
    for idx_name in (
        "ix_service_entry_host_lookup",
        "ix_post_service_entry_page_slug",
        "ix_post_service_entry_host_key",
        "ix_post_service_entry_host_type",
    ):
        if idx_name in idxs:
            op.drop_index(idx_name, table_name="post_service_entry")
    cols = {c["name"] for c in inspector.get_columns("post_service_entry")}
    for col_name in ("page_slug", "host_key", "host_type"):
        if col_name in cols:
            op.drop_column("post_service_entry", col_name)
