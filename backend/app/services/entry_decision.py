"""Entry decisions shared by the backtester and the trading engine.

Both sides call the same functions so that a backtest approves, rejects and
sizes an entry exactly like Paper execution would given the same inputs:

* ``requested_entry_qty`` turns the strategy's sizing rule into a quantity
  before any limit is applied (the *requested* quantity).
* ``check_entry_limits`` applies the account limits.  A breach rejects the
  whole order; nothing is silently scaled down.
* ``entry_eligibility`` decides whether a new entry may be considered at all
  (pyramiding, ``max_additions`` and the bar-counted cooldown).

Conventions (see docs/RULES.md):

* ``max_additions`` counts every entry of a position, including the first.
* Cooldown begins with the first actual fill of each entry, excluding the
  fill bar. Only legacy orders without a fill time use a next-bar estimate.
  Weekends and holidays never consume cooldown.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from app.schemas import RuleDefinition

from .sizing import normalize_entry_qty


@dataclass(slots=True)
class EntryLimits:
    global_symbol_pct: float
    strategy_symbol_pct: float
    total_exposure_pct: float
    max_positions: int

    @property
    def symbol_pct(self) -> float:
        return min(self.global_symbol_pct, self.strategy_symbol_pct)


@dataclass(slots=True)
class EntryBook:
    """Account facts known when the entry is decided."""

    equity: float
    buying_power: float
    symbol_value: float = 0.0
    pending_symbol_value: float = 0.0
    total_exposure: float = 0.0
    pending_total_exposure: float = 0.0
    active_symbols: frozenset[str] = field(default_factory=frozenset)


@dataclass(slots=True)
class EntryDecision:
    allowed: bool
    reason: str
    requested_qty: float
    requested_notional: float
    approved_qty: float
    approved_notional: float
    price: float
    limit_notional: float | None = None

    def as_payload(self) -> dict[str, Any]:
        def clean(value: float | None) -> float | None:
            return None if value is None else round(float(value), 6)

        return {
            "allowed": self.allowed,
            "reason": self.reason,
            "requested_qty": clean(self.requested_qty),
            "requested_notional": clean(self.requested_notional),
            "approved_qty": clean(self.approved_qty),
            "approved_notional": clean(self.approved_notional),
            "price": clean(self.price),
            "limit_notional": clean(self.limit_notional),
        }


def requested_entry_qty(
    definition: RuleDefinition, equity: float, price: float, stop: float | None
) -> float:
    """Quantity asked for by the sizing rule, before limits and rounding."""
    if not math.isfinite(price) or price <= 0:
        return 0.0
    config = definition.position
    if config.mode == "fixed_qty":
        qty = config.value
    elif config.mode == "fixed_notional":
        qty = config.value / price
    elif config.mode == "risk_based":
        if stop is None or stop <= 0:
            return 0.0
        risk_per_share = (stop - price) if definition.is_short else (price - stop)
        if risk_per_share <= 0:
            return 0.0
        qty = equity * config.value / 100 / risk_per_share
    else:
        qty = equity * config.value / 100 / price
    return max(0.0, float(qty)) if math.isfinite(qty) else 0.0


def check_entry_limits(
    *, symbol: str, notional: float, book: EntryBook, limits: EntryLimits
) -> tuple[str, float | None]:
    """Return ``(reason, limit_notional)``; an empty reason means allowed."""
    equity = book.equity
    if equity <= 0:
        return "账户净值无效", None
    symbol_limit_value = equity * limits.symbol_pct / 100
    projected = book.symbol_value + book.pending_symbol_value + notional
    if projected > symbol_limit_value + 0.01:
        return (
            "单只股票仓位将超过 "
            f"{limits.symbol_pct:.1f}%（全局 {limits.global_symbol_pct:.1f}%，"
            f"策略 {limits.strategy_symbol_pct:.1f}%；当前 ${book.symbol_value:,.2f} + "
            f"待成交 ${book.pending_symbol_value:,.2f} + 本次 ${notional:,.2f} > "
            f"上限 ${symbol_limit_value:,.2f}）",
            symbol_limit_value,
        )
    total_limit_value = equity * limits.total_exposure_pct / 100
    if book.total_exposure + book.pending_total_exposure + notional > total_limit_value + 0.01:
        return f"总持仓将超过 {limits.total_exposure_pct:.1f}%", total_limit_value
    if symbol not in book.active_symbols and len(book.active_symbols) >= limits.max_positions:
        return f"持仓数量已达到 {limits.max_positions} 只", None
    if notional > book.buying_power + 1e-9:
        return "可用购买力不足", book.buying_power
    return "", None


def decide_entry(
    definition: RuleDefinition,
    *,
    symbol: str,
    price: float,
    stop: float | None,
    book: EntryBook,
    limits: EntryLimits,
    fractionable: bool = True,
    qty_cap: float | None = None,
    budget_cap: float | None = None,
) -> EntryDecision:
    """Size and approve or reject one entry.

    ``qty_cap`` keeps a re-validated intent from growing beyond its original
    instruction.  ``budget_cap`` is the explicit per-entry budget of the
    ``budget_split`` allocation mode.
    """
    requested = requested_entry_qty(definition, book.equity, price, stop)
    if qty_cap is not None and qty_cap > 0:
        requested = min(requested, qty_cap)
    if budget_cap is not None and price > 0:
        requested = min(requested, max(0.0, budget_cap) / price)
    requested_notional = requested * price

    def reject(reason: str, limit: float | None = None) -> EntryDecision:
        return EntryDecision(False, reason, requested, requested_notional, 0.0, 0.0, price, limit)

    if requested <= 0:
        if definition.position.mode == "risk_based":
            return reject("无法计算风险仓位（需要有效止损价）")
        return reject("仓位数量无效")
    qty = normalize_entry_qty(
        requested, definition, fractionable=fractionable and not definition.is_short
    )
    if qty <= 0:
        noun = "做空" if definition.is_short else "购买"
        return reject(f"预算不足以{noun}符合保护单要求的整股（申请 {requested:.4f} 股）")
    notional = qty * price
    reason, limit = check_entry_limits(symbol=symbol, notional=notional, book=book, limits=limits)
    if reason:
        return reject(reason, limit)
    return EntryDecision(True, "", requested, requested_notional, qty, notional, price)


def bars_since_entry(index: pd.DatetimeIndex, signal_bar: Any) -> int | None:
    """Completed bars after the fill bar of the entry signalled on ``signal_bar``."""
    if signal_bar is None or len(index) == 0:
        return None
    anchor = pd.Timestamp(signal_bar)
    if index.tz is not None:
        anchor = anchor.tz_localize("UTC") if anchor.tzinfo is None else anchor.tz_convert(index.tz)
    elif anchor.tzinfo is not None:
        anchor = anchor.tz_convert("UTC").tz_localize(None)
    after = len(index) - int(index.searchsorted(anchor, side="right"))
    return max(0, after - 1)


def bars_since_fill(index: pd.DatetimeIndex, executed_at: Any) -> int | None:
    """Count only completed bars starting strictly after the actual first fill."""
    if executed_at is None or len(index) == 0:
        return None
    stamp = pd.Timestamp(executed_at)
    stamp = stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")
    if index.tz is None:
        stamp = stamp.tz_localize(None)
    return len(index) - int(index.searchsorted(stamp, side="right"))


def entry_eligibility(
    definition: RuleDefinition,
    *,
    has_position: bool,
    entries: int,
    bars_since: int | None,
) -> str:
    """Return an empty string when a new entry may be considered, else a reason code."""
    if has_position:
        if not definition.position.allow_pyramiding:
            return "entry_matched_holding"
        if entries >= definition.position.max_additions:
            return "max_additions_reached"
    if bars_since is not None and bars_since < definition.risk.cooldown_bars:
        return "cooldown"
    return ""


ELIGIBILITY_LABELS = {
    "entry_matched_holding": "已有持仓且未允许加仓",
    "max_additions_reached": "已达到最大建仓/加仓次数",
    "cooldown": "冷却期内（按已完成K线计数）",
}
