from __future__ import annotations

import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from app.schemas import PriceGuard, RuleDefinition

from .entry_decision import (
    EntryBook,
    EntryLimits,
    decide_entry,
    entry_eligibility,
)
from .indicators import atr, ensure_frame
from .rules import evaluate_tree, required_history


@dataclass(slots=True)
class Position:
    symbol: str
    qty: float
    average_price: float
    entry_time: pd.Timestamp
    additions: int = 1
    stop_price: float | None = None
    take_price: float | None = None
    trailing_value: float | None = None
    trailing_mode: str | None = None
    high_water: float = 0
    entry_fees: float = 0
    short: bool = False
    entry_bar: pd.Timestamp | None = None
    # A limit entry filled inside its bar (the open did not reach the limit).
    entry_intrabar: bool = False
    entry_limit: float | None = None
    entry_bar_index: int | None = None


@dataclass(slots=True)
class PreparedSymbolMarket:
    frame: pd.DataFrame
    index: pd.DatetimeIndex
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    data_feed: Any
    positions: np.ndarray


@dataclass(slots=True)
class PreparedMarketWindow:
    symbols: dict[str, PreparedSymbolMarket]
    timestamps: tuple[pd.Timestamp, ...]
    timestamp_isos: tuple[str, ...]
    session_dates: tuple[Any, ...]
    weekdays: tuple[int, ...]
    benchmark_frame: pd.DataFrame | None = None
    indicator_caches: dict[str, dict[Any, Any]] = field(default_factory=dict)
    tree_caches: dict[str, dict[str, np.ndarray]] = field(default_factory=dict)
    atr_caches: dict[str, dict[int, np.ndarray]] = field(default_factory=dict)
    weekday_caches: dict[frozenset[int], tuple[bool, ...]] = field(default_factory=dict)
    benchmark_curves: dict[float, list[dict[str, Any]]] = field(default_factory=dict)

    def get_weekday_allowed(self, weekdays: list[int]) -> tuple[bool, ...]:
        allowed = frozenset(weekdays)
        cached = self.weekday_caches.get(allowed)
        if cached is None:
            cached = tuple(day in allowed for day in self.weekdays)
            self.weekday_caches[allowed] = cached
        return cached

    def get_benchmark_curve(self, initial_cash: float) -> list[dict[str, Any]]:
        if self.benchmark_frame is None:
            return []
        key = float(initial_cash)
        cached = self.benchmark_curves.get(key)
        if cached is None:
            cached = build_benchmark_curve(
                self.benchmark_frame,
                key,
                self.timestamps,
                normalized=True,
            )
            self.benchmark_curves[key] = cached
        return cached


@dataclass(slots=True)
class _SymbolSignals:
    entry: np.ndarray
    exit: np.ndarray
    stop_atr: np.ndarray | None
    take_atr: np.ndarray | None


@dataclass(slots=True)
class PreparedSignals:
    symbol_signals: dict[str, _SymbolSignals]
    weekday_allowed: tuple[bool, ...]


@dataclass(slots=True)
class _SymbolData:
    frame: pd.DataFrame
    index: pd.DatetimeIndex
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    entry: np.ndarray
    exit: np.ndarray
    stop_atr: np.ndarray | None
    take_atr: np.ndarray | None
    data_feed: Any
    positions: np.ndarray


@dataclass(slots=True)
class PendingAction:
    symbol: str
    action: str
    created_at: pd.Timestamp
    limit_price: float | None = None
    stop_atr: float | None = None
    take_atr: float | None = None
    session_date: Any = None
    score: float = 0.0
    event: dict[str, Any] | None = None


@dataclass
class BacktestResult:
    metrics: dict[str, Any]
    equity_curve: list[dict[str, Any]]
    benchmark_curve: list[dict[str, Any]]
    trades: list[dict[str, Any]]
    decisions: list[dict[str, Any]] = field(default_factory=list)
    intrabar_windows: list[dict[str, Any]] = field(default_factory=list)
    year_marks: dict[int, tuple[float, float | None]] = field(default_factory=dict)


# Fill-model identity recorded in every experiment snapshot.
FILL_MODEL_VERSION = "bar-fill-v4"
# Minute bars may only resolve this many ambiguous bars per run.
MAX_INTRABAR_RESOLUTIONS = 60
TIMEFRAME_DELTA = {
    "5Min": pd.Timedelta("5min"),
    "15Min": pd.Timedelta("15min"),
    "30Min": pd.Timedelta("30min"),
    "1Hour": pd.Timedelta("1h"),
    "1Day": pd.Timedelta("1D"),
}
IntrabarResolver = Callable[[str, pd.Timestamp, pd.Timestamp], "pd.DataFrame | None"]


MAX_CHART_POINTS = 1200


def _price_guard(
    entry_price: float, guard: PriceGuard | None, atr_value: float | None, side: str
) -> float | None:
    if guard is None:
        return None
    if guard.mode == "percent":
        distance = entry_price * guard.value / 100
    else:
        if atr_value is None or math.isnan(atr_value):
            return None
        distance = atr_value * guard.value
    return entry_price - distance if side == "stop" else entry_price + distance


