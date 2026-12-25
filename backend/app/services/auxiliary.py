"""Recoverable protection and cash orders outside the strategy signal outbox."""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AuxiliaryIntent, OrderRecord, Signal, StrategyPosition

from . import execution_scope as scope
from . import order_state
from .risk import as_float
from .strategy_safety import TERMINAL_ORDER_STATUSES

UNCONFIRMED = "pending_reconciliation"
REVIEW = "review_required"


def client_key(prefix: str, *values: Any) -> str:
    digest = hashlib.sha256(repr(values).encode()).hexdigest()
    return prefix + digest[: 48 - len(prefix)]


def reserve(
    db: Session,
    *,
    client_id: str,
    user_id: int,
    account: str,
    symbol: str,
    qty: float,
    purpose: str,
    details: dict,
    strategy_id: str | None = None,
    signal_id: str | None = None,
    status: str = UNCONFIRMED,
) -> AuxiliaryIntent:
    if not math.isfinite(qty) or qty <= 0:
        raise ValueError("委托数量无效")
    intent = AuxiliaryIntent(
        client_order_id=client_id,
        user_id=user_id,
        account_scope=account,
        strategy_id=strategy_id,
        signal_id=signal_id,
        symbol=symbol,
        qty=qty,
        purpose=purpose,
        status=status,
        details=details,
    )
    db.add(intent)
    db.commit()
    return intent


def bind(db: Session, intent: AuxiliaryIntent, order: dict) -> OrderRecord:
    order_id = str(order.get("id") or "")
    side = "buy" if intent.purpose == scope.ROLE_CASH_ENTRY else "sell"
    if (
        not order_id
        or (intent.order_id and intent.order_id != order_id)
        or order.get("client_order_id", intent.client_order_id) != intent.client_order_id
        or str(order.get("symbol", intent.symbol)).upper() != intent.symbol
        or str(order.get("side", side)).lower().split(".")[-1] != side
        or abs(as_float(order.get("qty"), intent.qty) - intent.qty) > 1e-6
    ):
        raise ValueError("券商回报与持久化委托不符，等待对账")
    record = db.get(OrderRecord, order_id)
    if not record:
        record = OrderRecord(
            id=order_id,
            client_order_id=intent.client_order_id,
            user_id=intent.user_id,
            strategy_id=intent.strategy_id,
            signal_id=intent.signal_id,
            symbol=intent.symbol,
            side=side,
            order_type=order.get("type") or ("limit" if intent.strategy_id else "market"),
            purpose=intent.purpose,
            qty=intent.qty,
            filled_qty=0.0,
            status=scope.order_status(order) or "accepted",
            raw=order,
            account_scope=intent.account_scope,
            submitted_at=intent.created_at,
        )
        db.add(record)
        db.flush()
    if (
        record.user_id != intent.user_id
        or record.client_order_id != intent.client_order_id
        or record.strategy_id != intent.strategy_id
        or record.account_scope != intent.account_scope
    ):
        raise ValueError("委托归属不一致")
    order_state.observe(record, order)
    intent.order_id = order_id
    intent.status = record.status
    return record


def pending(db: Session, user_id: int) -> list[AuxiliaryIntent]:
    return list(
        db.scalars(
            select(AuxiliaryIntent).where(
                AuxiliaryIntent.user_id == user_id, AuxiliaryIntent.status == UNCONFIRMED
            )
        )
    )


def owned_cash(db: Session, user_id: int, account: str, symbol: str) -> float:
    records = db.execute(
        select(OrderRecord.side, OrderRecord.filled_qty).where(
            OrderRecord.user_id == user_id,
            OrderRecord.symbol == symbol,
            OrderRecord.account_scope == account,
            OrderRecord.purpose.in_([scope.ROLE_CASH_ENTRY, scope.ROLE_CASH_EXIT]),
        )
    )
    return max(0.0, sum(qty if side == "buy" else -qty for side, qty in records))


def verified_cash(
    db: Session, user_id: int, account: str, symbol: str, positions: list[dict]
) -> float:
    """No exemption or redemption if broker inventory no longer covers both ledgers."""
    managed = owned_cash(db, user_id, account, symbol)
    if not managed:
        return 0.0
    strategies = sum(
        max(0, qty)
        for qty in db.scalars(
            select(StrategyPosition.qty).where(
                StrategyPosition.user_id == user_id, StrategyPosition.symbol == symbol
            )
        )
    )
    broker_qty = next(
        (
            as_float(row.get("qty"))
            for row in positions
            if str(row.get("symbol", "")).upper() == symbol
        ),
        0,
    )
    return managed if broker_qty + 1e-6 >= strategies + managed else 0.0


@dataclass
class ProtectedLot:
    entry: OrderRecord
    quantity: float
    stop: float | None
    take: float | None


def remaining_lots(
    db: Session, user_id: int, strategy_id: str, symbol: str, account: str, owned: float
) -> list[ProtectedLot]:
    """Match exact protective fills first, then ordinary exits in FIFO order."""
    records = db.scalars(
        select(OrderRecord).where(
            OrderRecord.user_id == user_id,
            OrderRecord.symbol == symbol,
            OrderRecord.strategy_id == strategy_id,
            OrderRecord.filled_qty > 0,
            (OrderRecord.account_scope == account) | OrderRecord.account_scope.is_(None),
        )
    ).all()
    lots: list[ProtectedLot] = []
    signals = dict(
        db.execute(
            select(Signal.id, Signal.payload).where(
                Signal.user_id == user_id,
                Signal.strategy_id == strategy_id,
                Signal.symbol == symbol,
            )
        ).all()
    )

    def timestamp(record):
        raw = order_state.order_data(record)
        return (
            order_state.parse_time(record.execution_at)
            or order_state.parse_time(raw.get("filled_at"))
            or order_state.parse_time(raw.get("updated_at"))
            or order_state.parse_time(record.submitted_at)
            or datetime.min.replace(tzinfo=UTC),
            record.side != "buy",
            record.id,
        )

    for record in sorted(records, key=timestamp):
        if record.side == "buy":
            if order_state.parent_id(record) or record.client_order_id.startswith("qp-c-"):
                return []
            payload = (
                signals.get(record.signal_id) if record.signal_id is not None else None
            ) or {}
            lots.append(
                ProtectedLot(
                    record, record.filled_qty, payload.get("stop_price"), payload.get("take_price")
                )
            )
            continue
        remaining = record.filled_qty
        linked = [
            lot
            for lot in lots
            if lot.entry.id == order_state.parent_id(record)
            or (lot.entry.signal_id and lot.entry.signal_id == record.signal_id)
        ]
        if linked and remaining > sum(lot.quantity for lot in linked) + 1e-6:
            return []
        for lot in linked or lots:
            used = min(lot.quantity, remaining)
            lot.quantity -= used
            remaining -= used
            if remaining <= 1e-9:
                break
        if remaining > 1e-6:
            return []
    if abs(sum(lot.quantity for lot in lots) - owned) > 1e-6:
        return []
    return [
        lot
        for lot in lots
        if lot.quantity > 1e-9
        and scope.order_status({"status": lot.entry.status}) in TERMINAL_ORDER_STATUSES
    ]
