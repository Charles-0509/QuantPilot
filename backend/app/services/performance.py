"""Per-strategy live (Paper) performance reconstructed from broker fills.

Each strategy's opening fills create lots. Linked protections close their original
lot first. Unlinked exits match FIFO within the strategy, symbol and account.
Long lots open with buys; short lots (short/cover signals) open with sells.
Option P&L uses the 100-share contract multiplier.

Two drawdowns are reported (checklist 05):

* ``realized_max_drawdown`` (USD): worst fall of the cumulative *closed-trade*
  P&L.  It ignores open losses and is kept for continuity.
* ``mtm_max_drawdown_pct``: worst fall of the strategy's daily mark-to-market
  equity.  Capital base = the peak cost of the strategy's simultaneously open
  lots (its maximum capital employed); equity = base + realized P&L - fees +
  unrealized P&L at each session close.  There are no external cash flows and
  strategies never lend capital to each other.  A day whose held symbol has no
  close is marked at the last known close and flagged incomplete.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import OrderRecord, Signal, Strategy, StrategyPosition

from . import order_state
from .instruments import multiplier
from .risk import as_float
from .sessions import trading_dates

EXIT_LABELS = {
    "stop_loss": "止损",
    "trailing_stop": "移动止损",
    "take_profit": "止盈",
    "strategy_exit": "策略离场信号",
    "other": "其他卖出",
    "expiration": "期权到期作废",
    "exercise": "期权到期行权",
}


def _order_payload(record: OrderRecord) -> dict[str, Any]:
    raw = record.raw or {}
    order = raw.get("order")
    return order if isinstance(order, dict) else raw


def _fill_time(record: OrderRecord) -> datetime:
    if record.execution_at:
        stamp = record.execution_at
        return stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp.astimezone(UTC)
    value = _order_payload(record).get("filled_at") or _order_payload(record).get("updated_at")
    parsed = None
    if value:
        try:
            parsed = datetime.fromisoformat(str(value))
        except ValueError:
            parsed = None
    parsed = parsed or record.submitted_at
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def exit_kind(record: OrderRecord, signal: Signal | Any | None) -> str:
    order_type = (
        str(record.order_type or _order_payload(record).get("type") or "").lower().split(".")[-1]
    )
    if order_type == "option_expiration":
        return "expiration"
    if order_type == "option_exercise":
        return "exercise"
    if "trailing" in order_type:
        return "trailing_stop"
    if "stop" in order_type:
        return "stop_loss"
    if order_type == "limit" and (
        _order_payload(record).get("parent_order_id")
        or record.client_order_id.startswith("leg-")
        or (signal is not None and signal.action in ("buy", "short"))
    ):
        return "take_profit"
    if signal is not None and signal.action in ("sell", "cover"):
        return "strategy_exit"
    return "other"


ET = ZoneInfo("America/New_York")


def _fee(record: OrderRecord) -> float:
    """Commission reported by the broker on the order (Alpaca stock orders have none)."""
    payload = _order_payload(record)
    return abs(
        as_float(
            payload.get("commission") or payload.get("fees") or (record.raw or {}).get("commission")
        )
    )


def _et_date(value: datetime) -> date:
    return value.astimezone(ET).date()


def mark_to_market(
    trades: list[dict[str, Any]],
    open_lots: list[dict[str, Any]],
    closes: dict[str, pd.Series] | None,
    prices: dict[str, float] | None,
    today: date | None = None,
) -> dict[str, Any]:
    """Daily strategy equity marked at session closes (see module docstring)."""
    closes = closes or {}
    prices = prices or {}
    today = today or datetime.now(ET).date()
    segments = []
    for trade in trades:
        exit_time = trade["exit_time"]
        segments.append(
            {
                "symbol": trade["symbol"],
                "qty": trade["qty"],
                "entry_price": trade["entry_price"],
                "sign": -1 if trade["side"] == "short" else 1,
                "mult": multiplier(trade["symbol"]),
                "entry_time": trade["entry_time"],
                "exit_time": exit_time,
                "entry_day": _et_date(trade["entry_time"]),
                "exit_day": _et_date(exit_time) if exit_time is not None else None,
                "pnl": trade["pnl"],
                "entry_fee": trade.get("entry_fee", 0.0),
            }
        )
    for lot in open_lots:
        segments.append(
            {
                "symbol": lot["symbol"],
                "qty": lot["qty"],
                "entry_price": lot["entry_price"],
                "sign": -1 if lot["side"] == "short" else 1,
                "mult": multiplier(lot["symbol"]),
                "entry_time": lot["entry_time"],
                "exit_time": None,
                "entry_day": _et_date(lot["entry_time"]),
                "exit_day": None,
                "pnl": 0.0,
                "entry_fee": lot.get("entry_fee", 0.0),
            }
        )
    if not segments:
        return {
            "curve": [],
            "capital_base": None,
            "max_drawdown_pct": None,
            "complete": True,
            "missing": [],
        }
    # Capital base: peak cost of simultaneously open lots.
    events = []
    for seg in segments:
        cost = seg["qty"] * seg["entry_price"] * seg["mult"]
        events.append((seg["entry_time"], 1, cost))
        if seg["exit_time"] is not None:
            events.append((seg["exit_time"], 0, -cost))
    running = peak = 0.0
    for _time, _order, delta in sorted(events, key=lambda item: (item[0], item[1])):
        running += delta
        peak = max(peak, running)
    base = peak
    start = min(seg["entry_day"] for seg in segments)
    event_days = {seg["entry_day"] for seg in segments} | {
        seg["exit_day"] for seg in segments if seg["exit_day"] is not None
    }
    end = today if open_lots else max(event_days)
    date_set = set(trading_dates(start, end)) | event_days
    dates = sorted(date_set)
    extra_today = False
    if open_lots and today not in date_set and prices:
        if not dates or today > dates[-1]:
            dates.append(today)
        else:
            extra_today = True

    close_lookup: dict[str, tuple[list[date], list[float]]] = {}
    for symbol in {seg["symbol"] for seg in segments}:
        series = closes.get(symbol)
        if series is not None and not series.empty:
            if not series.index.is_monotonic_increasing:
                series = series.sort_index(kind="mergesort")
            close_lookup[symbol] = (list(series.index), [float(v) for v in series.values])

    def _resolve_mark(symbol: str, day: date) -> tuple[float | None, bool]:
        if day == today and prices.get(symbol):
            return float(prices[symbol]), True
        pair = close_lookup.get(symbol)
        if pair is not None:
            close_dates, close_values = pair
            idx = bisect_right(close_dates, day) - 1
            if idx >= 0:
                return close_values[idx], close_dates[idx] == day
        return None, False

    def _evaluate_active(day: date, active_map: dict[str, Any]) -> tuple[float, bool]:
        unrealized, complete = 0.0, True
        for symbol, active_segs in active_map.items():
            mark, exact = _resolve_mark(symbol, day)
            if not exact:
                missing.add(symbol)
                complete = False
            segs = active_segs.values() if isinstance(active_segs, dict) else active_segs
            if mark is None:
                for seg in segs:
                    unrealized -= seg["entry_fee"]
            else:
                for seg in segs:
                    unrealized += (mark - seg["entry_price"]) * seg["qty"] * seg["sign"] * seg[
                        "mult"
                    ] - seg["entry_fee"]
        return unrealized, complete

    exits_by_day = sorted(
        ((seg["exit_day"], seg["pnl"]) for seg in segments if seg["exit_day"] is not None),
        key=lambda item: item[0],
    )
    entry_events: list[tuple[date, int, dict[str, Any]]] = []
    deact_events: list[tuple[date, int, str]] = []
    for seg_id, seg in enumerate(segments):
        if seg["exit_day"] is None or seg["entry_day"] < seg["exit_day"]:
            entry_events.append((seg["entry_day"], seg_id, seg))
            if seg["exit_day"] is not None:
                deact_events.append((seg["exit_day"], seg_id, seg["symbol"]))
    entry_events.sort(key=lambda item: item[0])
    deact_events.sort(key=lambda item: item[0])

    exit_idx = entry_idx = deact_idx = 0
    num_exits, num_entries, num_deacts = len(exits_by_day), len(entry_events), len(deact_events)
    realized = 0.0
    active_by_symbol: dict[str, dict[int, dict[str, Any]]] = defaultdict(dict)

    curve: list[dict[str, Any]] = []
    missing: set[str] = set()
    for day in dates:
        while exit_idx < num_exits and exits_by_day[exit_idx][0] <= day:
            realized += exits_by_day[exit_idx][1]
            exit_idx += 1
        while entry_idx < num_entries and entry_events[entry_idx][0] <= day:
            _, seg_id, seg = entry_events[entry_idx]
            active_by_symbol[seg["symbol"]][seg_id] = seg
            entry_idx += 1
        while deact_idx < num_deacts and deact_events[deact_idx][0] <= day:
            _, seg_id, symbol = deact_events[deact_idx]
            bucket = active_by_symbol.get(symbol)
            if bucket is not None:
                bucket.pop(seg_id, None)
                if not bucket:
                    del active_by_symbol[symbol]
            deact_idx += 1
        unrealized, complete = _evaluate_active(day, active_by_symbol)
        curve.append(
            {
                "date": day.isoformat(),
                "equity": base + realized + unrealized,
                "realized": realized,
                "unrealized": unrealized,
                "complete": complete,
            }
        )

    if extra_today:
        realized_today = sum(
            seg["pnl"]
            for seg in segments
            if seg["exit_day"] is not None and seg["exit_day"] <= today
        )
        active_today: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for seg in segments:
            if seg["entry_day"] <= today and (seg["exit_day"] is None or seg["exit_day"] > today):
                active_today[seg["symbol"]].append(seg)
        unrealized_today, complete_today = _evaluate_active(today, active_today)
        curve.append(
            {
                "date": today.isoformat(),
                "equity": base + realized_today + unrealized_today,
                "realized": realized_today,
                "unrealized": unrealized_today,
                "complete": complete_today,
            }
        )

    worst = 0.0
    high = base
    for point in curve:
        high = max(high, point["equity"])
        if high and high > 0:
            worst = min(worst, point["equity"] / high - 1)
    return {
        "curve": curve,
        "capital_base": base or None,
        "max_drawdown_pct": round(worst * 100, 3) if base else None,
        "complete": all(point["complete"] for point in curve),
        "missing": sorted(missing),
    }


_SIGNAL_QUERY_CHUNK_SIZE = 500


def _load_signals(db: Session, user_id: int, signal_ids: set[str]) -> dict[str, Any]:
    if not signal_ids:
        return {}
    ordered_ids = sorted(signal_ids)
    signals: dict[str, Any] = {}
    for offset in range(0, len(ordered_ids), _SIGNAL_QUERY_CHUNK_SIZE):
        chunk = ordered_ids[offset : offset + _SIGNAL_QUERY_CHUNK_SIZE]
        for row in db.execute(
            select(Signal.id, Signal.action, Signal.reason).where(
                Signal.user_id == user_id,
                Signal.id.in_(chunk),
            )
        ).all():
            signals[row.id] = row
    return signals


def _max_drawdown(values: Iterable[float]) -> float:
    peak, worst = 0.0, 0.0
    for value in values:
        peak = max(peak, value)
        worst = min(worst, value - peak)
    return worst


def strategy_performance(
    db: Session,
    user_id: int,
    prices: dict[str, float] | None = None,
    closes: dict[str, pd.Series] | None = None,
    *,
    account: str | None = None,
    strategy_id: str | None = None,
    include_details: bool = True,
    page: int | None = None,
    page_size: int | None = None,
) -> list[dict[str, Any]]:
    prices = prices or {}
    strategy_stmt = select(Strategy).where(
        Strategy.owner_user_id == user_id, Strategy.is_template.is_(False)
    )
    if strategy_id is not None:
        strategy_stmt = strategy_stmt.where(Strategy.id == strategy_id)
    strategies = {row.id: row for row in db.scalars(strategy_stmt).all()}

    position_stmt = select(StrategyPosition).where(StrategyPosition.user_id == user_id)
    if strategy_id is not None:
        position_stmt = position_stmt.where(StrategyPosition.strategy_id == strategy_id)
    owned: defaultdict[tuple[str, str], float] = defaultdict(float)
    for row in db.scalars(position_stmt).all():
        owned[(row.strategy_id, row.symbol.upper())] += abs(row.qty)

    statement = select(OrderRecord).where(
        OrderRecord.user_id == user_id,
        OrderRecord.strategy_id.is_not(None),
        OrderRecord.filled_qty > 0,
    )
    if strategy_id is not None:
        statement = statement.where(OrderRecord.strategy_id == strategy_id)
    if account is not None:
        statement = statement.where(
            (OrderRecord.account_scope == account)
            | (
                OrderRecord.account_scope.is_(None)
                if account.startswith("alpaca:paper:")
                else False
            )
        )
    records = db.scalars(statement).all()
    signal_ids = {record.signal_id for record in records if record.signal_id}
    signals = _load_signals(db, user_id, signal_ids)

    lots: dict[tuple[str, str], list] = defaultdict(list)
    trades: dict[str, list[dict[str, Any]]] = defaultdict(list)
    unmatched_sells: dict[str, float] = defaultdict(float)
    for record in sorted(
        records, key=lambda row: (_fill_time(row), bool(order_state.parent_id(row)), row.id)
    ):
        if record.strategy_id is None:
            continue
        strategy_key = record.strategy_id
        key = (strategy_key, record.symbol.upper())
        price = as_float(record.filled_avg_price)
        if price <= 0 and record.order_type not in ("option_expiration", "option_exercise"):
            continue
        signal = signals.get(record.signal_id) if record.signal_id else None
        short = signal is not None and signal.action in ("short", "cover")
        opening_side = "sell" if short else "buy"
        fee = _fee(record)
        if record.side == opening_side:
            lots[key].append(
                {
                    "qty": record.filled_qty,
                    "price": price,
                    "time": _fill_time(record),
                    "reason": signal.reason if signal else "",
                    "order_id": record.id,
                    "signal_id": record.signal_id,
                    "short": short,
                    "fee_per_unit": fee / record.filled_qty if record.filled_qty else 0.0,
                }
            )
            continue
        exit_fee_per_unit = fee / record.filled_qty if record.filled_qty else 0.0
        remaining = record.filled_qty
        kind = exit_kind(record, signal)
        sign = -1 if short else 1
        size = multiplier(record.symbol)
        parent = order_state.parent_id(record)
        linked = [lot for lot in lots[key] if lot["order_id"] == parent]
        if not linked and record.signal_id and (parent or record.purpose == "protective"):
            linked = [lot for lot in lots[key] if lot["signal_id"] == record.signal_id]
        # If the broker names a particular entry, never consume another lot
        # merely because that entry has already been exhausted.
        candidates = linked if parent or linked else list(lots[key])
        for lot in candidates:
            if remaining <= 1e-9:
                break
            qty = min(lot["qty"], remaining)
            fees = qty * (lot.get("fee_per_unit", 0.0) + exit_fee_per_unit)
            pnl = (price - lot["price"]) * qty * sign * size - fees
            trades[strategy_key].append(
                {
                    "symbol": record.symbol.upper(),
                    "qty": qty,
                    "side": "short" if short else "long",
                    "entry_time": lot["time"],
                    "entry_price": lot["price"],
                    "entry_reason": lot["reason"],
                    "exit_time": _fill_time(record),
                    "exit_price": price,
                    "exit_kind": kind,
                    "exit_label": EXIT_LABELS[kind],
                    "exit_reason": signal.reason
                    if signal and signal.action in ("sell", "cover")
                    else "",
                    "pnl": pnl,
                    "fees": fees,
                    "entry_fee": qty * lot.get("fee_per_unit", 0.0),
                    "pnl_pct": pnl / (qty * lot["price"] * size) * 100,
                    "holding_minutes": (_fill_time(record) - lot["time"]).total_seconds() / 60,
                    "entry_order_id": lot["order_id"],
                    "exit_order_id": record.id,
                }
            )
            lot["qty"] -= qty
            remaining -= qty
            if lot["qty"] <= 1e-9:
                lots[key].remove(lot)
        if remaining > 1e-9:
            unmatched_sells[strategy_key] += remaining

    open_by_strategy: dict[str, list[dict[str, Any]]] = defaultdict(list)
    cleared_by_strategy: dict[str, float] = defaultdict(float)
    unpriced_by_strategy: dict[str, float] = defaultdict(float)
    for sid, symbol in sorted(set(owned) | set(lots)):
        queue = lots[(sid, symbol)]
        held = owned.get((sid, symbol), 0.0)
        for lot in queue:
            # A historical adjustment can have no attributable exit.
            qty = min(lot["qty"], held)
            held -= qty
            if lot["qty"] - qty > 1e-9:
                cleared_by_strategy[sid] += lot["qty"] - qty
            if qty > 1e-9:
                mark = prices.get(symbol)
                sign = -1 if lot.get("short") else 1
                open_by_strategy[sid].append(
                    {
                        "symbol": symbol,
                        "qty": qty,
                        "side": "short" if lot.get("short") else "long",
                        "entry_price": lot["price"],
                        "entry_time": lot["time"],
                        "current_price": mark,
                        "entry_fee": qty * lot["fee_per_unit"],
                        "unrealized_pnl": (
                            (mark - lot["price"]) * qty * sign * multiplier(symbol)
                            - qty * lot["fee_per_unit"]
                        )
                        if mark
                        else None,
                    }
                )
        if held > 1e-9:
            unpriced_by_strategy[sid] += held

    result = []
    for sid in set(strategies) | set(trades) | set(open_by_strategy) | set(unpriced_by_strategy):
        strategy = strategies.get(sid)
        rows = sorted(trades.get(sid, []), key=lambda item: item["exit_time"])
        open_rows = open_by_strategy.get(sid, [])
        if (
            not rows
            and not open_rows
            and not unpriced_by_strategy.get(sid)
            and not (strategy and strategy.enabled)
        ):
            continue
        wins = [row["pnl"] for row in rows if row["pnl"] > 0]
        losses = [row["pnl"] for row in rows if row["pnl"] <= 0]
        cumulative = 0.0
        peak = 0.0
        realized_drawdown = 0.0
        for trade in rows:
            cumulative += trade["pnl"]
            peak = max(peak, cumulative)
            realized_drawdown = min(realized_drawdown, cumulative - peak)
        current_complete = not unpriced_by_strategy.get(sid) and all(
            row["unrealized_pnl"] is not None for row in open_rows
        )
        reconciled = not (cleared_by_strategy.get(sid) or unmatched_sells.get(sid))
        unrealized = sum(row["unrealized_pnl"] for row in open_rows) if current_complete else None
        realized = sum(row["pnl"] for row in rows)
        mtm = mark_to_market(rows, open_rows, closes, prices)
        item: dict[str, Any] = {
            "strategy_id": sid,
            "name": strategy.name if strategy else sid,
            "enabled": bool(strategy and strategy.enabled),
            "symbols": (strategy.definition or {}).get("symbols", []) if strategy else [],
            "realized_pnl": realized,
            "unrealized_pnl": unrealized,
            "total_pnl": realized + unrealized if unrealized is not None and reconciled else None,
            "trades": len(rows),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": len(wins) / len(rows) * 100 if rows else None,
            "profit_factor": sum(wins) / abs(sum(losses)) if losses and sum(losses) < 0 else None,
            "max_drawdown": realized_drawdown,
            "realized_max_drawdown": realized_drawdown,
            "mtm_max_drawdown_pct": mtm["max_drawdown_pct"],
            "valuation_complete": mtm["complete"] and current_complete and reconciled,
            "open_lot_count": len(open_rows),
        }
        if not include_details:
            result.append(item)
            continue
        by_exit: dict[str, dict[str, float]] = {}
        for trade in rows:
            bucket = by_exit.setdefault(trade["exit_label"], {"count": 0, "pnl": 0.0})
            bucket["count"] += 1
            bucket["pnl"] += trade["pnl"]
        ordered_trades = list(reversed(rows))
        total_trades = len(ordered_trades)
        if page is not None and page_size is not None:
            start = (page - 1) * page_size
            trade_list = ordered_trades[start : start + page_size]
            total_pages = max(1, (total_trades + page_size - 1) // page_size)
        else:
            trade_list = ordered_trades
            total_pages = None
        item.update(
            {
                "avg_win": sum(wins) / len(wins) if wins else None,
                "avg_loss": sum(losses) / len(losses) if losses else None,
                "capital_base": mtm["capital_base"],
                "mtm_curve": mtm["curve"],
                "unpriced_owned_qty": unpriced_by_strategy.get(sid, 0.0),
                "valuation_missing": mtm["missing"],
                "fees": sum(row.get("fees", 0.0) for row in rows)
                + sum(lot["entry_fee"] for lot in open_rows),
                "avg_holding_minutes": sum(row["holding_minutes"] for row in rows) / len(rows)
                if rows
                else None,
                "exit_breakdown": by_exit,
                "trade_list": trade_list,
                "total_trades": total_trades,
                "open_lots": open_rows,
                "ownership_cleared_qty": cleared_by_strategy.get(sid, 0.0),
                "unmatched_sell_qty": unmatched_sells.get(sid, 0.0),
                "diagnosis": diagnose(rows, by_exit, open_rows),
                "first_trade_at": rows[0]["entry_time"] if rows else None,
            }
        )
        if total_pages is not None:
            item["page"] = page
            item["page_size"] = page_size
            item["total_pages"] = total_pages
        result.append(item)
    return sorted(
        result,
        key=lambda item: (item["total_pnl"] is not None, item["total_pnl"] or 0),
        reverse=True,
    )


def diagnose(
    rows: list[dict[str, Any]],
    by_exit: dict[str, dict[str, float]],
    open_rows: list[dict[str, Any]],
) -> list[str]:
    """Plain-language observations derived only from the strategy's own fills."""
    if not rows:
        return ["尚无已平仓交易，暂时无法判断盈亏来源。"] + (
            ["当前有未平仓持仓，收益仍未实现。"] if open_rows else []
        )
    notes = []
    total = sum(row["pnl"] for row in rows)
    if len(rows) < 10:
        notes.append(f"只有 {len(rows)} 笔已平仓交易，样本太少，结果偶然性很大。")
    worst = min(by_exit.items(), key=lambda item: item[1]["pnl"])
    if worst[1]["pnl"] < 0:
        notes.append(
            f"亏损主要来自“{worst[0]}”：{int(worst[1]['count'])} 笔，合计 {worst[1]['pnl']:,.2f} 美元。"
        )
    if "止盈" not in by_exit and any(label in by_exit for label in ("止损", "移动止损")):
        notes.append("止盈从未成交而止损已触发，止盈目标可能设得太远，或止损太近。")
    wins = [row["pnl"] for row in rows if row["pnl"] > 0]
    losses = [row["pnl"] for row in rows if row["pnl"] <= 0]
    if wins and losses and abs(sum(losses) / len(losses)) > sum(wins) / len(wins) * 1.5:
        notes.append("平均亏损明显大于平均盈利，即使胜率尚可也难以赚钱。")
    quick = [row for row in rows if row["holding_minutes"] < 60]
    if len(quick) >= max(3, len(rows) // 2) and sum(row["pnl"] for row in quick) < 0:
        notes.append("一半以上交易持仓不到 1 小时且合计亏损，可能频繁被短期波动扫出。")
    notes.append(
        f"已平仓合计 {'盈利' if total > 0 else '亏损'} {abs(total):,.2f} 美元（已扣除券商回报的佣金，模拟盘成交）。"
    )
    return notes