def signal_score(frame: pd.DataFrame, bar_index: int, lookback: int) -> float:
    """Rate of change used by the ``score`` allocation mode (higher first)."""
    if bar_index < lookback:
        return 0.0
    base = float(frame["close"].iloc[bar_index - lookback])
    value = float(frame["close"].iloc[bar_index])
    return value / base - 1 if base > 0 else 0.0


def resolve_intrabar(
    fine: pd.DataFrame | None,
    *,
    short: bool,
    stop: float | None,
    take: float | None,
    entry_limit: float | None,
) -> str | None:
    """Walk finer bars in time order; return ``stop``, ``take``, ``none`` or ``None``.

    ``entry_limit`` is set when the position was opened by a limit fill inside
    the bar being resolved. Ambiguity inside a minute is still ambiguity.
    """
    if fine is None or fine.empty:
        return None
    if not fine.index.is_unique or fine[["high", "low"]].isna().any().any():
        return None
    filled = entry_limit is None
    uncertain_take = False
    for _, row in fine.sort_index().iterrows():
        high, low = float(row["high"]), float(row["low"])
        fill_bar = False
        if not filled and entry_limit is not None:
            touched = high >= entry_limit if short else low <= entry_limit
            if not touched:
                continue
            filled, fill_bar = True, True
        stop_hit = stop is not None and (high >= stop if short else low <= stop)
        take_hit = take is not None and (low <= take if short else high >= take)
        if stop_hit and (take_hit or uncertain_take):
            return None
        if stop_hit:
            return "stop"
        if take_hit and fill_bar:
            uncertain_take = True
        if take_hit and not fill_bar:
            return "take"
    return "none" if filled and not uncertain_take else None


def _readonly_array(values: np.ndarray) -> np.ndarray:
    arr = np.array(values, copy=True)
    arr.setflags(write=False)
    return arr


def _canonical_tree_key(node: Any) -> str:
    payload = node.model_dump(mode="json") if hasattr(node, "model_dump") else node
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def prepare_market_window(
    bars_by_symbol: dict[str, pd.DataFrame],
    *,
    start: Any = None,
    benchmark: pd.DataFrame | None = None,
    initial_cash: float | None = None,
) -> PreparedMarketWindow:
    frames: dict[str, pd.DataFrame] = {}
    for symbol, raw in bars_by_symbol.items():
        frame = ensure_frame(raw)
        if frame.empty:
            continue
        frames[symbol] = frame

    if not frames:
        raise ValueError("没有可用于回测的K线数据")

    frame_list = list(frames.values())
    timeline = frame_list[0].index
    for frame in frame_list[1:]:
        timeline = timeline.union(frame.index)
    timeline = timeline.sort_values()
    if start is not None:
        timeline = timeline[timeline >= pd.Timestamp(start)]
    if timeline.empty:
        raise ValueError("回测区间没有K线数据")

    if isinstance(timeline, pd.DatetimeIndex):
        ny_timeline = (
            timeline.tz_convert("America/New_York") if timeline.tz is not None else timeline
        )
        session_dates = tuple(ny_timeline.date.tolist())
        weekdays = tuple(int(w) for w in ny_timeline.weekday)
        timestamps = tuple(timeline.tolist())
    else:
        timestamps = tuple(pd.Timestamp(ts) for ts in timeline)
        session_dates = tuple(
            (ts.tz_convert("America/New_York") if ts.tzinfo else ts).date() for ts in timestamps
        )
        weekdays = tuple(d.weekday() for d in session_dates)
    timestamp_isos = tuple(ts.isoformat() for ts in timestamps)

    symbols: dict[str, PreparedSymbolMarket] = {}
    for symbol, frame in frames.items():
        symbols[symbol] = PreparedSymbolMarket(
            frame=frame,
            index=frame.index,
            open=_readonly_array(frame["open"].to_numpy(dtype=np.float64, copy=False)),
            high=_readonly_array(frame["high"].to_numpy(dtype=np.float64, copy=False)),
            low=_readonly_array(frame["low"].to_numpy(dtype=np.float64, copy=False)),
            close=_readonly_array(frame["close"].to_numpy(dtype=np.float64, copy=False)),
            data_feed=frame.attrs.get("data_feed"),
            positions=_readonly_array(frame.index.get_indexer(timeline)),
        )

    benchmark_frame: pd.DataFrame | None = None
    if benchmark is not None and not benchmark.empty:
        normalized_benchmark = ensure_frame(benchmark)
        if not normalized_benchmark.empty:
            benchmark_frame = normalized_benchmark

    window = PreparedMarketWindow(
        symbols=symbols,
        timestamps=timestamps,
        timestamp_isos=timestamp_isos,
        session_dates=session_dates,
        weekdays=weekdays,
        benchmark_frame=benchmark_frame,
        indicator_caches={symbol: {} for symbol in symbols},
        tree_caches={symbol: {} for symbol in symbols},
        atr_caches={symbol: {} for symbol in symbols},
    )
    if benchmark_frame is not None and initial_cash is not None:
        window.get_benchmark_curve(initial_cash)
    return window


