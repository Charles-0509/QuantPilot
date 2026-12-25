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


def _multi_symbol_ambiguous_fixture(
    symbols: list[str],
    ambiguous_pairs: int,
    *,
    day_step: int = 2,
    feed: str | None = "iex",
) -> tuple[RuleDefinition, dict[str, pd.DataFrame], dict[str, pd.DataFrame]]:
    """Build a multi-symbol daily fixture where each symbol has ``ambiguous_pairs`` ambiguous bars."""
    total_days = 32 + ambiguous_pairs * day_step + 2
    index = pd.date_range(f"2026-01-02 {ET_MIDNIGHT}", periods=total_days, freq="B", tz="UTC")
    definition = RuleDefinition.model_validate(
        {
            "name": "MultiAmbiguous",
            "symbols": symbols,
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
            "position": {"mode": "fixed_qty", "value": 10},
            "order": {
                "stop_loss": {"value": 5},
                "take_profit": {"value": 5},
            },
            "risk": {"max_symbol_pct": 100, "cooldown_bars": 0},
        }
    )

    frames: dict[str, pd.DataFrame] = {}
    all_minutes: dict[str, pd.DataFrame] = {}
    for sym_idx, symbol in enumerate(symbols):
        frame = pd.DataFrame(
            {"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "volume": 1e6},
            index=index,
        )
        if feed is not None:
            frame.attrs["data_feed"] = feed
        minute_parts: list[pd.DataFrame] = []
        for pair_idx in range(ambiguous_pairs):
            signal_day = 30 + pair_idx * day_step
            ambig_day = signal_day + 1
            frame.iloc[signal_day, frame.columns.get_loc("close")] = 100.25
            frame.iloc[ambig_day, :4] = [100.0, 110.0, 90.0, 100.0]
            day_ts = index[ambig_day]
            bar_start = day_ts + pd.Timedelta(hours=8, minutes=30)
            # Alternate take-first vs stop-first so minute resolution genuinely changes outcomes.
            if (sym_idx + pair_idx) % 2 == 0:
                path = [
                    (100.0, 110.0, 100.0, 108.0),
                    (108.0, 108.0, 90.0, 95.0),
                    (95.0, 100.0, 95.0, 100.0),
                ]
            else:
                path = [
                    (100.0, 100.0, 90.0, 92.0),
                    (92.0, 110.0, 92.0, 105.0),
                    (105.0, 105.0, 100.0, 100.0),
                ]
            m_index = pd.date_range(bar_start, periods=len(path), freq="1min")
            minute_parts.append(
                pd.DataFrame(path, columns=["open", "high", "low", "close"], index=m_index).assign(
                    volume=1000
                )
            )
        # Also inject extra non-ambiguous day minutes to verify slicing keeps snapshots compact.
        extra_start = index[30] + pd.Timedelta(hours=8, minutes=30)
        extra_index = pd.date_range(extra_start, periods=2, freq="1min")
        minute_parts.append(
            pd.DataFrame(
                [(100.0, 100.5, 99.5, 100.25), (100.25, 100.5, 100.0, 100.25)],
                columns=["open", "high", "low", "close"],
                index=extra_index,
            ).assign(volume=500)
        )
        frames[symbol] = frame
        combined = pd.concat(minute_parts).sort_index()
        if feed is not None:
            combined.attrs["data_feed"] = feed
        all_minutes[symbol] = combined
    return definition, frames, all_minutes


def test_coalesce_respects_merge_gap_for_sparse_windows() -> None:
    from app.services.backtest_artifacts import _coalesce_intrabar_windows, _dedupe_intrabar_windows

    raw = [
        {
            "symbol": "AAA",
            "start": "2026-01-05T05:00:00+00:00",
            "end": "2026-01-06T05:00:00+00:00",
        },
        # Duplicate of first window
        {
            "symbol": "AAA",
            "start": "2026-01-05T05:00:00+00:00",
            "end": "2026-01-06T05:00:00+00:00",
        },
        # Same day, different symbol -> coalesced with first
        {
            "symbol": "BBB",
            "start": "2026-01-05T05:00:00+00:00",
            "end": "2026-01-06T05:00:00+00:00",
        },
        # 2 months later -> must NOT be merged into a multi-month chunk
        {
            "symbol": "AAA",
            "start": "2026-03-10T05:00:00+00:00",
            "end": "2026-03-11T05:00:00+00:00",
        },
    ]
    deduped = _dedupe_intrabar_windows(raw)
    assert len(deduped) == 3

    chunks = _coalesce_intrabar_windows(deduped)
    assert len(chunks) == 2
    assert chunks[0].symbols == ("AAA", "BBB")
    assert chunks[0].end - chunks[0].start == pd.Timedelta(days=1)
    assert chunks[1].symbols == ("AAA",)
    assert chunks[1].end - chunks[1].start == pd.Timedelta(days=1)


def test_batch_intrabar_fetch_verifies_feed_slices_windows_and_handles_partial_failure() -> None:
    symbols = ["AAA", "BBB"]
    definition, frames, all_minutes = _multi_symbol_ambiguous_fixture(
        symbols, ambiguous_pairs=4, day_step=10, feed="iex"
    )
    # 4 pairs spaced 10 days apart -> 4 separate multi-symbol chunks.
    batch_calls: list[tuple[list[str], pd.Timestamp, pd.Timestamp]] = []

    def fetch_batch(syms, start, end):
        batch_calls.append((list(syms), start, end))
        # Fail the 2nd chunk to verify graceful fallback for only affected windows.
        if len(batch_calls) == 2:
            raise RuntimeError("transient network failure")
        out = {}
        for symbol in syms:
            # Return full minute history (including out-of-window bars) to verify exact slicing.
            frame = all_minutes[symbol].copy()
            # Return mismatched feed for BBB on the 3rd chunk to verify feed check.
            frame.attrs["data_feed"] = (
                "sip" if (len(batch_calls) == 3 and symbol == "BBB") else "iex"
            )
            out[symbol] = frame
        return out

    result, minute_frames, fill_model = run_stock_backtest(
        definition,
        frames,
        fetch_minutes_batch=fetch_batch,
        intrabar_fetch_workers=1,
        slippage_bps=0,
    )

    assert len(batch_calls) == 4
    assert all(syms == ["AAA", "BBB"] for syms, _, _ in batch_calls)
    # 8 total ambiguous bars: chunk 2 failed (2 bars), chunk 3 BBB had wrong feed (1 bar) -> 5 resolved.
    assert fill_model["ambiguous_bars"] == 8
    assert fill_model["resolved_bars"] == 5
    assert "intrabar_scenarios" in result.metrics
    # Extra non-ambiguous day 30 bars must have been sliced out before building minute_frames.
    extra_day = frames["AAA"].index[30]
    for symbol, mframe in minute_frames.items():
        assert (mframe.index >= extra_day + pd.Timedelta(days=1)).all(), symbol


def test_sixty_window_batch_benchmark_and_regression() -> None:
    import threading
    import time

    symbols = ["AAA", "BBB", "CCC", "DDD"]
    definition, frames, all_minutes = _multi_symbol_ambiguous_fixture(
        symbols, ambiguous_pairs=15, day_step=2, feed="iex"
    )
    simulated_latency = 0.005  # 5ms per HTTP round-trip

    serial_calls: list[tuple[str, pd.Timestamp, pd.Timestamp]] = []

    def fetch_serial(symbol, start, end):
        time.sleep(simulated_latency)
        serial_calls.append((symbol, start, end))
        frame = all_minutes[symbol]
        sliced = frame.loc[(frame.index >= start) & (frame.index < end)].copy()
        sliced.attrs["data_feed"] = frame.attrs["data_feed"]
        return sliced

    t0 = time.perf_counter()
    serial_result, serial_minutes, serial_model = run_stock_backtest(
        definition, frames, fetch_minutes=fetch_serial, slippage_bps=0
    )
    serial_elapsed = time.perf_counter() - t0

    batch_lock = threading.Lock()
    batch_calls: list[tuple[list[str], pd.Timestamp, pd.Timestamp]] = []

    def fetch_batch(syms, start, end):
        time.sleep(simulated_latency)
        with batch_lock:
            batch_calls.append((list(syms), start, end))
        out = {}
        for symbol in syms:
            frame = all_minutes[symbol]
            sliced = frame.loc[(frame.index >= start) & (frame.index < end)].copy()
            sliced.attrs["data_feed"] = frame.attrs["data_feed"]
            out[symbol] = sliced
        return out

    t1 = time.perf_counter()
    batch_result, batch_minutes, batch_model = run_stock_backtest(
        definition, frames, fetch_minutes_batch=fetch_batch, slippage_bps=0
    )
    batch_elapsed = time.perf_counter() - t1

    # Baseline is 60 serial single-symbol calls; batched path must coalesce into far fewer multi-symbol calls.
    assert len(serial_calls) == 60
    assert len(batch_calls) < 15
    assert all(len(syms) == 4 for syms, _, _ in batch_calls)
    assert batch_elapsed < serial_elapsed

    # Exact parity on minute_frames, trades, and fill_model.
    assert batch_model == serial_model
    assert batch_result.trades == serial_result.trades
    assert set(batch_minutes.keys()) == set(serial_minutes.keys())
    for symbol in symbols:
        pd.testing.assert_frame_equal(batch_minutes[symbol], serial_minutes[symbol])
