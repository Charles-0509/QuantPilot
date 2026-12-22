from __future__ import annotations

from unittest.mock import patch

import numpy as np
import pandas as pd
from app.schemas import RuleDefinition
from app.services import backtest as backtest_module
from app.services import entry_decision
from app.services.backtest import MAX_CHART_POINTS, run_backtest


def definition(stop: float | None = None, take: float | None = None) -> RuleDefinition:
    return RuleDefinition.model_validate(
        {
            "version": 1,
            "name": "测试策略",
            "description": "",
            "symbols": ["SPY"],
            "timeframe": "1Day",
            "warmup_bars": 30,
            "schedule": {"session": "regular", "weekdays": [0, 1, 2, 3, 4]},
            "entry": {
                "type": "group",
                "op": "AND",
                "children": [
                    {
                        "type": "condition",
                        "left": {"kind": "number", "value": 1},
                        "operator": "==",
                        "right": {"kind": "number", "value": 1},
                    }
                ],
            },
            "exit": {
                "type": "group",
                "op": "AND",
                "children": [
                    {
                        "type": "condition",
                        "left": {"kind": "number", "value": 1},
                        "operator": "==",
                        "right": {"kind": "number", "value": 0},
                    }
                ],
            },
            "position": {
                "mode": "percent_equity",
                "value": 10,
                "allow_pyramiding": False,
                "max_additions": 1,
            },
            "order": {
                "type": "market",
                "limit_offset_bps": 10,
                "time_in_force": "day",
                "stop_loss": {"mode": "percent", "value": stop, "atr_period": 14} if stop else None,
                "take_profit": {"mode": "percent", "value": take, "atr_period": 14}
                if take
                else None,
                "trailing_stop": None,
            },
            "risk": {"max_symbol_pct": 20, "max_positions": 8, "cooldown_bars": 1},
        }
    )


def with_warmup(frame):
    history = pd.DataFrame(
        [frame.iloc[0].to_dict()] * 30,
        index=pd.date_range(end=frame.index[0] - pd.Timedelta(days=1), periods=30, freq="D"),
    )
    return pd.concat([history, frame])


def test_signal_executes_on_next_bar_open() -> None:
    index = pd.date_range("2025-01-01", periods=4, freq="D", tz="UTC")
    bars = pd.DataFrame(
        {
            "open": [100, 101, 102, 103],
            "high": [101, 102, 103, 104],
            "low": [99, 100, 101, 102],
            "close": [100, 101, 102, 103],
            "volume": 1000,
        },
        index=index,
    )
    result = run_backtest(
        definition(),
        {"SPY": with_warmup(bars)},
        initial_cash=10_000,
        slippage_bps=0,
        start=index[0],
    )
    assert result.trades[0]["entry_time"] == index[1].isoformat()
    assert result.trades[0]["entry_price"] == 101


def test_stop_is_conservative_when_stop_and_target_hit_same_bar() -> None:
    index = pd.date_range("2025-01-01", periods=3, freq="D", tz="UTC")
    bars = pd.DataFrame(
        {
            "open": [100, 100, 100],
            "high": [101, 110, 101],
            "low": [99, 90, 99],
            "close": [100, 100, 100],
            "volume": 1000,
        },
        index=index,
    )
    result = run_backtest(
        definition(stop=2, take=4),
        {"SPY": with_warmup(bars)},
        initial_cash=10_000,
        slippage_bps=0,
        start=index[0],
    )
    assert result.trades[0]["reason"] == "止损/移动止损"
    assert result.trades[0]["exit_price"] == 98


def test_large_curves_are_downsampled_and_benchmark_remains_aligned() -> None:
    index = pd.date_range("2018-01-01", periods=2500, freq="D", tz="UTC")
    prices = pd.Series(range(100, 2600), index=index, dtype=float)
    bars = pd.DataFrame(
        {
            "open": prices,
            "high": prices + 1,
            "low": prices - 1,
            "close": prices,
            "volume": 1000,
        },
        index=index,
    )
    benchmark = bars.assign(close=prices * 1.1)
    result = run_backtest(
        definition(),
        {"SPY": bars},
        initial_cash=10_000,
        slippage_bps=0,
        benchmark=benchmark,
    )

    assert len(result.equity_curve) <= MAX_CHART_POINTS
    assert len(result.equity_curve) == len(result.benchmark_curve)
    assert [point["timestamp"] for point in result.equity_curve] == [
        point["timestamp"] for point in result.benchmark_curve
    ]
    assert result.equity_curve[0]["timestamp"] == index[0].isoformat()
    assert result.equity_curve[-1]["timestamp"] == index[-1].isoformat()


