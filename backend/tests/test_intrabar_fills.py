"""Checklist 04: bars whose high/low order is unknown are never booked optimistically."""

import pandas as pd
from app.schemas import RuleDefinition
from app.services.backtest import run_backtest
from app.services.backtest_artifacts import pack_experiment, replay_experiment, run_stock_backtest

ET_MIDNIGHT = "05:00"  # daily bars are stamped at the session's midnight in New York


def daily(index_days: int = 34) -> pd.DataFrame:
    index = pd.date_range(f"2026-03-02 {ET_MIDNIGHT}", periods=index_days, freq="D", tz="UTC")
    return pd.DataFrame(
        {"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "volume": 1e6}, index=index
    )


def limit_rule(**order) -> RuleDefinition:
    return RuleDefinition.model_validate(
        {
            "name": "L",
            "symbols": ["AAA"],
            "timeframe": "1Day",
            "warmup_bars": 30,
            "entry": {
                "children": [
                    {
                        "type": "condition",
                        "left": {"kind": "price", "field": "close"},
                        "operator": "==",
                        "right": {"kind": "number", "value": 100.25},
                    }
                ]
            },
            "exit": {
                "children": [
                    {
                        "type": "condition",
                        "left": {"kind": "price", "field": "close"},
                        "operator": "<",
                        "right": {"kind": "number", "value": 0},
                    }
                ]
            },
            "position": {"mode": "fixed_qty", "value": 100},
            "order": {
                "type": "limit",
                "limit_offset_bps": 24.937655860349128,
                "time_in_force": "gtc",
                "stop_loss": {"value": 50},
                "take_profit": {"value": 5},
                **order,
            },
            "risk": {"max_symbol_pct": 100},
        }
    )


def scenario() -> pd.DataFrame:
    frame = daily()
    frame.iloc[30, frame.columns.get_loc("close")] = 100.25  # signal; limit = 100.00
    frame.iloc[31, :4] = [105, 110, 99, 100]  # O105 H110 L99 C100
    return frame


def minutes(path: list[tuple[float, float, float, float]]) -> pd.DataFrame:
    start = pd.Timestamp("2026-04-02 13:30", tz="UTC")  # 09:30 New York
    index = pd.date_range(start, periods=len(path), freq="1min")
    return pd.DataFrame(path, columns=["open", "high", "low", "close"], index=index).assign(
        volume=1000
    )


def test_limit_fill_then_same_bar_take_profit_is_not_assumed() -> None:
    frame = scenario()
    conservative = run_backtest(limit_rule(), {"AAA": frame}, slippage_bps=0)
    optimistic = run_backtest(limit_rule(), {"AAA": frame}, slippage_bps=0, intrabar="optimistic")
    assert conservative.trades[0]["entry_price"] == 100
    assert conservative.trades[0]["reason"] == "回测结束"
    assert conservative.trades[0]["pnl"] == 0
    assert optimistic.trades[0]["reason"] == "止盈" and optimistic.trades[0]["pnl"] == 500
    assert optimistic.trades[0]["intrabar"] == "ambiguous"
    assert conservative.metrics["intrabar_ambiguous"] == 1
    assert conservative.intrabar_windows[0]["symbol"] == "AAA"


def test_minute_paths_resolve_the_order_and_replay_identically() -> None:
    frame = scenario()
    high_first = {
        "AAA": minutes([(105, 110, 101, 102), (102, 102, 99, 100), (100, 100.5, 99.5, 100)])
    }
    low_first = {"AAA": minutes([(105, 105, 99, 100), (100, 110, 100, 108), (108, 108, 100, 100)])}
    a, _, model_a = run_stock_backtest(
        limit_rule(), {"AAA": frame}, minute_frames=high_first, slippage_bps=0
    )
    b, _, _ = run_stock_backtest(
        limit_rule(), {"AAA": frame}, minute_frames=low_first, slippage_bps=0
    )
    assert a.trades[0]["reason"] == "回测结束" and a.trades[0]["pnl"] == 0
    assert b.trades[0]["reason"] == "止盈" and b.trades[0]["pnl"] == 500
    assert b.trades[0]["intrabar"] == "resolved"
    assert model_a["intrabar_resolution"] == "1Min" and model_a["resolved_bars"] == 1
    assert "intrabar_scenarios" not in a.metrics  # fully resolved: no second scenario needed

    payload = {
        "strategy_id": "s",
        "start": frame.index[0].isoformat(),
        "end": frame.index[-1].isoformat(),
        "initial_cash": 100_000,
        "slippage_bps": 0,
        "commission": 0,
        "benchmark": "AAA",
    }
    artifact, metadata = pack_experiment(
        limit_rule().model_dump(mode="json"),
        payload,
        {"AAA": frame},
        {},
        minute_frames=low_first,
        fill_model=model_a,
    )
    replayed = replay_experiment(artifact)
    assert replayed.trades == b.trades
    assert metadata["fill_model"]["version"] == "bar-fill-v4"


def test_incomplete_or_ambiguous_minute_cannot_prove_execution_order():
    for path in [[(105, 110, 99, 100)], [(105, 106, 99, 100)], [(100, 110, 99, 100)]]:
        result, _, model = run_stock_backtest(
            limit_rule(), {"AAA": scenario()}, minute_frames={"AAA": minutes(path)}, slippage_bps=0
        )
        assert model["resolved_bars"] == 0
        assert result.metrics["intrabar_scenarios"]["optimistic"]["final_equity"] == 100500


def test_unresolved_ambiguity_reports_both_scenarios() -> None:
    result, _, model = run_stock_backtest(limit_rule(), {"AAA": scenario()}, slippage_bps=0)
    scenarios = result.metrics["intrabar_scenarios"]
    assert scenarios["conservative"]["final_equity"] == 100_000
    assert scenarios["optimistic"]["final_equity"] == 100_500
    assert model["ambiguous_bars"] == 1 and model["resolved_bars"] == 0


def test_short_gap_through_stop_fills_at_the_open() -> None:
    frame = daily()
    frame.iloc[30, frame.columns.get_loc("close")] = 100.25
    frame.iloc[31, :4] = [100, 100, 100, 100]  # short opens at 100
    frame.iloc[32, :4] = [108, 109, 107, 108]  # gaps above the 2% stop
    definition = RuleDefinition.model_validate(
        {
            "name": "S",
            "symbols": ["AAA"],
            "timeframe": "1Day",
            "warmup_bars": 30,
            "direction": "short",
            "entry": {
                "children": [
                    {
                        "type": "condition",
                        "left": {"kind": "price", "field": "close"},
                        "operator": "==",
                        "right": {"kind": "number", "value": 100.25},
                    }
                ]
            },
            "exit": {"children": []},
            "position": {"mode": "fixed_qty", "value": 10},
            "order": {"stop_loss": {"value": 2}, "take_profit": {"value": 10}},
            "risk": {"max_symbol_pct": 100},
        }
    )
    result = run_backtest(definition, {"AAA": frame}, slippage_bps=0)
    trade = result.trades[0]
    assert trade["side"] == "short" and trade["reason"] == "止损"
    assert trade["exit_price"] == 108  # the gap open, not the 102 stop level
    assert trade["pnl"] == -80
    assert "intrabar" not in trade