def prepare_backtest_signals(
    definition: RuleDefinition,
    prepared_window: PreparedMarketWindow,
) -> PreparedSignals:
    entry_key = _canonical_tree_key(definition.entry)
    exit_key = _canonical_tree_key(definition.exit)
    stop_guard = definition.order.stop_loss
    take_guard = definition.order.take_profit
    stop_period = (
        int(stop_guard.atr_period) if stop_guard is not None and stop_guard.mode == "atr" else None
    )
    take_period = (
        int(take_guard.atr_period) if take_guard is not None and take_guard.mode == "atr" else None
    )

    symbol_signals: dict[str, _SymbolSignals] = {}
    for symbol, market in prepared_window.symbols.items():
        ind_cache = prepared_window.indicator_caches.setdefault(symbol, {})
        tree_cache = prepared_window.tree_caches.setdefault(symbol, {})
        atr_cache = prepared_window.atr_caches.setdefault(symbol, {})

        entry_arr = tree_cache.get(entry_key)
        if entry_arr is None:
            entry_series = evaluate_tree(
                market.frame, definition.entry, normalized=True, cache=ind_cache
            )
            entry_arr = _readonly_array(entry_series.fillna(False).to_numpy(dtype=bool, copy=False))
            tree_cache[entry_key] = entry_arr

        exit_arr = tree_cache.get(exit_key)
        if exit_arr is None:
            exit_series = evaluate_tree(
                market.frame, definition.exit, normalized=True, cache=ind_cache
            )
            exit_arr = _readonly_array(exit_series.fillna(False).to_numpy(dtype=bool, copy=False))
            tree_cache[exit_key] = exit_arr

        stop_atr_arr: np.ndarray | None = None
        if stop_period is not None:
            stop_atr_arr = atr_cache.get(stop_period)
            if stop_atr_arr is None:
                stop_atr_arr = _readonly_array(
                    atr(market.frame, stop_period).to_numpy(dtype=np.float64, copy=False)
                )
                atr_cache[stop_period] = stop_atr_arr

        take_atr_arr: np.ndarray | None = None
        if take_period is not None:
            take_atr_arr = atr_cache.get(take_period)
            if take_atr_arr is None:
                take_atr_arr = _readonly_array(
                    atr(market.frame, take_period).to_numpy(dtype=np.float64, copy=False)
                )
                atr_cache[take_period] = take_atr_arr

        symbol_signals[symbol] = _SymbolSignals(
            entry=entry_arr,
            exit=exit_arr,
            stop_atr=stop_atr_arr,
            take_atr=take_atr_arr,
        )

    weekday_allowed = prepared_window.get_weekday_allowed(definition.schedule.weekdays)
    return PreparedSignals(symbol_signals=symbol_signals, weekday_allowed=weekday_allowed)


