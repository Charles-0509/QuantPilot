"""Alpaca Paper activity reconciliation. The audit itself never writes to the ledger."""

from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from app.models import OrderRecord, Strategy, StrategyPosition

from .order_state import account_scope, parse_time


def read_fills(broker, start: datetime, end: datetime) -> list[dict]:
    if broker.broker_name != "alpaca" or broker.paper is not True or not broker.configured:
        raise ValueError("只能核对已连接的 Alpaca 模拟账户")
    if not start.tzinfo or not end.tzinfo or start >= end:
        raise ValueError("核对区间必须有时区且起止有效")
    params = {
        "direction": "asc",
        "page_size": 100,
        "after": start.astimezone(UTC).isoformat(),
        "until": end.astimezone(UTC).isoformat(),
    }
    seen: dict[Any, dict[str, Any]] = {}
    cursors: set[Any] = set()
    for _page in range(1000):
        batch = broker.trading.get("/account/activities/FILL", data=params)
        if not isinstance(batch, list):
            raise ValueError("券商成交记录不完整")
        for entry in batch:
            key = entry.get("id")
            if (
                not key
                or not entry.get("order_id")
                or not parse_time(entry.get("transaction_time"))
            ):
                raise ValueError("分笔成交缺少关键字段")
            if key in seen and seen[key] != entry:
                raise ValueError("同一成交编号返回不同内容")
            seen[key] = entry
        if len(batch) < 100:
            return sorted(
                seen.values(),
                key=lambda entry: (
                    parse_time(entry["transaction_time"]) or datetime.min.replace(tzinfo=UTC)
                ),
            )
        cursor = batch[-1]["id"]
        if cursor in cursors:
            raise ValueError("分页游标未前进，无法证明历史完整")
        cursors.add(cursor)
        params["page_token"] = cursor
    raise ValueError("历史成交超过单次核查范围")


def audit_fills(
    db,
    user_id: int,
    broker,
    fills: list[dict],
    start: datetime,
    end: datetime,
    cash_history: list[dict] | None = None,
) -> dict[str, Any]:
    if broker.broker_name != "alpaca" or broker.paper is not True or not broker.configured:
        raise ValueError("只允许核对 Alpaca 模拟账户")
    account = account_scope(broker)
    orders = {
        record.id: record
        for record in db.scalars(
            select(OrderRecord).where(
                OrderRecord.user_id == user_id,
                (OrderRecord.account_scope == account) | OrderRecord.account_scope.is_(None),
            )
        )
    }
    strategies = dict(
        db.execute(
            select(Strategy.id, Strategy.name).where(Strategy.owner_user_id == user_id)
        ).all()
    )
    ledger = {
        (row.strategy_id, row.symbol): Decimal(str(row.qty))
        for row in db.scalars(
            select(StrategyPosition).where(
                StrategyPosition.user_id == user_id, StrategyPosition.qty != 0
            )
        )
    }
    broker_qty = {}
    for row in broker.get_positions_fresh():
        symbol = str(row.get("symbol") or "").upper()
        qty = Decimal(str(row["qty"]))
        if not symbol or symbol in broker_qty or not qty.is_finite():
            raise ValueError("券商持仓快照缺项或冲突")
        broker_qty[symbol] = qty
    cash_ids = {str(item["id"]) for item in cash_history or []}
    totals: defaultdict[str, Decimal] = defaultdict(Decimal)
    classified: defaultdict[tuple[str, str], Decimal] = defaultdict(Decimal)
    net: defaultdict[tuple[str, str], Decimal] = defaultdict(Decimal)
    unidentified: set[str] = set()
    seen: dict[Any, dict[str, Any]] = {}
    origins: defaultdict[str, set[str]] = defaultdict(set)
    negative_cash_history: set[str] = set()
    for fill in sorted(
        fills,
        key=lambda item: parse_time(item["transaction_time"]) or datetime.min.replace(tzinfo=UTC),
    ):
        stamp = parse_time(fill.get("transaction_time"))
        if stamp is None or stamp < start or stamp > end:
            raise ValueError("成交不在指定核对时间内")
        if fill["id"] in seen:
            if seen[fill["id"]] != fill:
                raise ValueError("同一成交编号返回不同内容")
            continue
        seen[fill["id"]] = fill
        order_id = fill["order_id"]
        qty = Decimal(str(fill["qty"]))
        symbol = fill["symbol"].upper()
        side = fill["side"].lower()
        if (
            not qty.is_finite()
            or qty <= 0
            or side not in {"buy", "sell", "sell_short", "buy_to_cover"}
        ):
            raise ValueError("无效成交方向或数量")
        direction = "buy" if side.startswith("buy") else "sell"
        signed = qty if direction == "buy" else -qty
        totals[order_id] += qty
        record = orders.get(order_id)
        if record and (direction != record.side or record.symbol != symbol):
            raise ValueError("分笔成交与订单方向或代码不一致")
        if record and record.strategy_id:
            net[record.strategy_id, symbol] += signed
            category = "strategy"
        elif order_id in cash_ids or record and record.purpose in {"cash_entry", "cash_exit"}:
            category = "cash_management"
        elif record:
            category = "manual"
        else:
            category = "unidentified"
            unidentified.add(order_id)
        classified[symbol, category] += signed
        origins[symbol].add(category)
        if category == "cash_management" and classified[symbol, category] < 0:
            negative_cash_history.add(symbol)
    by_strategy = []
    for key in sorted(set(net) | set(ledger)):
        reported = ledger.get(key, Decimal(0))
        if net[key] or reported:
            by_strategy.append(
                {
                    "strategy": strategies.get(key[0], "历史策略"),
                    "symbol": key[1],
                    "net_fills": float(net[key]),
                    "ledger": float(reported),
                    "difference": float(net[key] - reported),
                }
            )
    symbols = []
    for symbol in sorted(set(broker_qty) | {key[0] for key in classified}):
        values = {
            kind: classified[symbol, kind]
            for kind in ("strategy", "cash_management", "manual", "unidentified")
        }
        current = broker_qty.get(symbol, Decimal(0))
        symbols.append(
            {
                "symbol": symbol,
                "broker": float(current),
                **{key: float(value) for key, value in values.items()},
                "origins": sorted(origins[symbol]),
                "cash_history_incomplete": symbol in negative_cash_history,
                "difference": float(current - sum(values.values())),
            }
        )
    mismatches = 0
    for record in orders.values():
        stamp = parse_time(record.execution_at or record.submitted_at)
        if (
            record.filled_qty
            and stamp
            and start <= stamp <= end
            and record.order_type not in {"option_exercise", "option_expiration"}
        ):
            mismatches += int(
                abs(totals[record.id] - Decimal(str(record.filled_qty))) > Decimal("0.000001")
            )
    return {
        "from": start.isoformat(),
        "to": end.isoformat(),
        "activities": len(seen),
        "orders_out_of_balance": mismatches,
        "unknown_orders": len(unidentified),
        "strategies": by_strategy,
        "symbols": symbols,
        "note": "差额可能来自起点前持仓、行权、转仓或公司行动。此报告不修改归属。",
    }