def _multi_feature_bars() -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(7)
    idx = pd.bdate_range("2024-01-02", periods=120, tz="America/New_York").tz_convert("UTC")
    bars: dict[str, pd.DataFrame] = {}
    for i, sym in enumerate(["AAA", "BBB", "CCC"]):
        rets = rng.normal(0.0005 if i != 2 else -0.0005, 0.02, size=len(idx))
        close = (100.0 + i * 25.0) * np.exp(np.cumsum(rets))
        open_ = close * (1.0 + rng.normal(0.0, 0.004, size=len(idx)))
        high = np.maximum(open_, close) * (1.0 + rng.uniform(0.002, 0.025, size=len(idx)))
        low = np.minimum(open_, close) * (1.0 - rng.uniform(0.002, 0.025, size=len(idx)))
        vol = rng.integers(1000, 50000, size=len(idx)).astype(float)
        frame = pd.DataFrame(
            {"open": open_, "high": high, "low": low, "close": close, "volume": vol},
            index=idx,
        )
        frame.attrs["data_feed"] = "iex" if i % 2 == 0 else "sip"
        bars[sym] = frame
    # Drop scattered bars from BBB including the final bar to cover missing-bar skipping and end liquidation.
    bars["BBB"] = bars["BBB"].drop(bars["BBB"].index[[35, 36, 52, 70, 95, 118, 119]])
    bars["CCC"] = bars["CCC"].drop(bars["CCC"].index[[40, 61, 88]])
    return bars


def _multi_feature_definitions() -> tuple[RuleDefinition, RuleDefinition]:
    long_def = RuleDefinition.model_validate(
        {
            "name": "long_multi",
            "symbols": ["AAA", "BBB", "CCC"],
            "timeframe": "1Day",
            "warmup_bars": 30,
            "entry": {
                "children": [
                    {
                        "type": "condition",
                        "left": {"kind": "price", "field": "close"},
                        "operator": ">",
                        "right": {"kind": "indicator", "indicator": "SMA", "params": {"period": 5}},
                    }
                ]
            },
            "exit": {
                "children": [
                    {
                        "type": "condition",
                        "left": {"kind": "price", "field": "close"},
                        "operator": "<",
                        "right": {
                            "kind": "indicator",
                            "indicator": "SMA",
                            "params": {"period": 10},
                        },
                    }
                ]
            },
            "position": {
                "mode": "percent_equity",
                "value": 30,
                "allocation": "score",
                "score_lookback": 5,
                "allow_pyramiding": False,
                "max_additions": 1,
            },
            "order": {
                "type": "limit",
                "limit_offset_bps": 25,
                "time_in_force": "day",
                "stop_loss": {"mode": "atr", "value": 1.5, "atr_period": 10},
                "take_profit": {"mode": "atr", "value": 2.5, "atr_period": 10},
            },
            "risk": {"max_symbol_pct": 40, "max_positions": 2, "cooldown_bars": 3},
        }
    )
    short_def = RuleDefinition.model_validate(
        {
            "name": "short_multi",
            "direction": "short",
            "symbols": ["AAA", "BBB", "CCC"],
            "timeframe": "1Day",
            "warmup_bars": 30,
            "entry": {
                "children": [
                    {
                        "type": "condition",
                        "left": {"kind": "price", "field": "close"},
                        "operator": "<",
                        "right": {"kind": "indicator", "indicator": "SMA", "params": {"period": 5}},
                    }
                ]
            },
            "exit": {
                "children": [
                    {
                        "type": "condition",
                        "left": {"kind": "price", "field": "close"},
                        "operator": ">",
                        "right": {
                            "kind": "indicator",
                            "indicator": "SMA",
                            "params": {"period": 10},
                        },
                    }
                ]
            },
            "position": {
                "mode": "percent_equity",
                "value": 20,
                "allocation": "budget_split",
                "allow_pyramiding": True,
                "max_additions": 2,
            },
            "order": {
                "type": "limit",
                "limit_offset_bps": 20,
                "time_in_force": "gtc",
                "stop_loss": {"mode": "atr", "value": 2.0, "atr_period": 10},
                "take_profit": {"mode": "atr", "value": 3.0, "atr_period": 10},
            },
            "risk": {"max_symbol_pct": 50, "max_positions": 3, "cooldown_bars": 2},
        }
    )
    return long_def, short_def


