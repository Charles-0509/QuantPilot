"""Persist order relationships, execution times and auxiliary order reservations."""

import json
from datetime import datetime, timezone

import sqlalchemy as sa
from alembic import op

revision = "0016_order_safety"
down_revision = "0015_decision_and_research"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "strategy_positions" in inspector.get_table_names() and "last_entry_fill_at" not in {
        column["name"] for column in inspector.get_columns("strategy_positions")
    }:
        op.add_column(
            "strategy_positions", sa.Column("last_entry_fill_at", sa.DateTime(timezone=True))
        )
    columns = {column["name"] for column in inspector.get_columns("orders")}
    for name, datatype in [
        ("parent_order_id", sa.String(64)),
        ("purpose", sa.String(24)),
        ("replaces_id", sa.String(64)),
        ("account_scope", sa.String(80)),
        ("execution_at", sa.DateTime(timezone=True)),
    ]:
        if name not in columns:
            op.add_column("orders", sa.Column(name, datatype, nullable=True))
    indexes = {index["name"] for index in inspector.get_indexes("orders")}
    for name in ("parent_order_id", "execution_at"):
        if "ix_orders_" + name not in indexes:
            op.create_index("ix_orders_" + name, "orders", [name])
    if "auxiliary_intents" not in inspector.get_table_names():
        op.create_table(
            "auxiliary_intents",
            sa.Column("client_order_id", sa.String(64), primary_key=True),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("auth_users.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column("account_scope", sa.String(80), nullable=False),
            sa.Column("strategy_id", sa.String(36)),
            sa.Column("signal_id", sa.String(36)),
            sa.Column("symbol", sa.String(24), nullable=False),
            sa.Column("purpose", sa.String(24), nullable=False),
            sa.Column("qty", sa.Float(), nullable=False),
            sa.Column("order_id", sa.String(64)),
            sa.Column("status", sa.String(32), nullable=False, index=True),
            sa.Column("details", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
    if (
        not {"id", "user_id", "raw", "symbol", "strategy_id", "filled_qty", "client_order_id"}
        <= columns
    ):
        return
    rows = bind.execute(
        sa.text("SELECT id,user_id,symbol,strategy_id,client_order_id,filled_qty,raw FROM orders")
    ).mappings()
    for row in rows:
        try:
            raw = json.loads(row["raw"] or "{}")
        except (ValueError, TypeError):
            continue
        if not isinstance(raw, dict):
            continue
        order = raw.get("order") if isinstance(raw.get("order"), dict) else raw
        filled_at = order.get("filled_at") or (
            raw.get("timestamp") if raw.get("event") in {"fill", "partial_fill", "filled"} else None
        )
        if filled_at and row["filled_qty"]:
            try:
                stamp = datetime.fromisoformat(str(filled_at).replace("Z", "+00:00"))
            except ValueError:
                stamp = None
            if stamp is not None and stamp.tzinfo:
                stamp = stamp.astimezone(timezone.utc).replace(tzinfo=None)
            if stamp is not None:
                bind.execute(
                    sa.text(
                        "UPDATE orders SET execution_at=:stamp WHERE id=:id AND execution_at IS NULL"
                    ),
                    {"stamp": stamp, "id": row["id"]},
                )
        if not row["strategy_id"]:
            continue
        if order.get("replaces"):
            bind.execute(
                sa.text("UPDATE orders SET replaces_id=:old WHERE id=:id AND replaces_id IS NULL"),
                {"id": row["id"], "old": str(order["replaces"])},
            )
        if order.get("parent_order_id") and str(order["parent_order_id"]) != row["id"]:
            bind.execute(
                sa.text(
                    "UPDATE orders SET parent_order_id=:parent,purpose='protective' WHERE id=:id AND parent_order_id IS NULL "
                    "AND EXISTS (SELECT 1 FROM orders AS p WHERE p.id=:parent AND p.user_id=:user "
                    "AND p.symbol=:symbol AND p.strategy_id=:strategy)"
                ),
                {
                    "id": row["id"],
                    "parent": str(order["parent_order_id"]),
                    "user": row["user_id"],
                    "symbol": row["symbol"],
                    "strategy": row["strategy_id"],
                },
            )
        for leg in order.get("legs") or []:
            if isinstance(leg, dict) and leg.get("id") and str(leg["id"]) != row["id"]:
                bind.execute(
                    sa.text(
                        "UPDATE orders SET parent_order_id=:parent,purpose='protective' "
                        "WHERE id=:leg AND user_id=:user AND symbol=:symbol AND strategy_id=:strategy AND parent_order_id IS NULL"
                    ),
                    {
                        "leg": str(leg["id"]),
                        "parent": row["id"],
                        "user": row["user_id"],
                        "symbol": row["symbol"],
                        "strategy": row["strategy_id"],
                    },
                )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "strategy_positions" in inspector.get_table_names():
        with op.batch_alter_table("strategy_positions") as positions:
            positions.drop_column("last_entry_fill_at")
    op.drop_table("auxiliary_intents")
    op.drop_index("ix_orders_parent_order_id", table_name="orders")
    op.drop_index("ix_orders_execution_at", table_name="orders")
    with op.batch_alter_table("orders") as batch:
        for name in ("parent_order_id", "replaces_id", "purpose", "account_scope", "execution_at"):
            batch.drop_column(name)
