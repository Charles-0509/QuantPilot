"""Add trailing-stop reconciliation indexes on orders and signals."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0018_trailing_stop_indexes"
down_revision = "0017_composite_indexes"
branch_labels = None
depends_on = None

# (index_name, table_name, index_expressions, required_column_names, create_kwargs)
INDEX_SPECS: tuple[tuple[str, str, list[Any], set[str], dict[str, Any]], ...] = (
    (
        "ix_orders_user_signal_type",
        "orders",
        ["user_id", "signal_id", "order_type"],
        {"user_id", "signal_id", "order_type"},
        {},
    ),
    (
        "ix_signals_user_trailing_intent_status",
        "signals",
        [
            "user_id",
            sa.text("json_extract(payload, '$.trailing_stop_intent.status')"),
        ],
        {"user_id", "payload"},
        {
            "sqlite_where": sa.text(
                "json_extract(payload, '$.trailing_stop_intent.status') IS NOT NULL"
            ),
        },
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

    for index_name, table_name, columns, required_columns, create_kwargs in INDEX_SPECS:
        if table_name not in tables:
            continue
        if table_name not in table_columns:
            table_columns[table_name] = {col["name"] for col in inspector.get_columns(table_name)}
        if not required_columns <= table_columns[table_name]:
            continue
        if table_name not in table_indexes:
            table_indexes[table_name] = _existing_indexes(bind, inspector, table_name)
        if index_name not in table_indexes[table_name]:
            op.create_index(index_name, table_name, columns, **create_kwargs)
            table_indexes[table_name].add(index_name)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    table_indexes: dict[str, set[str]] = {}

    for index_name, table_name, _columns, _required_columns, _kwargs in reversed(INDEX_SPECS):
        if table_name not in tables:
            continue
        if table_name not in table_indexes:
            table_indexes[table_name] = _existing_indexes(bind, inspector, table_name)
        if index_name in table_indexes[table_name]:
            op.drop_index(index_name, table_name=table_name)
            table_indexes[table_name].discard(index_name)