def test_prealigned_backtest_parity_and_no_per_bar_pandas_overhead() -> None:
    bars = _multi_feature_bars()
    long_def, short_def = _multi_feature_definitions()

    get_loc_calls = 0
    loc_getitem_calls = 0
    orig_get_loc = pd.DatetimeIndex.get_loc
    orig_loc_getitem = pd.core.indexing._LocIndexer.__getitem__

    def counted_get_loc(self, *args, **kwargs):
        nonlocal get_loc_calls
        get_loc_calls += 1
        return orig_get_loc(self, *args, **kwargs)

    def counted_loc_getitem(self, *args, **kwargs):
        nonlocal loc_getitem_calls
        loc_getitem_calls += 1
        return orig_loc_getitem(self, *args, **kwargs)

    with (
        patch.object(pd.DatetimeIndex, "get_loc", counted_get_loc),
        patch.object(pd.core.indexing._LocIndexer, "__getitem__", counted_loc_getitem),
        patch.object(
            backtest_module,
            "signal_score",
            side_effect=AssertionError("signal_score should not be called inside run_backtest"),
        ),
        patch.object(
            entry_decision,
            "bars_since_fill",
            side_effect=AssertionError("bars_since_fill should not be called inside run_backtest"),
        ),
    ):
        long_res = run_backtest(
            long_def, bars, initial_cash=100_000, slippage_bps=5, commission=1.0
        )
        short_res = run_backtest(
            short_def, bars, initial_cash=100_000, slippage_bps=5, commission=1.0
        )

    # Guard against regressions that re-introduce per-bar pandas lookups in the bar loop.
    assert get_loc_calls == 0
    assert loc_getitem_calls == 0

    # Exact parity against the baseline pandas implementation across multi-symbol, limit,
    # ATR stop/take-profit, cooldown, score allocation, and missing-bar scenarios.
    assert long_res.metrics == {
        "initial_cash": 100000.0,
        "final_equity": 105899.28,
        "total_return_pct": 5.899,
        "cagr_pct": 13.359,
        "annual_volatility_pct": 7.53,
        "sharpe": 1.65,
        "sortino": 2.862,
        "max_drawdown_pct": -2.916,
        "win_rate_pct": 48.15,
        "payoff_ratio": 1.719,
        "profit_factor": 1.596,
        "trade_count": 27.0,
        "average_bars_held": 4.44,
        "exposure_pct": 24.54,
        "intrabar_ambiguous": 0,
        "intrabar_resolved": 0,
    }
    assert len(long_res.trades) == 27
    assert len(long_res.decisions) == 67
    assert len(long_res.equity_curve) == 120
    assert long_res.trades[0] == {
        "symbol": "BBB",
        "entry_time": "2024-02-16T05:00:00+00:00",
        "exit_time": "2024-02-19T05:00:00+00:00",
        "qty": 290.0,
        "entry_price": 103.4799,
        "exit_price": 105.4523,
        "pnl": 569.98,
        "return_pct": 1.906,
        "reason": "规则离场",
        "bars_held": 2,
    }
    assert long_res.trades[-1] == {
        "symbol": "AAA",
        "entry_time": "2024-06-17T04:00:00+00:00",
        "exit_time": "2024-06-17T04:00:00+00:00",
        "qty": 427.0,
        "entry_price": 74.2092,
        "exit_price": 74.6826,
        "pnl": 200.11,
        "return_pct": 0.638,
        "reason": "回测结束",
        "bars_held": 1,
    }
    assert {event["data_feed"] for event in long_res.decisions} == {"iex", "sip"}

    assert short_res.metrics == {
        "initial_cash": 100000.0,
        "final_equity": 101858.15,
        "total_return_pct": 1.858,
        "cagr_pct": 4.11,
        "annual_volatility_pct": 8.144,
        "sharpe": 0.519,
        "sortino": 0.759,
        "max_drawdown_pct": -4.415,
        "win_rate_pct": 50.0,
        "payoff_ratio": 1.234,
        "profit_factor": 1.234,
        "trade_count": 28.0,
        "average_bars_held": 3.93,
        "exposure_pct": 18.28,
        "intrabar_ambiguous": 0,
        "intrabar_resolved": 0,
    }
    assert len(short_res.trades) == 28
    assert len(short_res.decisions) == 61
    assert len(short_res.equity_curve) == 120
    assert short_res.trades[0] == {
        "symbol": "BBB",
        "side": "short",
        "entry_time": "2024-02-13T05:00:00+00:00",
        "exit_time": "2024-02-14T05:00:00+00:00",
        "qty": 189.0,
        "entry_price": 105.6906,
        "exit_price": 106.1729,
        "pnl": -93.16,
        "return_pct": -0.456,
        "reason": "规则离场",
        "bars_held": 2,
    }
    assert short_res.trades[-1] == {
        "symbol": "AAA",
        "side": "short",
        "entry_time": "2024-06-12T04:00:00+00:00",
        "exit_time": "2024-06-17T04:00:00+00:00",
        "qty": 274.0,
        "entry_price": 74.3776,
        "exit_price": 74.7573,
        "pnl": -106.03,
        "return_pct": -0.51,
        "reason": "回测结束",
        "bars_held": 4,
    }