def run_backtest(
    definition: RuleDefinition,
    bars_by_symbol: dict[str, pd.DataFrame],
    initial_cash: float = 100_000,
    slippage_bps: float = 5,
    commission: float = 0,
    benchmark: pd.DataFrame | None = None,
    *,
    start: Any = None,
    risk_settings: dict[str, Any] | None = None,
    fractionable: bool = True,
    intrabar: str = "conservative",
    intrabar_resolver: IntrabarResolver | None = None,
    prepared_window: PreparedMarketWindow | None = None,
    prepared_signals: PreparedSignals | None = None,
) -> BacktestResult:
    """Simulate ``definition`` on completed bars.

    ``intrabar`` decides bars whose high/low order is unknown (stop and take
    both touched, or a take touched in the bar where a limit entry filled):
    ``conservative`` assumes the worse order, ``optimistic`` the better one.
    ``intrabar_resolver`` may return finer bars for such a bar; when it does
    the real order is used instead and the event counts as resolved.
    """
    if intrabar not in {"conservative", "optimistic"}:
        raise ValueError("intrabar must be conservative or optimistic")
    required_bars = max(definition.warmup_bars, required_history(definition))
    limits = risk_settings or {}
    loss_limit = limits.get("max_daily_loss_pct")
    drawdown_limit = limits.get("max_intraday_drawdown_pct")
    entry_limits = EntryLimits(
        global_symbol_pct=limits.get("max_symbol_pct") or 100,
        strategy_symbol_pct=definition.risk.max_symbol_pct,
        total_exposure_pct=limits.get("max_total_exposure_pct") or 100,
        max_positions=min(definition.risk.max_positions, limits.get("max_positions") or 30),
    )
    allocation = definition.position.allocation
    bar_delta = TIMEFRAME_DELTA[definition.timeframe]

    market_window = (
        prepared_window
        if prepared_window is not None
        else prepare_market_window(
            bars_by_symbol,
            start=start,
            benchmark=benchmark,
            initial_cash=initial_cash,
        )
    )
    signals = (
        prepared_signals
        if prepared_signals is not None
        else prepare_backtest_signals(definition, market_window)
    )

    timestamps = market_window.timestamps
    timestamp_isos = market_window.timestamp_isos
    session_dates = market_window.session_dates
    weekday_allowed = signals.weekday_allowed

    symbol_data: dict[str, _SymbolData] = {}
    for symbol, market in market_window.symbols.items():
        sig = signals.symbol_signals[symbol]
        symbol_data[symbol] = _SymbolData(
            frame=market.frame,
            index=market.index,
            open=market.open,
            high=market.high,
            low=market.low,
            close=market.close,
            entry=sig.entry,
            exit=sig.exit,
            stop_atr=sig.stop_atr,
            take_atr=sig.take_atr,
            data_feed=market.data_feed,
            positions=market.positions,
        )
    symbol_items = list(symbol_data.items())

    cash = float(initial_cash)
    positions: dict[str, Position] = {}
    pending: dict[str, PendingAction] = {}
    last_entry_fill: dict[str, int] = {}
    trades: list[dict[str, Any]] = []
    decisions: list[dict[str, Any]] = []
    intrabar_windows: list[dict[str, Any]] = []
    intrabar_stats = {"ambiguous": 0, "resolved": 0}
    equity_points: list[dict[str, Any]] = []
    exposure_points: list[float] = []
    mark_prices: dict[str, float] = {}
    slippage = slippage_bps / 10_000
    session_date = None
    day_start_equity = initial_cash
    day_high_equity = initial_cash
    halted = False
    short = definition.is_short
    sign = -1 if short else 1
    score_lookback = definition.position.score_lookback
    is_limit_order = definition.order.type == "limit"
    limit_mult = 1 + (1 if short else -1) * definition.order.limit_offset_bps / 10_000
    is_intraday = definition.timeframe != "1Day"
    allow_pyramiding = definition.position.allow_pyramiding
    is_day_tif = definition.order.time_in_force == "day"

    def check_account_risk():
        nonlocal day_high_equity, halted
        equity = current_equity()
        if equity <= 0:
            halted = True
            return True
        day_high_equity = max(day_high_equity, equity)
        if (loss_limit is not None and (1 - equity / day_start_equity) * 100 >= loss_limit) or (
            drawdown_limit is not None and (1 - equity / day_high_equity) * 100 >= drawdown_limit
        ):
            halted = True
        return halted

    def current_equity() -> float:
        value = cash
        for symbol, position in positions.items():
            mark = mark_prices.get(symbol, position.average_price)
            value += sign * position.qty * mark
        return value

    def gross_exposure() -> float:
        return sum(
            position.qty * mark_prices.get(symbol, position.average_price)
            for symbol, position in positions.items()
        )

    def record(event: dict[str, Any]) -> dict[str, Any]:
        event["data_feed"] = symbol_data[event["symbol"]].data_feed
        decisions.append(event)
        return event

    def close_position(
        symbol: str,
        timestamp: pd.Timestamp,
        price: float,
        reason: str,
        intrabar_tag: str | None = None,
        *,
        exit_bar_index: int | None = None,
        timestamp_iso: str | None = None,
    ) -> None:
        nonlocal cash
        position = positions.pop(symbol)
        if position.short:
            # Buy to cover at a worse (higher) price; proceeds were credited at entry.
            exit_price = price * (1 + slippage)
            cash -= position.qty * exit_price + commission
            pnl = (
                position.qty * (position.average_price - exit_price)
                - position.entry_fees
                - commission
            )
            return_pct = (1 - exit_price / position.average_price) * 100
        else:
            exit_price = price * (1 - slippage)
            proceeds = position.qty * exit_price - commission
            cash += proceeds
            cost = position.qty * position.average_price + position.entry_fees
            pnl = proceeds - cost
            return_pct = (exit_price / position.average_price - 1) * 100
        if exit_bar_index is not None and position.entry_bar_index is not None:
            bars_held = max(1, exit_bar_index - position.entry_bar_index + 1)
        else:
            idx = symbol_data[symbol].index
            start_pos = (
                position.entry_bar_index
                if position.entry_bar_index is not None
                else int(idx.searchsorted(position.entry_time, side="left"))
            )
            bars_held = max(1, int(idx.searchsorted(timestamp, side="right")) - start_pos)
        trades.append(
            {
                "symbol": symbol,
                **({"side": "short"} if position.short else {}),
                "entry_time": position.entry_time.isoformat(),
                "exit_time": timestamp_iso if timestamp_iso is not None else timestamp.isoformat(),
                "qty": round(position.qty, 6),
                "entry_price": round(position.average_price, 4),
                "exit_price": round(exit_price, 4),
                "pnl": round(pnl, 2),
                "return_pct": round(return_pct, 3),
                "reason": reason,
                **({"intrabar": intrabar_tag} if intrabar_tag else {}),
                "bars_held": bars_held,
            }
        )

    for timeline_index in range(len(timestamps)):
        timestamp = timestamps[timeline_index]
        timestamp_iso = timestamp_isos[timeline_index]
        current_session_date = session_dates[timeline_index]
        is_trading_weekday = weekday_allowed[timeline_index]
        if current_session_date != session_date:
            session_date = current_session_date
            day_start_equity = current_equity()
            day_high_equity = day_start_equity
        active_bars: dict[str, int] = {}
        # Pending orders execute at the current open. Existing positions are
        # marked to that open for sizing, avoiding both repeated history scans
        # and accidental use of the current bar's future close.
        for symbol, data in symbol_items:
            bar_idx = int(data.positions[timeline_index])
            if bar_idx >= 0:
                active_bars[symbol] = bar_idx
                mark_prices[symbol] = float(data.open[bar_idx])
        check_account_risk()

        # Exits execute first so freed cash is visible to entries on the same open;
        # entries then follow the strategy's allocation order (checklist 07).
        if pending:
            exits = [item for item in pending.items() if item[1].action == "exit"]
            entries = [item for item in pending.items() if item[1].action == "entry"]
            for symbol, action in exits:
                if symbol not in active_bars or timestamp <= action.created_at:
                    continue
                bar_idx = active_bars[symbol]
                if symbol in positions:
                    close_position(
                        symbol,
                        timestamp,
                        float(symbol_data[symbol].open[bar_idx]),
                        "规则离场",
                        exit_bar_index=bar_idx,
                        timestamp_iso=timestamp_iso,
                    )
                    if action.event is not None:
                        action.event.update(
                            status="filled",
                            fill_time=timestamp_iso,
                            fill_price=trades[-1]["exit_price"],
                            qty=trades[-1]["qty"],
                            approved_qty=trades[-1]["qty"],
                            fees=commission,
                        )
                elif action.event is not None:
                    action.event.update(status="cancelled", reason="持仓已被保护单平仓")
                pending.pop(symbol, None)
            if entries:
                if allocation == "score":
                    entries.sort(key=lambda item: (-item[1].score, item[0]))
                ready = [
                    item
                    for item in entries
                    if item[0] in active_bars and timestamp > item[1].created_at
                ]
                budget_cap = None
                if allocation == "budget_split" and ready:
                    equity_now = current_equity()
                    available = (
                        max(0, equity_now - gross_exposure()) if short else max(0, cash)
                    ) - commission * len(ready)
                    budget_cap = max(0.0, available) / len(ready)
                for rank, (symbol, action) in enumerate(entries, start=1):
                    if symbol not in active_bars or timestamp <= action.created_at:
                        continue
                    bar_idx = active_bars[symbol]
                    event = action.event if action.event is not None else {}
                    event["priority_rank"] = rank
                    if halted or not is_trading_weekday:
                        event.update(
                            status="cancelled",
                            reason="熔断后撤销未成交入场" if halted else "非交易日",
                        )
                        pending.pop(symbol, None)
                        continue
                    if symbol in positions and not allow_pyramiding:
                        event.update(status="cancelled", reason="已有持仓且未允许加仓")
                        pending.pop(symbol, None)
                        continue
                    data = symbol_data[symbol]
                    bar_open = float(data.open[bar_idx])
                    intrabar_fill = False
                    if action.limit_price is not None:
                        if (
                            is_day_tif
                            and action.session_date is not None
                            and session_date != action.session_date
                        ):
                            event.update(status="expired", reason="当日限价单未成交，已到期")
                            pending.pop(symbol, None)
                            continue
                        if action.session_date is None:
                            action.session_date = session_date
                        if short:
                            if float(data.high[bar_idx]) < action.limit_price:
                                continue
                            raw_fill = max(bar_open, action.limit_price)
                            intrabar_fill = bar_open < action.limit_price
                        else:
                            if float(data.low[bar_idx]) > action.limit_price:
                                continue
                            raw_fill = min(bar_open, action.limit_price)
                            intrabar_fill = bar_open > action.limit_price
                    else:
                        raw_fill = bar_open
                    fill = raw_fill * (1 - slippage if short else 1 + slippage)
                    if action.limit_price is not None:
                        fill = (
                            max(fill, action.limit_price)
                            if short
                            else min(fill, action.limit_price)
                        )
                    equity = current_equity()
                    stop = _price_guard(
                        fill,
                        definition.order.stop_loss,
                        action.stop_atr,
                        "take" if short else "stop",
                    )
                    take = _price_guard(
                        fill,
                        definition.order.take_profit,
                        action.take_atr,
                        "stop" if short else "take",
                    )
                    if (definition.order.stop_loss and (stop is None or stop <= 0)) or (
                        definition.order.take_profit and (take is None or take <= 0)
                    ):
                        event.update(status="rejected", reason="保护价无效")
                        pending.pop(symbol, None)
                        continue
                    buying_power = (
                        max(0, equity - gross_exposure() - commission)
                        if short
                        else max(0, cash - commission)
                    )
                    book = EntryBook(
                        equity=equity,
                        buying_power=buying_power,
                        symbol_value=positions[symbol].qty * fill if symbol in positions else 0.0,
                        total_exposure=gross_exposure(),
                        active_symbols=frozenset(positions),
                    )
                    decision = decide_entry(
                        definition,
                        symbol=symbol,
                        price=fill,
                        stop=stop,
                        book=book,
                        limits=entry_limits,
                        fractionable=fractionable,
                        budget_cap=budget_cap,
                    )
                    event.update(decision.as_payload())
                    event.update(equity=equity, stop_price=stop, take_price=take)
                    if not decision.allowed:
                        event["status"] = "rejected"
                        pending.pop(symbol, None)
                        continue
                    qty = decision.approved_qty
                    cash += (qty * fill - commission) if short else -(qty * fill + commission)
                    event.update(
                        status="filled",
                        fill_time=timestamp_iso,
                        fill_price=round(fill, 4),
                        qty=round(qty, 6),
                        fees=commission,
                    )
                    if symbol in positions:
                        old = positions[symbol]
                        total_qty = old.qty + qty
                        old.average_price = (old.average_price * old.qty + fill * qty) / total_qty
                        old.qty = total_qty
                        old.additions += 1
                        old.stop_price = stop
                        old.take_price = take
                        old.entry_fees += commission
                        old.entry_bar = timestamp
                        old.entry_intrabar = intrabar_fill
                        old.entry_limit = action.limit_price if intrabar_fill else None
                    else:
                        trailing = definition.order.trailing_stop
                        positions[symbol] = Position(
                            symbol=symbol,
                            qty=qty,
                            average_price=fill,
                            entry_time=timestamp,
                            stop_price=stop,
                            take_price=take,
                            trailing_value=trailing.value if trailing else None,
                            trailing_mode=trailing.mode if trailing else None,
                            high_water=fill,
                            entry_fees=commission,
                            short=short,
                            entry_bar=timestamp,
                            entry_intrabar=intrabar_fill,
                            entry_limit=action.limit_price if intrabar_fill else None,
                            entry_bar_index=bar_idx,
                        )
                    last_entry_fill[symbol] = bar_idx
                    pending.pop(symbol, None)

        # Protective exits.  When the bar's high/low order matters and is
        # unknown, the ``intrabar`` mode decides (or finer bars resolve it).
        if positions:
            for symbol, position in list(positions.items()):
                if symbol not in active_bars:
                    continue
                bar_idx = active_bars[symbol]
                data = symbol_data[symbol]
                high = float(data.high[bar_idx])
                low = float(data.low[bar_idx])
                open_ = float(data.open[bar_idx])
                # Only the previous bar's high-water mark is known at this open.
                # Raising the trailing stop with this bar's high applies to the next bar.
                trailing_price = None
                if position.trailing_value is not None:
                    if position.trailing_mode == "percent":
                        trailing_price = position.high_water * (1 - position.trailing_value / 100)
                    else:
                        trailing_price = position.high_water - position.trailing_value
                if position.short:
                    stop_level = position.stop_price
                    stop_hit = stop_level is not None and high >= stop_level
                    take_hit = position.take_price is not None and low <= position.take_price
                    stop_fill = (
                        max(open_, stop_level) if stop_hit and stop_level is not None else None
                    )
                    take_fill = (
                        min(open_, position.take_price)
                        if take_hit and position.take_price is not None
                        else None
                    )
                    stop_label = "止损"
                else:
                    candidates = [
                        value
                        for value in [position.stop_price, trailing_price]
                        if value is not None
                    ]
                    stop_level = max(candidates) if candidates else None
                    stop_hit = stop_level is not None and low <= stop_level
                    take_hit = position.take_price is not None and high >= position.take_price
                    stop_fill = (
                        min(open_, stop_level) if stop_hit and stop_level is not None else None
                    )
                    take_fill = (
                        max(open_, position.take_price)
                        if take_hit and position.take_price is not None
                        else None
                    )
                    stop_label = "止损/移动止损"
                entry_bar_fill = position.entry_bar == timestamp and position.entry_intrabar
                if entry_bar_fill and take_hit:
                    take_fill = position.take_price
                # An open beyond a level is a gap: that exit happened first, no ambiguity.
                gap_stop = stop_hit and stop_fill == open_
                gap_take = take_hit and take_fill == open_ and not entry_bar_fill
                ambiguous = (not gap_stop and not gap_take) and (
                    (stop_hit and take_hit) or (entry_bar_fill and take_hit)
                )
                outcome = "stop" if stop_hit else ("take" if take_hit else "none")
                tag = None
                if ambiguous:
                    intrabar_stats["ambiguous"] += 1
                    window = {
                        "symbol": symbol,
                        "start": timestamp_iso,
                        "end": (timestamp + bar_delta).isoformat(),
                    }
                    resolved = None
                    if (
                        intrabar_resolver is not None
                        and intrabar_stats["resolved"] < MAX_INTRABAR_RESOLUTIONS
                    ):
                        fine = intrabar_resolver(symbol, timestamp, timestamp + bar_delta)
                        if (
                            fine is not None
                            and not fine.empty
                            and math.isclose(float(fine["high"].max()), high, abs_tol=1e-6)
                            and math.isclose(float(fine["low"].min()), low, abs_tol=1e-6)
                            and math.isclose(float(fine["open"].iloc[0]), open_, abs_tol=1e-6)
                            and math.isclose(
                                float(fine["close"].iloc[-1]),
                                float(data.close[bar_idx]),
                                abs_tol=1e-6,
                            )
                        ):
                            resolved = resolve_intrabar(
                                fine,
                                short=position.short,
                                stop=stop_level if stop_hit else None,
                                take=position.take_price if take_hit else None,
                                entry_limit=position.entry_limit if entry_bar_fill else None,
                            )
                    if resolved is not None:
                        intrabar_stats["resolved"] += 1
                        outcome, tag = resolved, "resolved"
                    else:
                        if len(intrabar_windows) < MAX_INTRABAR_RESOLUTIONS:
                            intrabar_windows.append(window)
                        tag = "ambiguous"
                        if intrabar == "optimistic":
                            outcome = "take"
                        else:
                            outcome = "stop" if stop_hit else "none"
                elif gap_take and not gap_stop:
                    outcome = "take"
                if outcome == "stop" and stop_fill is not None:
                    close_position(
                        symbol,
                        timestamp,
                        stop_fill,
                        "止损" if position.short else stop_label,
                        tag,
                        exit_bar_index=bar_idx,
                        timestamp_iso=timestamp_iso,
                    )
                    pending.pop(symbol, None)
                    continue
                if outcome == "take" and take_fill is not None:
                    close_position(
                        symbol,
                        timestamp,
                        take_fill,
                        "止盈",
                        tag,
                        exit_bar_index=bar_idx,
                        timestamp_iso=timestamp_iso,
                    )
                    pending.pop(symbol, None)
                    continue
                if not position.short:
                    position.high_water = max(position.high_water, high)

        for symbol, bar_idx in active_bars.items():
            mark_prices[symbol] = float(symbol_data[symbol].close[bar_idx])
        check_account_risk()

        # Signals are generated only after the completed bar and execute on the next bar.
        if not halted and is_trading_weekday:
            pending_session_date = session_date if is_intraday else None
            for symbol, bar_idx in active_bars.items():
                if symbol in pending or bar_idx + 1 < required_bars:
                    continue
                data = symbol_data[symbol]
                has_position = symbol in positions
                if has_position and bool(data.exit[bar_idx]):
                    bar_close = float(data.close[bar_idx])
                    event = record(
                        {
                            "symbol": symbol,
                            "signal_time": timestamp_iso,
                            "action": "cover" if short else "sell",
                            "signal_price": round(bar_close, 4),
                            "status": "pending",
                        }
                    )
                    pending[symbol] = PendingAction(symbol, "exit", timestamp, event=event)
                    continue
                if not bool(data.entry[bar_idx]):
                    continue
                fill_bar_idx = last_entry_fill.get(symbol)
                bars_since = None if fill_bar_idx is None else bar_idx - fill_bar_idx
                blocked = entry_eligibility(
                    definition,
                    has_position=has_position,
                    entries=positions[symbol].additions if has_position else 0,
                    bars_since=bars_since,
                )
                if blocked:
                    continue
                stop_atr_val: float | None = None
                if data.stop_atr is not None:
                    stop_atr_val = float(data.stop_atr[bar_idx])
                    if not math.isfinite(stop_atr_val):
                        continue
                take_atr_val: float | None = None
                if data.take_atr is not None:
                    take_atr_val = float(data.take_atr[bar_idx])
                    if not math.isfinite(take_atr_val):
                        continue
                bar_close = float(data.close[bar_idx])
                limit = bar_close * limit_mult if is_limit_order else None
                if bar_idx < score_lookback:
                    score = 0.0
                else:
                    base = float(data.close[bar_idx - score_lookback])
                    score = bar_close / base - 1 if base > 0 else 0.0
                event = record(
                    {
                        "symbol": symbol,
                        "signal_time": timestamp_iso,
                        "action": "short" if short else "buy",
                        "signal_price": round(bar_close, 4),
                        "status": "pending",
                        **({"limit_price": round(limit, 4)} if limit is not None else {}),
                    }
                )
                pending[symbol] = PendingAction(
                    symbol,
                    "entry",
                    timestamp,
                    limit,
                    stop_atr_val,
                    take_atr_val,
                    pending_session_date,
                    score=score,
                    event=event,
                )

        equity = current_equity()
        invested = gross_exposure() if short else equity - cash
        equity_points.append({"timestamp": timestamp_iso, "equity": round(equity, 2)})
        exposure_points.append(max(0, invested / equity) if equity else 0)

    # Mark remaining holdings to the final close so metrics include their value; record an explicit final exit.
    final_timestamp = timestamps[-1]
    final_timestamp_iso = timestamp_isos[-1]
    for symbol in list(positions):
        data = symbol_data[symbol]
        pos = int(data.index.searchsorted(final_timestamp, side="right"))
        if pos > 0:
            close_position(
                symbol,
                final_timestamp,
                float(data.close[pos - 1]),
                "回测结束",
                timestamp_iso=final_timestamp_iso,
            )
    if equity_points:
        equity_points[-1]["equity"] = round(cash, 2)

    for action in pending.values():
        if action.event is not None and action.event.get("status") == "pending":
            action.event.update(status="unfilled", reason="回测结束时仍未执行")
    metrics = calculate_metrics(
        equity_points, trades, initial_cash, exposure_points, definition.timeframe
    )
    if metrics:
        metrics["intrabar_ambiguous"] = intrabar_stats["ambiguous"]
        metrics["intrabar_resolved"] = intrabar_stats["resolved"]
    if market_window.benchmark_frame is not None:
        benchmark_curve = market_window.get_benchmark_curve(initial_cash)
    elif benchmark is not None and not benchmark.empty:
        benchmark_curve = build_benchmark_curve(
            benchmark,
            initial_cash,
            timestamps,
        )
    else:
        benchmark_curve = []
    sample_indices = curve_sample_indices(equity_points, MAX_CHART_POINTS)
    sampled_equity = [equity_points[index] for index in sample_indices]
    sampled_benchmark = (
        [dict(benchmark_curve[index]) for index in sample_indices] if benchmark_curve else []
    )
    # Never infer annual returns from the year a position happens to be sold,
    # or from a downsampled chart that might skip the last session of a year.
    year_marks = {}
    for index, point in enumerate(equity_points):
        year_marks[int(point["timestamp"][:4])] = (
            point["equity"],
            benchmark_curve[index]["equity"] if benchmark_curve else None,
        )
    return BacktestResult(
        metrics, sampled_equity, sampled_benchmark, trades, decisions, intrabar_windows, year_marks
    )


