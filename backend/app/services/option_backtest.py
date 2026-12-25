"""Historical simulation of buy-to-open option strategies on real option bars.

Signals come from the underlying's bars exactly as in live trading. On an entry
signal the contract is chosen with the same rule as the live engine from the
contracts listed at that date (expired contracts included), and it is bought at
the open of its next option bar. Exits: the strategy's exit rule (next option
bar open), premium stop/take-profit on option bar lows/highs, the pre-expiry
close rule, or intrinsic value at expiration if a contract is still held.

Alpaca's historical option data starts in February 2024. Free bars come from
the indicative feed, so fills are estimates rather than exchange prints.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Literal, Protocol

import numpy as np
import pandas as pd

from app.schemas import RuleDefinition

from .backtest import (
    MAX_CHART_POINTS,
    BacktestResult,
    build_benchmark_curve,
    calculate_metrics,
    curve_sample_indices,
)
from .indicators import ensure_frame
from .instruments import (
    OPTION_MULTIPLIER,
    OptionSymbol,
    days_to_expiry,
    parse_option_symbol,
    rank_contracts,
)
from .rules import evaluate_tree, required_history

LISTING_CANDIDATES = 6  # contracts tried, in preference order, until one was trading at signal time
CONTRACT_PREFETCH_WINDOW_DAYS = 60  # keep each Alpaca contract query well below the 10-page cap
OPTION_DATA_START = pd.Timestamp("2024-02-01", tz="UTC")


class OptionHistory(Protocol):
    def contracts(
        self,
        underlying: str,
        right: str,
        expiration_gte: date,
        expiration_lte: date,
        strike_gte: float,
        strike_lte: float,
    ) -> list[dict[str, Any]]: ...

    def bars(self, symbol: str, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame: ...

    def prefetch_bars(
        self, symbols: list[str], start: pd.Timestamp, end: pd.Timestamp
    ) -> dict[str, pd.DataFrame]: ...


@dataclass(slots=True)
class _UnderlyingData:
    index: pd.DatetimeIndex
    close: np.ndarray
    entry: np.ndarray
    exit: np.ndarray
    positions: np.ndarray


@dataclass(slots=True)
class _OptionBars:
    index: pd.DatetimeIndex
    dates: list[date]
    timestamps_ns: np.ndarray | None
    is_tz_aware: bool
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray


@dataclass(slots=True)
class OptionPosition:
    underlying: str
    symbol: str
    parsed: OptionSymbol
    qty: int
    premium: float
    entry_time: pd.Timestamp
    bars: _OptionBars
    fees: float = 0.0


def _option_frame(frame: pd.DataFrame | None) -> pd.DataFrame:
    """Normalise option bars; a contract that never traded returns an empty frame."""
    if frame is None or frame.empty:
        return pd.DataFrame(
            columns=["open", "high", "low", "close", "volume"], index=pd.DatetimeIndex([], tz="UTC")
        )
    return ensure_frame(frame)


def _extract_option_bars(frame: pd.DataFrame) -> _OptionBars:
    """Extract sorted option OHLC arrays, timestamps, and ET session dates once per contract."""
    index = frame.index
    if isinstance(index, pd.DatetimeIndex):
        is_tz_aware = index.tz is not None
        ny_index = index.tz_convert("America/New_York") if is_tz_aware else index
        dates = ny_index.date.tolist()
        timestamps_ns = index.as_unit("ns").asi8 if len(index) > 0 else np.empty(0, dtype=np.int64)
    else:
        timestamps = [pd.Timestamp(ts) for ts in index]
        is_tz_aware = bool(timestamps and timestamps[0].tzinfo is not None)
        dates = [
            (ts.tz_convert("America/New_York") if ts.tzinfo else ts).date() for ts in timestamps
        ]
        timestamps_ns = None
    return _OptionBars(
        index=index,
        dates=dates,
        timestamps_ns=timestamps_ns,
        is_tz_aware=is_tz_aware,
        open=frame["open"].to_numpy(dtype=np.float64, copy=False),
        high=frame["high"].to_numpy(dtype=np.float64, copy=False),
        low=frame["low"].to_numpy(dtype=np.float64, copy=False),
        close=frame["close"].to_numpy(dtype=np.float64, copy=False),
    )


def _searchsorted_option_bars(
    bars: _OptionBars,
    timestamp: pd.Timestamp,
    side: Literal["left", "right"],
    timestamp_ns: int | None = None,
) -> int:
    if len(bars.open) == 0:
        return 0
    if bars.timestamps_ns is not None and bars.is_tz_aware == (timestamp.tzinfo is not None):
        ts_ns = timestamp_ns if timestamp_ns is not None else timestamp.as_unit("ns").value
        return int(np.searchsorted(bars.timestamps_ns, ts_ns, side=side))
    return int(bars.index.searchsorted(timestamp, side=side))


def _et_date(timestamp: pd.Timestamp) -> date:
    stamp = pd.Timestamp(timestamp)
    return (stamp.tz_convert("America/New_York") if stamp.tzinfo else stamp).date()


def _normalize_contract_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    seen_symbols: set[str] = set()
    for row in rows:
        symbol = str(row.get("symbol") or "").upper()
        if symbol:
            if symbol in seen_symbols:
                continue
            seen_symbols.add(symbol)
        item = {
            k: row.get(k)
            for k in (
                "symbol",
                "type",
                "style",
                "tradable",
                "expiration_date",
                "strike_price",
                "status",
            )
        } | {"tradable": True}
        if isinstance(expiry := item.get("expiration_date"), date):
            item["expiration_date"] = expiry.isoformat()[:10]
        normalized.append(item)
    return normalized


def _parse_chain_key(key: str) -> tuple[str, str, date, date, float, float] | None:
    parts = key.split("|")
    if len(parts) != 6:
        return None
    underlying, right, exp_gte_raw, exp_lte_raw, strike_gte_raw, strike_lte_raw = parts
    try:
        return (
            underlying.upper(),
            right.lower(),
            date.fromisoformat(exp_gte_raw),
            date.fromisoformat(exp_lte_raw),
            float(strike_gte_raw),
            float(strike_lte_raw),
        )
    except ValueError:
        return None


def _contract_expiration(contract: dict[str, Any], parsed: Any) -> date | None:
    raw = contract.get("expiration_date")
    if isinstance(raw, date):
        return raw.date() if isinstance(raw, datetime) else raw
    if isinstance(raw, str) and raw:
        try:
            return date.fromisoformat(raw[:10])
        except ValueError:
            pass
    return parsed.expiration if parsed is not None else None


def _contract_strike(contract: dict[str, Any], parsed: Any) -> float | None:
    raw = contract.get("strike_price")
    if raw is not None:
        try:
            return float(raw)
        except (TypeError, ValueError):
            pass
    return parsed.strike if parsed is not None else None


def _filter_contracts(
    rows: list[dict[str, Any]],
    right: str,
    expiration_gte: date,
    expiration_lte: date,
    strike_gte: float,
    strike_lte: float,
) -> list[dict[str, Any]]:
    wanted_right = right.lower()
    filtered: list[dict[str, Any]] = []
    for contract in rows:
        parsed = parse_option_symbol(contract.get("symbol"))
        contract_right = str(
            contract.get("type") or (parsed.right if parsed is not None else "")
        ).lower()
        if contract_right.split(".")[-1] != wanted_right:
            continue
        expiration = _contract_expiration(contract, parsed)
        if expiration is None or expiration < expiration_gte or expiration > expiration_lte:
            continue
        strike = _contract_strike(contract, parsed)
        if strike is None or strike < strike_gte or strike > strike_lte:
            continue
        filtered.append(contract)
    return filtered


def _find_covering_chain(
    chains: dict[str, list[dict[str, Any]]],
    underlying: str,
    right: str,
    expiration_gte: date,
    expiration_lte: date,
    strike_gte: float,
    strike_lte: float,
) -> list[dict[str, Any]] | None:
    wanted_underlying = underlying.upper()
    wanted_right = right.lower()
    for key, rows in chains.items():
        parsed = _parse_chain_key(key)
        if parsed is None:
            continue
        key_underlying, key_right, key_exp_gte, key_exp_lte, key_strike_gte, key_strike_lte = parsed
        if (
            key_underlying == wanted_underlying
            and key_right == wanted_right
            and key_exp_gte <= expiration_gte
            and expiration_lte <= key_exp_lte
            and key_strike_gte <= strike_gte + 1e-9
            and strike_lte <= key_strike_lte + 1e-9
        ):
            return rows
    return None


def _contract_prefetch_envelopes(
    definition: RuleDefinition,
    frames: dict[str, pd.DataFrame],
    signals: dict[str, tuple[pd.Series, pd.Series]],
    timeline: pd.DatetimeIndex,
    required_bars: int,
) -> dict[str, tuple[date, date, float, float]]:
    config = definition.option
    if config is None or timeline.empty:
        return {}
    room = max(0.25, config.strike_offset_pct / 100 + 0.15)
    start_ts = timeline[0]
    weekdays = set(definition.schedule.weekdays)
    envelopes: dict[str, tuple[date, date, float, float]] = {}
    for underlying, frame in frames.items():
        entry_signal, _exit_signal = signals[underlying]
        min_date: date | None = None
        max_date: date | None = None
        min_strike: float | None = None
        max_strike: float | None = None
        last_bar_index = len(frame) - 1
        for bar_index, ts in enumerate(frame.index):
            if bar_index >= last_bar_index or ts < start_ts:
                continue
            if bar_index + 1 < required_bars:
                continue
            signal_date = _et_date(ts)
            if signal_date.weekday() not in weekdays:
                continue
            if not bool(entry_signal.iloc[bar_index]):
                continue
            spot = float(frame.iloc[bar_index]["close"])
            if not spot or not math.isfinite(spot):
                continue
            low_strike = spot * (1 - room)
            high_strike = spot * (1 + room)
            if min_date is None or signal_date < min_date:
                min_date = signal_date
            if max_date is None or signal_date > max_date:
                max_date = signal_date
            if min_strike is None or low_strike < min_strike:
                min_strike = low_strike
            if max_strike is None or high_strike > max_strike:
                max_strike = high_strike
        if (
            min_date is not None
            and max_date is not None
            and min_strike is not None
            and max_strike is not None
        ):
            envelopes[underlying] = (
                min_date + timedelta(days=config.min_dte),
                max_date + timedelta(days=config.max_dte),
                math.floor(min_strike * 100) / 100,
                math.ceil(max_strike * 100) / 100,
            )
    return envelopes


def run_option_backtest(
    definition: RuleDefinition,
    bars_by_symbol: dict[str, pd.DataFrame],
    history: OptionHistory,
    initial_cash: float = 100_000,
    slippage_bps: float = 5,
    commission: float = 0,
    benchmark: pd.DataFrame | None = None,
    *,
    start: Any = None,
    end: Any = None,
    risk_settings: dict[str, Any] | None = None,
    progress: Callable[[str], None] | None = None,
) -> BacktestResult:
    config = definition.option
    if config is None:
        raise ValueError("期权回测需要期权参数")
    frames = {
        symbol: ensure_frame(frame)
        for symbol, frame in bars_by_symbol.items()
        if frame is not None and not frame.empty
    }
    if not frames:
        raise ValueError("没有可用于回测的K线数据")
    signals = {
        symbol: (evaluate_tree(frame, definition.entry), evaluate_tree(frame, definition.exit))
        for symbol, frame in frames.items()
    }
    required_bars = max(definition.warmup_bars, required_history(definition))
    limits = risk_settings or {}
    max_positions = min(definition.risk.max_positions, limits.get("max_positions", 30))
    max_symbol_pct = min(definition.risk.max_symbol_pct, limits.get("max_symbol_pct", 100))
    max_exposure_pct = limits.get("max_total_exposure_pct", 100)
    cooldown_bars = definition.risk.cooldown_bars
    slippage = slippage_bps / 10_000

    frame_list = list(frames.values())
    timeline = frame_list[0].index
    for frame in frame_list[1:]:
        timeline = timeline.union(frame.index)
    timeline = timeline.sort_values()
    if start is not None:
        timeline = timeline[timeline >= pd.Timestamp(start)]
    if timeline.empty:
        raise ValueError("回测区间没有K线数据")
    first_ts = pd.Timestamp(timeline[0])
    if (first_ts.tz_localize("UTC") if first_ts.tzinfo is None else first_ts) < OPTION_DATA_START:
        raise ValueError("期权历史数据从 2024 年 2 月开始，请把回测开始日期设在 2024-02-01 之后")
    final_end = pd.Timestamp(end) if end is not None else timeline[-1] + pd.Timedelta(days=1)

    prefetch_contracts = getattr(history, "prefetch_contracts", None)
    if callable(prefetch_contracts):
        for underlying, (exp_gte, exp_lte, strike_gte, strike_lte) in _contract_prefetch_envelopes(
            definition, frames, signals, timeline, required_bars
        ).items():
            prefetch_contracts(underlying, config.right, exp_gte, exp_lte, strike_gte, strike_lte)
    # Precompute timeline metadata once before the bar loop.
    allowed_weekdays = frozenset(definition.schedule.weekdays)
    if isinstance(timeline, pd.DatetimeIndex):
        ny_timeline = (
            timeline.tz_convert("America/New_York") if timeline.tz is not None else timeline
        )
        session_dates = ny_timeline.date.tolist()
        weekday_allowed = [int(w) in allowed_weekdays for w in ny_timeline.weekday]
        timestamps = timeline.tolist()
        timeline_ns = timeline.as_unit("ns").asi8.tolist()
    else:
        timestamps = [pd.Timestamp(ts) for ts in timeline]
        session_dates = [
            (ts.tz_convert("America/New_York") if ts.tzinfo else ts).date() for ts in timestamps
        ]
        weekday_allowed = [d.weekday() in allowed_weekdays for d in session_dates]
        timeline_ns = [ts.as_unit("ns").value for ts in timestamps]
    timestamp_isos = [ts.isoformat() for ts in timestamps]

    # Pre-extract NumPy arrays and align each underlying symbol's bar indices to timeline.
    symbol_data: dict[str, _UnderlyingData] = {}
    for symbol, frame in frames.items():
        entry_series, exit_series = signals[symbol]
        symbol_data[symbol] = _UnderlyingData(
            index=frame.index,
            close=frame["close"].to_numpy(dtype=np.float64, copy=False),
            entry=entry_series.fillna(False).to_numpy(dtype=bool, copy=False),
            exit=exit_series.fillna(False).to_numpy(dtype=bool, copy=False),
            positions=frame.index.get_indexer(timeline),
        )
    symbol_items = list(symbol_data.items())

    cash = float(initial_cash)
    positions: dict[str, OptionPosition] = {}  # keyed by underlying
    pending: dict[
        str, tuple[str, pd.Timestamp, str, int, date]
    ] = {}  # underlying -> (action, created_at, reason, signal_bar_index, signal_date)
    last_entry_index: dict[str, int] = {}
    trades: list[dict[str, Any]] = []
    skipped_entries: Counter[str] = Counter()
    equity_points: list[dict[str, Any]] = []
    exposure_points: list[float] = []
    marks: dict[str, float] = {}
    underlying_close: dict[str, float] = {}

    def mark_value() -> float:
        return sum(
            position.qty * OPTION_MULTIPLIER * marks.get(position.symbol, position.premium)
            for position in positions.values()
        )

    def equity() -> float:
        return cash + mark_value()

    def option_bar(
        position_or_bars: OptionPosition | _OptionBars,
        timestamp: pd.Timestamp,
        *,
        after: bool = False,
        same_day: bool = True,
        target_date: date | None = None,
        timestamp_ns: int | None = None,
    ) -> int | None:
        """Index of first option bar at/after a time; entries never fill on a later session."""
        bars = (
            position_or_bars.bars
            if isinstance(position_or_bars, OptionPosition)
            else position_or_bars
        )
        if len(bars.open) == 0:
            return None
        index = _searchsorted_option_bars(
            bars, timestamp, "right" if after else "left", timestamp_ns
        )
        if index >= len(bars.open):
            return None
        if same_day:
            expected_date = target_date if target_date is not None else _et_date(timestamp)
            if bars.dates[index] != expected_date:
                return None
        return index

    def close(underlying: str, timestamp: pd.Timestamp, price: float, reason: str) -> None:
        nonlocal cash
        position = positions.pop(underlying)
        exit_price = max(0.0, price * (1 - slippage))
        proceeds = position.qty * OPTION_MULTIPLIER * exit_price - commission
        cash += proceeds
        cost = position.qty * OPTION_MULTIPLIER * position.premium + position.fees
        underlying_index = symbol_data[underlying].index
        trades.append(
            {
                "symbol": position.symbol,
                "underlying": underlying,
                "instrument": "option",
                "entry_time": position.entry_time.isoformat(),
                "exit_time": pd.Timestamp(timestamp).isoformat(),
                "qty": position.qty,
                "entry_price": round(position.premium, 4),
                "exit_price": round(exit_price, 4),
                "pnl": round(proceeds - cost, 2),
                "return_pct": round((exit_price / position.premium - 1) * 100, 3)
                if position.premium
                else 0.0,
                "reason": reason,
                "bars_held": max(
                    1,
                    int(
                        underlying_index.searchsorted(timestamp, side="right")
                        - underlying_index.searchsorted(position.entry_time, side="left")
                    ),
                ),
            }
        )

    def open_position(
        underlying: str,
        signal_time: pd.Timestamp,
        timestamp: pd.Timestamp,
        current_bar_index: int,
        current_date: date,
        signal_bar_index: int,
        signal_date: date,
    ) -> None:
        nonlocal cash
        # Same as live trading: the contract is chosen from the signal bar's close.
        data = symbol_data[underlying]
        spot = float(data.close[signal_bar_index]) if signal_bar_index >= 0 else None
        if not spot:
            skipped_entries["信号时点缺少标的价格"] += 1
            return
        room = max(0.25, config.strike_offset_pct / 100 + 0.15)
        contracts = history.contracts(
            underlying,
            config.right,
            signal_date + timedelta(days=config.min_dte),
            signal_date + timedelta(days=config.max_dte),
            spot * (1 - room),
            spot * (1 + room),
        )
        # Historical open interest is not available per date; only the listing rule applies.
        relaxed = config.model_copy(update={"min_open_interest": 0})
        # The contract list includes contracts listed after the signal (e.g. new weeklies).
        # Accept a candidate only if it already printed a bar at or before the signal time.
        bar_start = pd.Timestamp(signal_time) - pd.Timedelta(days=10)
        candidates: list[tuple[str, Any, pd.Timestamp, pd.Timestamp]] = []
        for candidate in rank_contracts(contracts, spot, relaxed, signal_date)[:LISTING_CANDIDATES]:
            symbol = str(candidate["symbol"]).upper()
            parsed = parse_option_symbol(symbol)
            if parsed is None:
                continue
            exp_end = pd.Timestamp(parsed.expiration, tz="America/New_York") + pd.Timedelta(days=1)
            if final_end.tzinfo is None:
                exp_end = exp_end.tz_localize(None)
            bar_end = min(final_end, exp_end)
            candidates.append((symbol, parsed, bar_start, bar_end))

        prefetch_bars = getattr(history, "prefetch_bars", None)
        if candidates and callable(prefetch_bars):
            prefetch_bars(
                [symbol for symbol, _parsed, _start, _end in candidates],
                bar_start,
                max(bar_end for _symbol, _parsed, _start, bar_end in candidates),
            )

        chosen = None
        for symbol, parsed, candidate_start, candidate_end in candidates:
            bars = _option_frame(history.bars(symbol, candidate_start, candidate_end))
            if not bars.empty and bars.index[0] <= pd.Timestamp(signal_time):
                chosen = (symbol, parsed, _extract_option_bars(bars))
                break
        if chosen is None:
            skipped_entries["信号时点无可核实的已挂牌合约"] += 1
            return
        symbol, parsed, opt_bars = chosen
        bar_idx = option_bar(opt_bars, signal_time, after=True, same_day=False)
        if bar_idx is None:
            # No option print between the signal and this bar: skip rather than fill in the future.
            skipped_entries["下一个执行时点缺少有效合约行情"] += 1
            return
        stamp = opt_bars.index[bar_idx]
        if stamp > timestamp or opt_bars.dates[bar_idx] != current_date:
            # No option print between the signal and this bar: skip rather than fill in the future.
            skipped_entries["下一个执行时点缺少有效合约行情"] += 1
            return
        fill = float(opt_bars.open[bar_idx]) * (1 + slippage)
        if not math.isfinite(fill) or fill <= 0 or opt_bars.dates[bar_idx] > parsed.expiration:
            skipped_entries["合约已到期或权利金无效"] += 1
            return
        current = equity()
        config_position = definition.position
        cost = fill * OPTION_MULTIPLIER
        if config_position.mode == "fixed_qty":
            qty = int(math.floor(config_position.value))
        else:
            budget = (
                config_position.value
                if config_position.mode == "fixed_notional"
                else current * config_position.value / 100
            )
            qty = int(math.floor(budget / cost + 1e-9))
        if qty < 1:
            skipped_entries["预算不足一张合约"] += 1
            return
        if qty * cost > current * max_symbol_pct / 100 + 0.01:
            skipped_entries["超过单标的仓位上限，整单拒绝"] += 1
            return
        if qty * cost + mark_value() > current * max_exposure_pct / 100 + 0.01:
            skipped_entries["超过总敞口上限，整单拒绝"] += 1
            return
        if qty * cost + commission > cash:
            skipped_entries["现金不足以支付权利金及佣金"] += 1
            return
        cash -= qty * cost + commission
        positions[underlying] = OptionPosition(
            underlying, symbol, parsed, qty, fill, stamp, opt_bars, commission
        )
        marks[symbol] = float(opt_bars.close[bar_idx])
        last_entry_index[underlying] = current_bar_index

    previous_timestamp: pd.Timestamp | None = None
    previous_timestamp_ns: int | None = None
    for step_idx, timestamp in enumerate(timestamps):
        ts_ns = timeline_ns[step_idx]
        today = session_dates[step_idx]
        allow_signals = weekday_allowed[step_idx]
        for symbol, data in symbol_items:
            underlying_idx = int(data.positions[step_idx])
            if underlying_idx >= 0:
                underlying_close[symbol] = float(data.close[underlying_idx])

        # Pending entries/exits execute on the next option bar after their signal.
        for underlying, (action, created_at, reason, signal_bar_index, signal_date) in list(
            pending.items()
        ):
            cur_bar_idx = int(symbol_data[underlying].positions[step_idx])
            if timestamp <= created_at or cur_bar_idx < 0:
                continue
            pending.pop(underlying)
            if action == "exit" and underlying in positions:
                position = positions[underlying]
                opt = position.bars
                bar_idx = option_bar(opt, created_at, after=True, same_day=False)
                if bar_idx is not None and opt.index[bar_idx] <= timestamp:
                    close(underlying, opt.index[bar_idx], float(opt.open[bar_idx]), reason)
                else:
                    pending[underlying] = (
                        action,
                        created_at,
                        reason,
                        signal_bar_index,
                        signal_date,
                    )  # no print yet; retry next bar
            elif action == "entry" and underlying not in positions:
                if len(positions) >= max_positions:
                    skipped_entries["已达到持仓数量上限"] += 1
                else:
                    open_position(
                        underlying,
                        created_at,
                        timestamp,
                        cur_bar_idx,
                        today,
                        signal_bar_index,
                        signal_date,
                    )

        # Premium stop/take-profit, pre-expiry close and expiration settlement.
        for underlying, position in list(positions.items()):
            parsed = position.parsed
            opt = position.bars
            seen_end = _searchsorted_option_bars(opt, timestamp, "right", ts_ns)
            if seen_end > 0:
                marks[position.symbol] = float(opt.close[seen_end - 1])
            if today > parsed.expiration:
                spot = underlying_close.get(underlying, 0.0)
                intrinsic = (
                    max(0.0, spot - parsed.strike)
                    if parsed.right == "call"
                    else max(0.0, parsed.strike - spot)
                )
                close(
                    underlying,
                    timestamp,
                    intrinsic / (1 - slippage) if intrinsic else 0.0,
                    "到期按内在价值结算",
                )
                continue
            if days_to_expiry(parsed.expiration, today) <= config.close_dte:
                bar_idx = option_bar(opt, timestamp, target_date=today, timestamp_ns=ts_ns)
                if bar_idx is not None and opt.index[bar_idx] <= timestamp:
                    close(underlying, opt.index[bar_idx], float(opt.open[bar_idx]), "临近到期平仓")
                continue
            # Conservative order inside each option bar: stop before take-profit.
            stop_level = (
                position.premium * (1 - config.stop_loss_pct / 100)
                if config.stop_loss_pct
                else None
            )
            take_level = (
                position.premium * (1 + config.take_profit_pct / 100)
                if config.take_profit_pct
                else None
            )
            if stop_level is not None or take_level is not None:
                if previous_timestamp is not None and previous_timestamp > position.entry_time:
                    window_start = previous_timestamp
                    window_start_ns = previous_timestamp_ns
                else:
                    window_start = position.entry_time
                    window_start_ns = None
                win_start = _searchsorted_option_bars(opt, window_start, "right", window_start_ns)
                if win_start < seen_end:
                    opt_open = opt.open
                    opt_low = opt.low
                    opt_high = opt.high
                    for idx in range(win_start, seen_end):
                        if stop_level is not None and float(opt_low[idx]) <= stop_level:
                            close(
                                underlying,
                                opt.index[idx],
                                min(float(opt_open[idx]), stop_level),
                                "权利金止损",
                            )
                            break
                        if take_level is not None and float(opt_high[idx]) >= take_level:
                            close(
                                underlying,
                                opt.index[idx],
                                max(float(opt_open[idx]), take_level),
                                "权利金止盈",
                            )
                            break

        # Underlying signals after the completed bar.
        if allow_signals:
            for symbol, data in symbol_items:
                if symbol in pending:
                    continue
                bar_index = int(data.positions[step_idx])
                if bar_index < 0 or bar_index + 1 < required_bars:
                    continue
                if symbol in positions:
                    if data.exit[bar_index]:
                        pending[symbol] = ("exit", timestamp, "规则离场", bar_index, today)
                    continue
                if (
                    bar_index - last_entry_index.get(symbol, -10_000) >= cooldown_bars
                    and data.entry[bar_index]
                ):
                    pending[symbol] = ("entry", timestamp, "", bar_index, today)

        previous_timestamp = timestamp
        previous_timestamp_ns = ts_ns
        value = equity()
        equity_points.append({"timestamp": timestamp_isos[step_idx], "equity": round(value, 2)})
        exposure_points.append(max(0.0, mark_value() / value) if value else 0)
        if progress is not None and len(equity_points) % 500 == 0:
            progress(f"{len(equity_points)}/{len(timestamps)}")

    final = timestamps[-1]
    for underlying in list(positions):
        position = positions[underlying]
        close(underlying, final, marks.get(position.symbol, position.premium), "回测结束")
    if equity_points:
        equity_points[-1]["equity"] = round(cash, 2)
    metrics = calculate_metrics(
        equity_points, trades, initial_cash, exposure_points, definition.timeframe
    )
    if skipped_entries:
        metrics["skipped_option_entries"] = dict(skipped_entries)
    benchmark_curve = (
        build_benchmark_curve(benchmark, initial_cash, timestamps)
        if benchmark is not None and not benchmark.empty
        else []
    )
    indices = curve_sample_indices(equity_points, MAX_CHART_POINTS)
    return BacktestResult(
        metrics,
        [equity_points[i] for i in indices],
        [benchmark_curve[i] for i in indices] if benchmark_curve else [],
        trades,
    )


class RecordingOptionHistory:
    """Live Alpaca-backed history that records every response for the artifact."""

    def __init__(self, client: Any, timeframe: str):
        self.client = client
        self.timeframe = timeframe
        self.chains: dict[str, list[dict[str, Any]]] = {}
        self.frames: dict[str, pd.DataFrame] = {}

    @staticmethod
    def chain_key(underlying, right, expiration_gte, expiration_lte, strike_gte, strike_lte) -> str:
        return f"{underlying}|{right}|{expiration_gte}|{expiration_lte}|{strike_gte:.2f}|{strike_lte:.2f}"

    def _fetch_contract_range(
        self,
        underlying: str,
        right: str,
        expiration_gte: date,
        expiration_lte: date,
        strike_gte: float,
        strike_lte: float,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        slice_start = expiration_gte
        step = timedelta(days=CONTRACT_PREFETCH_WINDOW_DAYS - 1)
        while slice_start <= expiration_lte:
            slice_end = min(expiration_lte, slice_start + step)
            rows.extend(
                self.client.get_option_contracts(
                    underlying,
                    right=right,
                    expiration_gte=slice_start,
                    expiration_lte=slice_end,
                    strike_gte=strike_gte,
                    strike_lte=strike_lte,
                    include_expired=True,
                )
            )
            slice_start = slice_end + timedelta(days=1)
        return _normalize_contract_rows(rows)

    def prefetch_contracts(
        self,
        underlying: str,
        right: str,
        expiration_gte: date,
        expiration_lte: date,
        strike_gte: float,
        strike_lte: float,
    ) -> list[dict[str, Any]]:
        if (
            _find_covering_chain(
                self.chains,
                underlying,
                right,
                expiration_gte,
                expiration_lte,
                strike_gte,
                strike_lte,
            )
            is not None
        ):
            return self.contracts(
                underlying, right, expiration_gte, expiration_lte, strike_gte, strike_lte
            )
        key = self.chain_key(
            underlying, right, expiration_gte, expiration_lte, strike_gte, strike_lte
        )
        self.chains[key] = self._fetch_contract_range(
            underlying, right, expiration_gte, expiration_lte, strike_gte, strike_lte
        )
        return self.chains[key]

    def contracts(self, underlying, right, expiration_gte, expiration_lte, strike_gte, strike_lte):
        key = self.chain_key(
            underlying, right, expiration_gte, expiration_lte, strike_gte, strike_lte
        )
        if key in self.chains:
            return self.chains[key]
        covering = _find_covering_chain(
            self.chains, underlying, right, expiration_gte, expiration_lte, strike_gte, strike_lte
        )
        if covering is not None:
            return _filter_contracts(
                covering, right, expiration_gte, expiration_lte, strike_gte, strike_lte
            )
        self.chains[key] = self._fetch_contract_range(
            underlying, right, expiration_gte, expiration_lte, strike_gte, strike_lte
        )
        return self.chains[key]

    def prefetch_bars(
        self, symbols: list[str], start: pd.Timestamp, end: pd.Timestamp
    ) -> dict[str, pd.DataFrame]:
        ordered = list(dict.fromkeys(symbols))
        missing = [symbol for symbol in ordered if symbol not in self.frames]
        if missing:
            frames = self.client.get_option_bars(
                missing, self.timeframe, start.to_pydatetime(), end.to_pydatetime()
            )
            for symbol in missing:
                self.frames[symbol] = frames.get(symbol, pd.DataFrame())
        return {symbol: self.frames[symbol] for symbol in ordered}

    def bars(self, symbol, start, end):
        return self.prefetch_bars([symbol], start, end)[symbol]


class ReplayOptionHistory:
    def __init__(self, chains: dict[str, list[dict[str, Any]]], frames: dict[str, pd.DataFrame]):
        self.chains = chains
        self.frames = frames

    def contracts(self, underlying, right, expiration_gte, expiration_lte, strike_gte, strike_lte):
        key = RecordingOptionHistory.chain_key(
            underlying, right, expiration_gte, expiration_lte, strike_gte, strike_lte
        )
        if key in self.chains:
            return self.chains[key]
        covering = _find_covering_chain(
            self.chains, underlying, right, expiration_gte, expiration_lte, strike_gte, strike_lte
        )
        if covering is not None:
            return _filter_contracts(
                covering, right, expiration_gte, expiration_lte, strike_gte, strike_lte
            )
        raise ValueError("回测快照缺少期权合约列表，无法复现")

    def prefetch_bars(
        self, symbols: list[str], start: pd.Timestamp, end: pd.Timestamp
    ) -> dict[str, pd.DataFrame]:
        return {
            symbol: self.frames.get(symbol, pd.DataFrame()) for symbol in dict.fromkeys(symbols)
        }

    def bars(self, symbol, start, end):
        return self.frames.get(symbol, pd.DataFrame())
