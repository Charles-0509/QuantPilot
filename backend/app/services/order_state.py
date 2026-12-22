"""Stable broker order identity shared by REST, stream updates and the dashboard."""

from __future__ import annotations

import hashlib
import math
from datetime import UTC, datetime
from typing import Any

from app.models import OrderRecord

from . import execution_scope as scope
from .risk import as_float
from .strategy_safety import TERMINAL_ORDER_STATUSES


def account_scope(broker: Any) -> str:
    name = getattr(broker, "broker_name", "alpaca")
    mode = "paper" if getattr(broker, "paper", True) else "live"
    identity = getattr(broker, "account_id", None) or getattr(broker, "api_key_id", None) or ""
    return f"{name}:{mode}:" + hashlib.sha256(str(identity).encode()).hexdigest()[:32]


def order_data(record: OrderRecord) -> dict:
    raw = record.raw or {}
    return raw["order"] if isinstance(raw.get("order"), dict) else raw


def parent_id(record: OrderRecord) -> str | None:
    return record.parent_order_id or order_data(record).get("parent_order_id") or None


def terminal_observation(order: dict | None, order_id: str, expected: dict | None = None) -> bool:
    """Require the exact identity, final status and a usable cumulative fill."""
    if not order or str(order.get("id") or "") != order_id:
        return False
    expected = expected or {}
    for key in ("symbol", "side"):
        if (
            expected.get(key)
            and str(order.get(key) or "").lower().split(".")[-1]
            != str(expected[key]).lower().split(".")[-1]
        ):
            return False
    status = scope.order_status(order)
    filled = as_float(order.get("filled_qty"), math.nan)
    qty = as_float(order.get("qty"), as_float(expected.get("qty")))
    return (
        status in TERMINAL_ORDER_STATUSES
        and status != "replaced"
        and math.isfinite(filled)
        and filled >= 0
        and filled >= as_float(expected.get("filled_qty")) - 1e-9
        and (qty <= 0 or filled <= qty + 1e-9)
        and (status != "filled" or (filled > 0 and (qty <= 0 or abs(qty - filled) <= 1e-9)))
    )


def role_for_record(record: OrderRecord, action: str | None) -> str:
    client = str(record.client_order_id or "")
    if parent_id(record) or client.startswith(("leg-", "qp-t-", "qp-p-")):
        return scope.ROLE_PROTECTIVE
    if record.purpose:
        return record.purpose
    if not record.strategy_id:
        return scope.ROLE_MANUAL
    if action in ("buy", "short"):
        expected = "sell" if action == "short" else "buy"
        return scope.ROLE_ENTRY if record.side == expected else scope.ROLE_PROTECTIVE
    if action in ("sell", "cover"):
        return scope.ROLE_EXIT
    return scope.order_role({"client_order_id": client})


def parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        return stamp.replace(tzinfo=UTC)
    return stamp.astimezone(UTC)


def observe(record: OrderRecord, order: dict, *, parent: str | None = None) -> None:
    """Merge a cumulative observation without erasing identity or regressing a terminal order."""
    previous = order_data(record)
    reported_parent = order.get("parent_order_id")
    if (
        order.get("id")
        and str(order["id"]) != record.id
        or order.get("symbol")
        and str(order["symbol"]).upper() != record.symbol.upper()
        or order.get("side")
        and str(order["side"]).lower().split(".")[-1] != record.side.lower()
        or (parent and reported_parent and str(parent) != str(reported_parent))
        or (
            parent_id(record)
            and (parent or reported_parent)
            and str(parent or reported_parent) != str(parent_id(record))
        )
    ):
        raise ValueError("订单编号、标的、方向或保护组与已登记归属冲突，需重新核对")
    parent = parent_id(record) or parent or order.get("parent_order_id")
    if parent and parent != record.id:
        record.parent_order_id = str(parent)
        record.purpose = scope.ROLE_PROTECTIVE
    if order.get("replaces"):
        record.replaces_id = str(order["replaces"])
    status = scope.order_status(order)
    old_status = scope.order_status({"status": record.status})
    quantity = as_float(order.get("filled_qty"), record.filled_qty or 0)
    if not math.isfinite(quantity) or quantity < 0:
        raise ValueError("券商成交数量无效")
    if quantity < (record.filled_qty or 0):
        return
    previous_stamp, observed_stamp = (
        parse_time(previous.get("updated_at")),
        parse_time(order.get("updated_at")),
    )
    if (
        previous_stamp
        and observed_stamp
        and observed_stamp < previous_stamp
        and quantity == (record.filled_qty or 0)
        and status not in TERMINAL_ORDER_STATUSES
    ):
        return
    if old_status in TERMINAL_ORDER_STATUSES and status != "filled":
        status = old_status
    elif quantity > 0 and status in {"new", "accepted", "pending_new"}:
        status = "partially_filled"
    record.status = status or old_status
    if 0 < as_float(order.get("filled_avg_price")) < math.inf:
        record.filled_avg_price = as_float(order["filled_avg_price"])
    if quantity > 0:
        stamp = parse_time(order.get("filled_at")) or parse_time(order.get("_execution_timestamp"))
        if stamp or quantity > (record.filled_qty or 0):
            record.execution_at = stamp
    merged = {**previous, **{key: value for key, value in order.items() if value is not None}}
    if previous.get("legs") and not order.get("legs"):
        merged["legs"] = previous["legs"]
    if record.parent_order_id:
        merged["parent_order_id"] = record.parent_order_id
    merged["status"] = record.status
    if record.raw != merged:
        record.raw = merged
