"""Add alert_channels and alert_deliveries tables for outbound webhook notifications.

Revision ID: 0019_alert_webhooks
Revises: 0018_trailing_stop_indexes
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0019_alert_webhooks"
down_revision = "0018_trailing_stop_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "alert_channels" not in tables:
        op.create_table(
            "alert_channels",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("auth_users.id", ondelete="CASCADE"),
                nullable=False,
                server_default="1",
            ),
            sa.Column("name", sa.String(80), nullable=False),
            sa.Column("channel_type", sa.String(24), nullable=False, server_default="custom"),
            sa.Column("webhook_url_encrypted", sa.Text(), nullable=False),
            sa.Column("url_preview", sa.String(160), nullable=False),
            sa.Column("bearer_token_encrypted", sa.Text(), nullable=True),
            sa.Column("has_bearer_token", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("severity_filter", sa.String(16), nullable=False, server_default="critical"),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("cooldown_seconds", sa.Integer(), nullable=False, server_default="300"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index("ix_alert_channels_user_id", "alert_channels", ["user_id"])

    if "alert_deliveries" not in tables:
        op.create_table(
            "alert_deliveries",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("auth_users.id", ondelete="CASCADE"),
                nullable=False,
                server_default="1",
            ),
            sa.Column(
                "channel_id",
                sa.String(36),
                sa.ForeignKey("alert_channels.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("channel_name", sa.String(80), nullable=False, server_default=""),
            sa.Column("channel_type", sa.String(24), nullable=False, server_default="custom"),
            sa.Column("event_category", sa.String(40), nullable=False),
            sa.Column("severity", sa.String(16), nullable=False),
            sa.Column("symbol", sa.String(32), nullable=True),
            sa.Column("message", sa.Text(), nullable=False),
            sa.Column("status", sa.String(16), nullable=False, server_default="sent"),
            sa.Column("http_status", sa.Integer(), nullable=True),
            sa.Column("latency_ms", sa.Integer(), nullable=True),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index("ix_alert_deliveries_user_id", "alert_deliveries", ["user_id"])
        op.create_index("ix_alert_deliveries_channel_id", "alert_deliveries", ["channel_id"])
        op.create_index(
            "ix_alert_deliveries_event_category", "alert_deliveries", ["event_category"]
        )
        op.create_index("ix_alert_deliveries_created_at", "alert_deliveries", ["created_at"])
        op.create_index(
            "ix_alert_deliveries_user_created",
            "alert_deliveries",
            ["user_id", "created_at"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "alert_deliveries" in tables:
        op.drop_table("alert_deliveries")
    if "alert_channels" in tables:
        op.drop_table("alert_channels")