def periods_per_year(timeframe: str) -> int:
    return {
        "5Min": 252 * 78,
        "15Min": 252 * 26,
        "30Min": 252 * 13,
        "1Hour": 252 * 7,
        "1Day": 252,
    }[timeframe]


def calculate_metrics(
    equity_curve: list[dict[str, Any]],
    trades: list[dict[str, Any]],
    initial_cash: float,
    exposure: list[float],
    timeframe: str,
) -> dict[str, Any]:
    if len(equity_curve) < 2:
        return {}
    equity = pd.Series([point["equity"] for point in equity_curve], dtype=float)
    returns = equity.pct_change(fill_method=None).replace([np.inf, -np.inf], np.nan).dropna()
    annual_periods = periods_per_year(timeframe)
    total_return = equity.iloc[-1] / initial_cash - 1
    years = max(
        (
            pd.Timestamp(equity_curve[-1]["timestamp"]) - pd.Timestamp(equity_curve[0]["timestamp"])
        ).total_seconds()
        / (365.25 * 86400),
        1 / 365.25,
    )
    try:
        cagr = (
            math.expm1(math.log(equity.iloc[-1] / initial_cash) / years)
            if equity.iloc[-1] > 0
            else -1
        )
    except OverflowError:
        cagr = None
    volatility = returns.std(ddof=0) * math.sqrt(annual_periods) if len(returns) else 0
    sharpe = (
        returns.mean() / returns.std(ddof=0) * math.sqrt(annual_periods)
        if returns.std(ddof=0) > 0
        else None
    )
    # Zero minimum acceptable return; include all periods in downside deviation.
    downside = math.sqrt(float((returns.clip(upper=0) ** 2).mean()))
    sortino = returns.mean() / downside * math.sqrt(annual_periods) if downside > 0 else None
    running_max = equity.cummax().clip(lower=initial_cash)
    drawdown = equity / running_max - 1
    pnls = [float(trade["pnl"]) for trade in trades]
    wins = [value for value in pnls if value > 0]
    losses = [value for value in pnls if value < 0]
    profit_factor = sum(wins) / abs(sum(losses)) if losses else None
    avg_win = float(np.mean(wins)) if wins else 0
    avg_loss = abs(float(np.mean(losses))) if losses else 0
    payoff = avg_win / avg_loss if avg_loss else None
    metrics = {
        "initial_cash": round(initial_cash, 2),
        "final_equity": round(float(equity.iloc[-1]), 2),
        "total_return_pct": round(total_return * 100, 3),
        "cagr_pct": cagr * 100 if cagr is not None else None,
        "annual_volatility_pct": round(volatility * 100, 3),
        "sharpe": sharpe,
        "sortino": sortino,
        "max_drawdown_pct": round(float(drawdown.min()) * 100, 3),
        "win_rate_pct": round(len(wins) / len(pnls) * 100, 2) if pnls else 0,
        "payoff_ratio": payoff,
        "profit_factor": profit_factor,
        "trade_count": len(trades),
        "average_bars_held": round(float(np.mean([t["bars_held"] for t in trades])), 2)
        if trades
        else 0,
        "exposure_pct": round(float(np.mean(exposure)) * 100, 2) if exposure else 0,
    }
    return {
        key: round(float(value), 3) if value is not None and math.isfinite(value) else None
        for key, value in metrics.items()
    }


