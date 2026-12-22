"""Shared entry decisions, scoped risk actions, backtest decisions and research studies.

Revision ID: 0015_decision_and_research
Revises: 0014_watchlist_groups
"""

import sqlalchemy as sa
from alembic import op

revision = "0015_decision_and_research"
down_revision = "0014_watchlist_groups"
branch_labels = None
depends_on = None

FILLED_ENTRY = (
    "s.action IN ('buy','short') AND s.status NOT IN "
    "('rejected','canceled','cancelled','expired','pending_submission','pending_reconciliation','created')"
)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    columns = {c["name"] for c in inspector.get_columns("strategy_positions")}
    with op.batch_alter_table("strategy_positions") as batch:
        if "entry_count" not in columns:
            batch.add_column(
                sa.Column("entry_count", sa.Integer(), nullable=False, server_default="0")
            )
        if "last_entry_bar" not in columns:
            batch.add_column(sa.Column("last_entry_bar", sa.DateTime(timezone=True), nullable=True))
    # Existing open positions count as one entry; the cooldown anchor is the
    # latest filled entry signal of that strategy and symbol.
    bind.execute(
        sa.text("UPDATE strategy_positions SET entry_count = 1 WHERE qty != 0 AND entry_count = 0")
    )
    signal_columns = (
        {c["name"] for c in inspector.get_columns("signals")} if "signals" in tables else set()
    )
    if {"action", "status", "bar_timestamp", "strategy_id", "symbol", "user_id"} <= signal_columns:
        bind.execute(
            sa.text(
                "UPDATE strategy_positions SET last_entry_bar = ("
                " SELECT MAX(s.bar_timestamp) FROM signals s"
                " WHERE s.user_id = strategy_positions.user_id AND s.strategy_id = strategy_positions.strategy_id"
                f" AND s.symbol = strategy_positions.symbol AND {FILLED_ENTRY})"
                " WHERE last_entry_bar IS NULL"
            )
        )

    backtest_columns = {c["name"] for c in inspector.get_columns("backtest_runs")}
    if "decisions" not in backtest_columns:
        with op.batch_alter_table("backtest_runs") as batch:
            batch.add_column(sa.Column("decisions", sa.JSON(), nullable=True))

    if "risk_actions" not in tables:
        op.create_table(
            "risk_actions",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("auth_users.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column("kind", sa.String(32), nullable=False, index=True),
            sa.Column("scope", sa.String(16), nullable=False, server_default="entries"),
            sa.Column("reason", sa.Text(), nullable=False, server_default=""),
            sa.Column(
                "status", sa.String(32), nullable=False, server_default="completed", index=True
            ),
            sa.Column("details", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True, index=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        )
    if "research_studies" not in tables:
        op.create_table(
            "research_studies",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("auth_users.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column(
                "strategy_id",
                sa.String(36),
                sa.ForeignKey("strategies.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column("strategy_version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column(
                "status", sa.String(24), nullable=False, server_default="preparing", index=True
            ),
            sa.Column("train_start", sa.DateTime(timezone=True), nullable=False),
            sa.Column("train_end", sa.DateTime(timezone=True), nullable=False),
            sa.Column("oos_end", sa.DateTime(timezone=True), nullable=False),
            sa.Column("parameters", sa.JSON(), nullable=True),
            sa.Column("base_definition", sa.JSON(), nullable=True),
            sa.Column("trials", sa.JSON(), nullable=True),
            sa.Column("frozen_trial_id", sa.String(36), nullable=True),
            sa.Column("frozen_definition", sa.JSON(), nullable=True),
            sa.Column("frozen_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("report", sa.JSON(), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        )
    if "research_artifacts" not in tables:
        op.create_table(
            "research_artifacts",
            sa.Column(
                "study_id",
                sa.String(36),
                sa.ForeignKey("research_studies.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column("content", sa.LargeBinary(), nullable=False),
        )


def downgrade() -> None:
    op.drop_table("research_artifacts")
    op.drop_table("research_studies")
    op.drop_table("risk_actions")
    with op.batch_alter_table("backtest_runs") as batch:
        batch.drop_column("decisions")
    with op.batch_alter_table("strategy_positions") as batch:
        batch.drop_column("last_entry_bar")
        batch.drop_column("entry_count")
