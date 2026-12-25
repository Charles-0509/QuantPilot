"""Equivalence, call-count regression, and cache-isolation tests for prepared windows."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime

import numpy as np
import pandas as pd
import pytest
from app import api as api_module
from app.models import Strategy
from app.schemas import RuleDefinition
from app.services import backtest, indicators, research, rules
from app.services.backtest_artifacts import run_stock_backtest
from fastapi.testclient import TestClient
from tests.test_auth import auth_app as auth_fixture
from tests.test_auth import csrf_header, setup
from tests.test_intrabar_fills import limit_rule, minutes, scenario

auth_app = auth_fixture

SWEEP_DEFINITION = {
    "name": "缓存回归策略",
    "symbols": ["AAA", "BBB"],
    "timeframe": "1Day",
    "warmup_bars": 40,
    "entry": {
        "op": "AND",
        "children": [
            {
                "type": "condition",
                "left": {"kind": "price", "field": "close"},
                "operator": ">",
                "right": {"kind": "indicator", "indicator": "SMA", "params": {"period": 10}},
            },
            {
                "type": "condition",
                "left": {"kind": "indicator", "indicator": "RSI", "params": {"period": 14}},
                "operator": ">",
                "right": {"kind": "number", "value": 45},
            },
            {
                "type": "condition",
                "left": {"kind": "indicator", "indicator": "EMA", "params": {"period": 20}},
                "operator": ">",
                "right": {"kind": "indicator", "indicator": "EMA", "params": {"period": 50}},
            },
        ],
    },
    "exit": {
        "op": "OR",
        "children": [
            {
                "type": "condition",
                "left": {"kind": "price", "field": "close"},
                "operator": "<",
                "right": {"kind": "indicator", "indicator": "SMA", "params": {"period": 20}},
            },
            {
                "type": "condition",
                "left": {"kind": "indicator", "indicator": "RSI", "params": {"period": 14}},
                "operator": "<",
                "right": {"kind": "number", "value": 35},
            },
        ],
    },
    "position": {"mode": "percent_equity", "value": 8},
    "order": {
        "stop_loss": {"mode": "atr", "value": 0.4, "atr_period": 14},
        "take_profit": {"mode": "atr", "value": 0.4, "atr_period": 14},
    },
    "risk": {"max_symbol_pct": 50},
}


def make_wave_frame(seed: float, days: int = 650, *, wide_bars: bool = False) -> pd.DataFrame:
    index = pd.date_range("2024-01-02 05:00", periods=days, freq="D", tz="UTC")
    t = np.arange(days, dtype=float)
    closes = 100.0 + 10.0 * np.sin(t / (9.0 + seed)) + t * 0.02 * seed
    spread = np.full(days, 0.015)
    if wide_bars:
        spread[::5] = 0.12
    return pd.DataFrame(
        {
            "open": closes,
            "high": closes * (1.0 + spread),
            "low": closes * (1.0 - spread),
            "close": closes,
            "volume": 1_000_000.0,
        },
        index=index,
    )


class StudyBroker:
    configured = True
    supports_fractional = True

    def __init__(self, frames: dict[str, pd.DataFrame]):
        self._frames = frames

    def get_bars(self, symbols, timeframe, start, end, use_cache=False, **_kwargs):
        return {symbol: self._frames[symbol].copy() for symbol in symbols}


def test_add_trials_and_evaluate_study_match_uncached_runs_bit_for_bit(
    auth_app,
    monkeypatch,
) -> None:
    app, sessions = auth_app
    monkeypatch.setattr(api_module, "SessionLocal", sessions)
    frames = {
        "AAA": make_wave_frame(1.0, wide_bars=True),
        "BBB": make_wave_frame(2.0, wide_bars=True),
        "SPY": make_wave_frame(0.5),
    }
    app.dependency_overrides[api_module.get_alpaca] = lambda: StudyBroker(frames)

    train_start = datetime(2024, 3, 1, tzinfo=UTC)
    train_end = datetime(2025, 2, 1, tzinfo=UTC)
    oos_end = datetime(2025, 10, 1, tzinfo=UTC)

    with TestClient(app) as client:
        setup(client)
        with sessions() as db:
            db.add(
                Strategy(
                    id="s-cache",
                    owner_user_id=1,
                    name="缓存回归策略",
                    definition=SWEEP_DEFINITION,
                    version=1,
                )
            )
            db.commit()

        headers = csrf_header(client)
        created = client.post(
            "/api/research/studies",
            headers=headers,
            json={
                "strategy_id": "s-cache",
                "train_start": train_start.isoformat(),
                "train_end": train_end.isoformat(),
                "oos_end": oos_end.isoformat(),
                "benchmark": "SPY",
            },
        )
        assert created.status_code == 202, created.text
        study_id = created.json()["id"]

        sweep = client.post(
            f"/api/research/studies/{study_id}/trials",
            headers=headers,
            json={"mode": "neighbors"},
        )
        assert sweep.status_code == 202, sweep.text
        study = client.get(f"/api/research/studies/{study_id}").json()
        params = study["parameters"]

        # Compare every neighbor trial metric against an uncached single-window run.
        variants = research.neighbor_variants(SWEEP_DEFINITION)
        assert len(variants) == research.MAX_NEIGHBOR_TRIALS
        neighbor_trials = [t for t in study["trials"] if t["kind"] == "neighbor"]
        assert len(neighbor_trials) == len(variants)

        for trial, (label, defn) in zip(neighbor_trials, variants, strict=True):
            assert trial["label"] == label
            uncached = research.run_window(defn, frames, train_start, train_end, params)
            assert trial["metrics"] == research.summarize(uncached)

        # Freeze base trial and evaluate OOS across all 5 stress scenarios.
        base_id = study["trials"][0]["id"]
        frozen = client.post(
            f"/api/research/studies/{study_id}/freeze",
            headers=headers,
            json={"trial_id": base_id},
        )
        assert frozen.status_code == 200
        evaluated = client.post(f"/api/research/studies/{study_id}/evaluate", headers=headers)
        assert evaluated.status_code == 202
        study = client.get(f"/api/research/studies/{study_id}").json()
        report = study["report"]

        uncached_oos = research.run_window(SWEEP_DEFINITION, frames, train_end, oos_end, params)
        assert report["out_of_sample"] == research.summarize(uncached_oos)
        assert report["intrabar_scenarios"] == (uncached_oos.metrics or {}).get(
            "intrabar_scenarios"
        )
        assert report["intrabar_scenarios"] is not None

        for row, (label, slip, extra) in zip(
            report["stress"], research.STRESS_SCENARIOS, strict=True
        ):
            expected_res = research.run_window(
                SWEEP_DEFINITION,
                frames,
                train_end,
                oos_end,
                params,
                slippage_scale=slip,
                extra_commission=extra,
            )
            assert row == {
                "label": label,
                "slippage_bps": params["slippage_bps"] * slip,
                "extra_commission": extra,
                **research.summarize(expected_res),
            }


def test_sweep_and_evaluation_do_not_repeat_window_normalization_or_unchanged_indicators(
    auth_app,
    monkeypatch,
) -> None:
    app, sessions = auth_app
    monkeypatch.setattr(api_module, "SessionLocal", sessions)
    frames = {
        "AAA": make_wave_frame(1.0, wide_bars=True),
        "BBB": make_wave_frame(2.0, wide_bars=True),
        "SPY": make_wave_frame(0.5),
    }
    app.dependency_overrides[api_module.get_alpaca] = lambda: StudyBroker(frames)

    train_start = datetime(2024, 3, 1, tzinfo=UTC)
    train_end = datetime(2025, 2, 1, tzinfo=UTC)
    oos_end = datetime(2025, 10, 1, tzinfo=UTC)

    counts = {
        "ensure_frame": 0,
        "build_benchmark_curve": 0,
        "indicator_series_normalized": 0,
        "compute_indicator": 0,
        "atr": 0,
    }

    orig_ensure_frame = indicators.ensure_frame
    orig_build_benchmark = backtest.build_benchmark_curve
    orig_ind_norm = indicators.indicator_series_normalized
    orig_compute_ind = indicators._compute_indicator_series
    orig_atr = backtest.atr

    def spy_ensure_frame(frame):
        counts["ensure_frame"] += 1
        return orig_ensure_frame(frame)

    def spy_build_benchmark(*args, **kwargs):
        counts["build_benchmark_curve"] += 1
        return orig_build_benchmark(*args, **kwargs)

    def spy_ind_norm(*args, **kwargs):
        counts["indicator_series_normalized"] += 1
        return orig_ind_norm(*args, **kwargs)

    def spy_compute_ind(*args, **kwargs):
        counts["compute_indicator"] += 1
        return orig_compute_ind(*args, **kwargs)

    def spy_atr(*args, **kwargs):
        counts["atr"] += 1
        return orig_atr(*args, **kwargs)

    monkeypatch.setattr(indicators, "ensure_frame", spy_ensure_frame)
    monkeypatch.setattr(backtest, "ensure_frame", spy_ensure_frame)
    monkeypatch.setattr(rules, "ensure_frame", spy_ensure_frame)
    monkeypatch.setattr(backtest, "build_benchmark_curve", spy_build_benchmark)
    monkeypatch.setattr(indicators, "indicator_series_normalized", spy_ind_norm)
    monkeypatch.setattr(rules, "indicator_series_normalized", spy_ind_norm)
    monkeypatch.setattr(indicators, "_compute_indicator_series", spy_compute_ind)
    monkeypatch.setattr(backtest, "atr", spy_atr)

    with TestClient(app) as client:
        setup(client)
        with sessions() as db:
            db.add(
                Strategy(
                    id="s-count",
                    owner_user_id=1,
                    name="缓存回归策略",
                    definition=SWEEP_DEFINITION,
                    version=1,
                )
            )
            db.commit()

        headers = csrf_header(client)
        created = client.post(
            "/api/research/studies",
            headers=headers,
            json={
                "strategy_id": "s-count",
                "train_start": train_start.isoformat(),
                "train_end": train_end.isoformat(),
                "oos_end": oos_end.isoformat(),
                "benchmark": "SPY",
            },
        )
        assert created.status_code == 202
        study_id = created.json()["id"]

        # Reset counters before 16-trial neighbor sweep.
        for key in counts:
            counts[key] = 0

        sweep = client.post(
            f"/api/research/studies/{study_id}/trials",
            headers=headers,
            json={"mode": "neighbors"},
        )
        assert sweep.status_code == 202
        # 2 symbols + 1 benchmark = 3 ensure_frame calls across all 16 trials (and all intrabar passes).
        assert counts["ensure_frame"] == 3
        assert counts["build_benchmark_curve"] == 1
        # ATR period 14 is shared across stop_loss, take_profit, and all 16 trials -> once per symbol.
        assert counts["atr"] == 2
        # Without caching, 16 trials x 2 symbols x 10 operands = 320+ computations (or 640+ with optimistic pass).
        # With tree + indicator caching, only the 22 unique operands per symbol across all 16 trials are computed.
        assert counts["compute_indicator"] == 44

        study = client.get(f"/api/research/studies/{study_id}").json()
        base_id = study["trials"][0]["id"]
        assert (
            client.post(
                f"/api/research/studies/{study_id}/freeze",
                headers=headers,
                json={"trial_id": base_id},
            ).status_code
            == 200
        )

        # Reset counters before 5-scenario OOS evaluation.
        for key in counts:
            counts[key] = 0

        evaluated = client.post(f"/api/research/studies/{study_id}/evaluate", headers=headers)
        assert evaluated.status_code == 202
        # 2 symbols + 1 benchmark = 3 ensure_frame calls across all 5 stress scenarios & intrabar passes.
        assert counts["ensure_frame"] == 3
        assert counts["build_benchmark_curve"] == 1
        # Entry (3 conditions = 6 operands) + Exit (2 conditions = 4 operands) = 10 operand lookups per symbol,
        # evaluated ONCE total (not 5x or 10x).
        assert counts["indicator_series_normalized"] == 20
        # Shared operands (close, RSI(14)) are computed only once per symbol -> 8 unique operands per symbol = 16.
        assert counts["compute_indicator"] == 16
        assert counts["atr"] == 2


def test_run_stock_backtest_preprocesses_once_across_probe_conservative_and_optimistic(
    monkeypatch,
) -> None:
    frame = scenario()
    benchmark = frame.copy()
    rule = limit_rule()

    counts = {
        "ensure_frame": 0,
        "build_benchmark_curve": 0,
        "indicator_series_normalized": 0,
        "compute_indicator": 0,
    }

    orig_ensure_frame = indicators.ensure_frame
    orig_build_benchmark = backtest.build_benchmark_curve
    orig_ind_norm = indicators.indicator_series_normalized
    orig_compute_ind = indicators._compute_indicator_series

    def spy_ensure_frame(df):
        counts["ensure_frame"] += 1
        return orig_ensure_frame(df)

    def spy_build_benchmark(*args, **kwargs):
        counts["build_benchmark_curve"] += 1
        return orig_build_benchmark(*args, **kwargs)

    def spy_ind_norm(*args, **kwargs):
        counts["indicator_series_normalized"] += 1
        return orig_ind_norm(*args, **kwargs)

    def spy_compute_ind(*args, **kwargs):
        counts["compute_indicator"] += 1
        return orig_compute_ind(*args, **kwargs)

    monkeypatch.setattr(indicators, "ensure_frame", spy_ensure_frame)
    monkeypatch.setattr(backtest, "ensure_frame", spy_ensure_frame)
    monkeypatch.setattr(rules, "ensure_frame", spy_ensure_frame)
    monkeypatch.setattr(backtest, "build_benchmark_curve", spy_build_benchmark)
    monkeypatch.setattr(indicators, "indicator_series_normalized", spy_ind_norm)
    monkeypatch.setattr(rules, "indicator_series_normalized", spy_ind_norm)
    monkeypatch.setattr(indicators, "_compute_indicator_series", spy_compute_ind)

    # Return an incomplete minute path so all 3 passes execute: probe, conservative, and optimistic.
    fetched = 0

    def fetch_minutes(symbol, start, end):
        nonlocal fetched
        fetched += 1
        return minutes([(105, 110, 99, 100)])

    result, _, model = run_stock_backtest(
        rule,
        {"AAA": frame},
        fetch_minutes=fetch_minutes,
        slippage_bps=0,
        benchmark=benchmark,
    )

    assert fetched == 1
    assert model["ambiguous_bars"] == 1 and model["resolved_bars"] == 0
    assert result.metrics["intrabar_scenarios"]["conservative"]["final_equity"] == 100_000
    assert result.metrics["intrabar_scenarios"]["optimistic"]["final_equity"] == 100_500
    # 1 symbol + 1 benchmark = 2 ensure_frame calls across all 3 passes.
    assert counts["ensure_frame"] == 2
    assert counts["build_benchmark_curve"] == 1
    # Entry has 2 operands (close, 100.25) and Exit has 2 operands (close, 0) -> 4 lookups, 3 unique computations.
    assert counts["indicator_series_normalized"] == 4
    assert counts["compute_indicator"] == 3


def test_prepared_window_caches_are_isolated_and_arrays_are_readonly() -> None:
    frame = make_wave_frame(1.0, days=120)
    window = backtest.prepare_market_window({"AAA": frame}, benchmark=frame, initial_cash=100_000)

    market = window.symbols["AAA"]
    for arr in (market.open, market.high, market.low, market.close, market.positions):
        assert not arr.flags.writeable
        with pytest.raises(ValueError):
            arr[0] = 0

    base = RuleDefinition.model_validate(
        {
            "name": "KeyCheck",
            "symbols": ["AAA"],
            "timeframe": "1Day",
            "warmup_bars": 30,
            "entry": {
                "children": [
                    {
                        "type": "condition",
                        "left": {"kind": "price", "field": "close", "offset": 0},
                        "operator": ">",
                        "right": {
                            "kind": "indicator",
                            "indicator": "SMA",
                            "params": {"period": 10},
                            "offset": 0,
                        },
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
            "order": {
                "stop_loss": {"mode": "atr", "value": 2.0, "atr_period": 10},
                "take_profit": {"mode": "atr", "value": 4.0, "atr_period": 14},
            },
        }
    )

    sig_base = backtest.prepare_backtest_signals(base, window)
    aaa_sig = sig_base.symbol_signals["AAA"]
    assert not aaa_sig.entry.flags.writeable
    assert not aaa_sig.exit.flags.writeable
    assert aaa_sig.stop_atr is not None and not aaa_sig.stop_atr.flags.writeable
    assert aaa_sig.take_atr is not None and not aaa_sig.take_atr.flags.writeable
    assert not np.array_equal(aaa_sig.stop_atr, aaa_sig.take_atr, equal_nan=True)

    # Mutating offset must not collide with offset=0.
    offset_dict = deepcopy(base.model_dump(mode="json"))
    offset_dict["entry"]["children"][0]["right"]["offset"] = 2
    sig_offset = backtest.prepare_backtest_signals(
        RuleDefinition.model_validate(offset_dict), window
    )
    assert not np.array_equal(
        sig_base.symbol_signals["AAA"].entry, sig_offset.symbol_signals["AAA"].entry
    )

    # Mutating ATR period must not collide with cached ATR.
    atr_dict = deepcopy(base.model_dump(mode="json"))
    atr_dict["order"]["stop_loss"]["atr_period"] = 20
    sig_atr = backtest.prepare_backtest_signals(RuleDefinition.model_validate(atr_dict), window)
    assert not np.array_equal(
        sig_base.symbol_signals["AAA"].stop_atr,
        sig_atr.symbol_signals["AAA"].stop_atr,
        equal_nan=True,
    )