def curve_sample_indices(
    curve: list[dict[str, Any]], max_points: int = MAX_CHART_POINTS
) -> list[int]:
    """Preserve endpoints and local extrema while bounding chart payload size."""
    length = len(curve)
    if length <= max_points:
        return list(range(length))
    interior = length - 2
    bucket_count = max(1, (max_points - 2) // 2)
    bucket_size = math.ceil(interior / bucket_count)
    indices = [0]
    for start in range(1, length - 1, bucket_size):
        stop = min(length - 1, start + bucket_size)
        bucket = range(start, stop)
        minimum = min(bucket, key=lambda index: float(curve[index]["equity"]))
        maximum = max(bucket, key=lambda index: float(curve[index]["equity"]))
        indices.extend(sorted({minimum, maximum}))
    indices.append(length - 1)
    unique = sorted(set(indices))
    if len(unique) > max_points:
        return unique[: max_points - 1] + [unique[-1]]
    return unique


def build_benchmark_curve(
    frame: pd.DataFrame,
    initial_cash: float,
    timestamps: list[pd.Timestamp] | tuple[pd.Timestamp, ...] | None = None,
    *,
    normalized: bool = False,
) -> list[dict[str, Any]]:
    if not normalized:
        frame = ensure_frame(frame)
    if frame.empty:
        return []
    prices = frame["close"].astype(float)
    if timestamps is not None:
        target = pd.DatetimeIndex(timestamps)
        prices = prices.reindex(target, method="ffill")
        if prices.isna().any():
            raise ValueError("基准在回测起始时点缺少价格，不能用未来价格回填")
    normalized = prices / float(prices.iloc[0]) * initial_cash
    return [
        {"timestamp": index.isoformat(), "equity": round(float(value), 2)}
        for index, value in normalized.items()
    ]
