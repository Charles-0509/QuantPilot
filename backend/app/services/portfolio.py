"""One broker-backed portfolio snapshot shared by every page and the monitor."""

from __future__ import annotations

import math
import time
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import OrderRecord, RiskSettings, Strategy, StrategyPosition

from . import auxiliary, order_state
from .instruments import multiplier, parse_option_symbol
from .risk import as_float

EQUITY_TOLERANCE_PCT = 1.0
EQUITY_TOLERANCE_USD = 50.0
EQUITY_JUMP_PCT = 10.0
_last_good_equity: dict[tuple, tuple[float, float, float]] = {}


def optional_number(value: Any, factor: float = 1) -> float | None:
    number = as_float(value, math.nan)
    return number * factor if math.isfinite(number) else None


def _flatten(orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    flat: list[dict[str, Any]] = []
    for order in orders or []:
        flat.append(order)
        for leg in order.get("legs") or []:
            flat.append({**leg, "parent_order_id": leg.get("parent_order_id") or order.get("id")})
    return flat


def account_checks(account: dict[str, Any], positions: list[dict[str, Any]]) -> list[str]:
    """Return contradictions inside one Alpaca account/positions reading."""
    problems: list[str] = []
    equity = as_float(account.get("equity"))
    if not math.isfinite(equity) or equity <= 0:
        return ["账户净值无效"]
    if not all(
        math.isfinite(as_float(account.get(field), math.nan)) for field in ("cash", "buying_power")
    ):
        problems.append("现金或购买力缺失")
    symbols = set()
    for position in positions:
        symbol = position.get("symbol")
        if not symbol or symbol in symbols:
            problems.append("持仓标的缺失或重复")
        symbols.add(symbol)
        if not all(
            math.isfinite(as_float(position.get(key), math.nan)) for key in ("qty", "market_value")
        ):
            problems.append("持仓数量或市值无效")
            continue
        qty, value = float(position["qty"]), float(position["market_value"])
        price = optional_number(position.get("current_price"))
        if symbol and price is not None:
            expected_value = qty * price * multiplier(symbol)
            if price < 0 or abs(expected_value - value) > max(1.0, abs(value) * 0.01):
                problems.append(f"{symbol} 数量、现价和市值不一致")
        direction = str(position.get("side") or "").lower().split(".")[-1]
        if (direction == "short" and qty > 0) or (direction == "long" and qty < 0):
            problems.append(f"{symbol} 持仓方向与数量冲突")
    if account.get("cash") is not None:
        position_value = sum(as_float(p.get("market_value")) for p in positions)
        expected = as_float(account.get("cash")) + position_value
        if abs(expected - equity) > max(EQUITY_TOLERANCE_USD, equity * EQUITY_TOLERANCE_PCT / 100):
            problems.append(f"净值 {equity:,.2f} 与现金+持仓市值 {expected:,.2f} 不一致")
    return problems


def snapshot_checks(raw: dict, owned: dict, previous: tuple | None) -> list[str]:
    account = raw["account"]
    problems = account_checks(account, raw["positions"])
    quantities = {
        str(row.get("symbol")).upper(): as_float(row.get("qty")) for row in raw["positions"]
    }
    for symbol, owners in owned.items():
        quantity = quantities.get(symbol, 0)
        if any((row["side"] == "short") != (quantity < 0) for row in owners) or (
            sum(row["qty"] for row in owners) > abs(quantity) + 1e-6
        ):
            problems.append(f"{symbol} 券商持仓与策略归属不一致")
    equity = as_float(account.get("equity"))
    buying_power = as_float(account.get("buying_power"))
    prior_equity = as_float(account.get("last_equity"))
    if previous and time.monotonic() - previous[1] < 1800:
        prior_equity = previous[0]
        if abs(buying_power - previous[2]) > max(2 * equity, 3 * abs(previous[2])):
            problems.append("购买力出现大幅跳变，等待核对")
    if prior_equity > 0 and abs(equity / prior_equity - 1) * 100 > EQUITY_JUMP_PCT:
        problems.append("净值较上次可信读数跳变超过 10%，等待核对")
    return problems


def read_broker(alpaca, *, fresh: bool = False) -> dict[str, Any]:
    account_reader = getattr(alpaca, "get_account_fresh", None) if fresh else None
    position_reader = getattr(alpaca, "get_positions_fresh", None) if fresh else None
    order_reader = getattr(alpaca, "get_open_orders_fresh", None) if fresh else None
    return {
        "account": (account_reader or alpaca.get_account)(),
        "positions": (position_reader or alpaca.get_positions)(),
        "orders": order_reader() if order_reader else alpaca.get_orders("open"),
        "clock": alpaca.get_clock(),
    }


def build_portfolio(
    alpaca, db: Session, user_id: int, *, include_raw: bool = False
) -> dict[str, Any]:
    as_of = datetime.now(UTC)
    result: dict[str, Any] = {
        "as_of": as_of,
        "snapshot_id": uuid4().hex[:16],
        "source": getattr(alpaca, "broker_name", "alpaca"),
        "paper": bool(getattr(alpaca, "paper", True)),
        "status": "unavailable",
        "errors": [],
        "checks": [],
    }
    if not alpaca.configured:
        result["errors"] = ["券商未配置"]
        return result
    scope = order_state.account_scope(alpaca)
    owned: dict[str, list[dict[str, Any]]] = {}
    for row in db.scalars(
        select(StrategyPosition).where(
            StrategyPosition.user_id == user_id, StrategyPosition.qty != 0
        )
    ).all():
        owned.setdefault(row.symbol.upper(), []).append(
            {
                "strategy_id": row.strategy_id,
                "qty": abs(row.qty),
                "side": "short" if row.qty < 0 else "long",
            }
        )
    try:
        raw = read_broker(alpaca)
        key = user_id, scope, raw["account"].get("id")
        previous = _last_good_equity.get(key)
        problems = snapshot_checks(raw, owned, previous)
        if problems:
            raw = read_broker(alpaca, fresh=True)
            problems = snapshot_checks(raw, owned, previous)
            result["checks"].append("首次读取不一致，已强制重新读取券商快照")
        if order_state.account_scope(alpaca) != scope or raw["account"].get("id") != key[2]:
            raise ValueError("账户已切换")
        if not isinstance(raw["clock"].get("is_open"), bool):
            problems.append("无法确认市场时钟")
        if len(raw["orders"]) >= 500 and result["source"] == "alpaca":
            problems.append("开放订单查询达到上限")
    except Exception as exc:
        result["errors"] = [f"券商快照暂不可用：{type(exc).__name__}"]
        return result
    account, positions = raw["account"], raw["positions"]
    equity = as_float(account.get("equity"))
    last_equity = optional_number(account.get("last_equity"))
    if last_equity is not None and last_equity <= 0:
        last_equity = None
    result["status"] = "suspect" if problems else "ok"
    result["checks"].extend(problems)
    result["completed_at"] = datetime.now(UTC)
    if problems:
        return result
    _last_good_equity[key] = (equity, time.monotonic(), as_float(account.get("buying_power")))
    if include_raw:
        result["_raw"] = raw
    settings = db.scalar(select(RiskSettings).where(RiskSettings.user_id == user_id))
    sweep = settings.cash_sweep_symbol if settings else None
    managed = auxiliary.verified_cash(db, user_id, scope, sweep, positions) if sweep else 0
    names = dict(
        db.execute(
            select(Strategy.id, Strategy.name).where(Strategy.owner_user_id == user_id)
        ).all()
    )
    for owners in owned.values():
        for item in owners:
            item["strategy_name"] = names.get(item["strategy_id"], "历史策略")
    rows: list[dict[str, Any]] = []
    for position in positions:
        symbol = str(position.get("symbol", "")).upper()
        qty = as_float(position.get("qty"))
        side = "short" if qty < 0 else "long"
        owners = [item for item in owned.get(symbol, []) if item["side"] == side]
        owned_qty = sum(item["qty"] for item in owners)
        cash_qty = min(managed, max(qty - owned_qty, 0)) if symbol == sweep else 0
        option = parse_option_symbol(symbol)
        rows.append(
            {
                "symbol": symbol,
                "qty": qty,
                "side": side,
                "avg_entry_price": optional_number(position.get("avg_entry_price")),
                "current_price": optional_number(position.get("current_price")),
                "market_value": as_float(position.get("market_value")),
                "cost_basis": optional_number(position.get("cost_basis")),
                "unrealized_pl": optional_number(position.get("unrealized_pl")),
                "unrealized_plpc": optional_number(position.get("unrealized_plpc"), 100),
                "change_today_pct": optional_number(position.get("change_today"), 100),
                "owners": owners,
                "strategy_qty": owned_qty,
                "unattributed_qty": max(0.0, abs(qty) - owned_qty - cash_qty),
                "cash_management_qty": cash_qty,
                "exposure_pct": 100 * abs(as_float(position.get("market_value"))) / equity,
                "instrument": "option" if option else "stock",
                **(
                    {
                        "underlying": option.root,
                        "expiration": option.expiration.isoformat(),
                        "option_right": option.right,
                        "strike": option.strike,
                    }
                    if option
                    else {}
                ),
            }
        )
    lookup = {
        record.id: record
        for record in db.scalars(
            select(OrderRecord).where(
                OrderRecord.user_id == user_id,
                OrderRecord.id.in_(
                    [order.get("id") for order in _flatten(raw["orders"]) if order.get("id")]
                ),
            )
        )
    }
    order_owner = {key: record.strategy_id for key, record in lookup.items()}
    seen = set()
    orders = []
    for order in _flatten(raw["orders"]):
        status = str(order.get("status", "")).split(".")[-1].lower()
        if status in {"filled", "canceled", "cancelled", "expired", "rejected", "replaced"}:
            continue
        order_id = str(order.get("id") or "")
        if order_id in seen:
            continue
        seen.add(order_id)
        if order_id in lookup:
            order = {
                **order,
                "parent_order_id": order.get("parent_order_id")
                or order_state.parent_id(lookup[order_id]),
            }
        strategy_id = order_owner.get(order_id) or order_owner.get(
            str(order.get("parent_order_id") or "")
        )
        orders.append(
            {
                key: order.get(key)
                for key in (
                    "id",
                    "parent_order_id",
                    "symbol",
                    "qty",
                    "filled_qty",
                    "limit_price",
                    "stop_price",
                    "submitted_at",
                )
            }
            | {
                "side": str(order.get("side", "")).split(".")[-1].lower(),
                "type": str(order.get("type") or order.get("order_type") or "")
                .split(".")[-1]
                .lower(),
                "status": status,
                "strategy_id": strategy_id,
                "strategy_name": names.get(strategy_id) if strategy_id else None,
            }
        )
    market_value = sum(row["market_value"] for row in rows)
    gross_value = sum(abs(row["market_value"]) for row in rows)
    result.update(
        {
            "risk_limits": {
                "max_symbol_pct": settings.max_symbol_pct,
                "max_total_exposure_pct": settings.max_total_exposure_pct,
                "cash_sweep_enabled": settings.cash_sweep_enabled,
            }
            if settings
            else None,
            "account": {
                "equity": equity,
                "last_equity": last_equity,
                "cash": as_float(account.get("cash")),
                "buying_power": as_float(account.get("buying_power")),
                "market_value": market_value,
                "day_change": equity - last_equity if last_equity else None,
                "day_change_pct": (equity / last_equity - 1) * 100 if last_equity else None,
                "exposure_pct": gross_value / equity * 100 if equity > 0 else None,
                "risk_exposure_pct": (
                    gross_value
                    - sum(
                        row["cash_management_qty"] * abs(row["market_value"] / row["qty"])
                        for row in rows
                        if settings and settings.cash_sweep_enabled and row["qty"] > 0
                    )
                )
                / equity
                * 100,
                "short_market_value": sum(row["market_value"] for row in rows if row["qty"] < 0),
                "trading_blocked": bool(account.get("trading_blocked")),
            },
            "positions": sorted(rows, key=lambda row: -abs(row["market_value"])),
            "orders": orders,
            "market_open": bool(raw["clock"].get("is_open")),
            "next_open": raw["clock"].get("next_open"),
            "next_close": raw["clock"].get("next_close"),
        }
    )
    return result


def enabled_strategy_count(db: Session, user_id: int) -> int:
    return len(
        db.scalars(
            select(Strategy.id).where(
                Strategy.owner_user_id == user_id,
                Strategy.enabled.is_(True),
                Strategy.is_template.is_(False),
            )
        ).all()
    )
