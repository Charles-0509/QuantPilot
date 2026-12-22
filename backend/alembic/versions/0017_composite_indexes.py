"""Add additive composite indexes and an orders sort expression index."""

from __future__ import annotations

from typing import Any

from alembic import op
import sqlalchemy as sa

revision = "0017_composite_indexes"
down_revision = "0016_order_safety"
branch_labels = None
depends_on = None

# (index_name, table_name, index_expressions, required_column_names)
INDEX_SPECS: tuple[tuple[str, str, list[Any], set[str]], ...] = (
    (
        "ix_event_logs_user_created",
        "event_logs",
        ["user_id", "created_at"],
        {"user_id", "created_at"},
    ),
    (
        "ix_signals_user_created_status",
        "signals",
        ["user_id", "created_at", "status"],
        {"user_id", "created_at", "status"},
    ),
    (
        "ix_signals_user_strategy_status_symbol",
        "signals",
        ["user_id", "strategy_id", "status", "symbol"],
        {"user_id", "strategy_id", "status", "symbol"},
    ),
    (
        "ix_orders_user_exec_sort",
        "orders",
        [
            "user_id",
            sa.text("COALESCE(execution_at, submitted_at) DESC"),
            sa.text("id DESC"),
        ],
        {"user_id", "execution_at", "submitted_at", "id"},
    ),
    (
        "ix_orders_user_scope_exec",
        "orders",
        ["user_id", "account_scope", "execution_at"],
        {"user_id", "account_scope", "execution_at"},
    ),
    (
        "ix_orders_user_scope_status_sub",
        "orders",
        ["user_id", "account_scope", "status", "submitted_at"],
        {"user_id", "account_scope", "status", "submitted_at"},
    ),
    (
        "ix_orders_user_symbol",
        "orders",
        ["user_id", "symbol"],
        {"user_id", "symbol"},
    ),
    (
        "ix_auxiliary_intents_user_status_created",
        "auxiliary_intents",
        ["user_id", "status", "created_at"],
        {"user_id", "status", "created_at"},
    ),
    (
        "ix_backtest_runs_user_created",
        "backtest_runs",
        ["user_id", "created_at"],
        {"user_id", "created_at"},
    ),
    (
        "ix_research_studies_user_created",
        "research_studies",
        ["user_id", "created_at"],
        {"user_id", "created_at"},
    ),
    (
        "ix_research_studies_user_strategy_created",
        "research_studies",
        ["user_id", "strategy_id", "created_at"],
        {"user_id", "strategy_id", "created_at"},
    ),
)


def _existing_indexes(bind: sa.Connection, inspector: sa.Inspector, table_name: str) -> set[str]:
    names = {index["name"] for index in inspector.get_indexes(table_name) if index.get("name")}
    if bind.dialect.name == "sqlite":
        rows = bind.execute(
            sa.text("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = :table"),
            {"table": table_name},
        ).scalars()
        names.update(row for row in rows if row)
    return names


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    table_columns: dict[str, set[str]] = {}
    table_indexes: dict[str, set[str]] = {}

    for index_name, table_name, columns, required_columns in INDEX_SPECS:
        if table_name not in tables:
            continue
        if table_name not in table_columns:
            table_columns[table_name] = {col["name"] for col in inspector.get_columns(table_name)}
        if not required_columns <= table_columns[table_name]:
            continue
        if table_name not in table_indexes:
            table_indexes[table_name] = _existing_indexes(bind, inspector, table_name)
        if index_name not in table_indexes[table_name]:
            op.create_index(index_name, table_name, columns)
            table_indexes[table_name].add(index_name)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    table_indexes: dict[str, set[str]] = {}

    for index_name, table_name, _columns, _required_columns in reversed(INDEX_SPECS):
        if table_name not in tables:
            continue
        if table_name not in table_indexes:
            table_indexes[table_name] = _existing_indexes(bind, inspector, table_name)
        if index_name in table_indexes[table_name]:
            op.drop_index(index_name, table_name=table_name)
            table_indexes[table_name].discard(index_name)
