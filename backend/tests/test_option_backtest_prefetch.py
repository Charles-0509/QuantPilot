"""Tests for option backtest chain prefetching, candidate bar batching, and replay parity."""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any

import pandas as pd
import pytest
from app.schemas import BacktestRequest, RuleDefinition
from app.services.backtest_artifacts import pack_experiment, replay_experiment
from app.services.instruments import option_symbol
from app.services.option_backtest import (
    CONTRACT_PREFETCH_WINDOW_DAYS,
    LISTING_CANDIDATES,
    RecordingOptionHistory,
    ReplayOptionHistory,
    run_option_backtest,
)
from tests.test_short_and_options import OPTION_CONFIG, condition, daily_frame, option_definition


class MockAlpacaOptionClient:
    """In-memory Alpaca option client that records every contract and bar request."""

    def __init__(
        self,
        contracts: list[dict[str, Any]],
        bars_by_symbol: dict[str, pd.DataFrame],
    ):
        self._contracts = contracts
        self._bars_by_symbol = bars_by_symbol
        self.contract_calls: list[dict[str, Any]] = []
        self.bar_calls: list[dict[str, Any]] = []

    def get_option_contracts(
        self,
        underlying: str,
        *,
        right: str,
        expiration_gte: date,
        expiration_lte: date,
        strike_gte: float | None = None,
        strike_lte: float | None = None,
        include_expired: bool = False,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        self.contract_calls.append(
            {
                "underlying": underlying,
                "right": right,
                "expiration_gte": expiration_gte,
                "expiration_lte": expiration_lte,
                "strike_gte": strike_gte,
                "strike_lte": strike_lte,
                "include_expired": include_expired,
            }
        )
        matched: list[dict[str, Any]] = []
        for contract in self._contracts:
            exp = date.fromisoformat(contract["expiration_date"])
            strike = float(contract["strike_price"])
            if contract.get("underlying", underlying).upper() != underlying.upper():
                continue
            if contract["type"] != right:
                continue
            if exp < expiration_gte or exp > expiration_lte:
                continue
            if strike_gte is not None and strike < float(f"{strike_gte:.2f}"):
                continue
            if strike_lte is not None and strike > float(f"{strike_lte:.2f}"):
                continue
            matched.append(dict(contract))
        return matched

    def get_option_bars(
        self,
        symbols: list[str],
        timeframe: str,
        start,
        end,
    ) -> dict[str, pd.DataFrame]:
        self.bar_calls.append(
            {
                "symbols": list(symbols),
                "timeframe": timeframe,
                "start": start,
                "end": end,
            }
        )
        return {
            symbol: self._bars_by_symbol.get(symbol, pd.DataFrame()).copy() for symbol in symbols
        }


def _build_50_signal_fixture():
    """Create a 1-underlying daily series with >= 50 alternating entry/exit signals."""
    # 30 warmup bars, then 55 alternating entry (>100) / exit (<100) cycles = 110 bars.
    warmup = [100.0] * 30
    pattern: list[float] = []
    for i in range(55):
        # Slightly vary spot price across the 55 signals so exact-keyed strike bounds differ every time.
        entry_price = 101.0 + (i % 15) * 0.5
        exit_price = 99.0 - (i % 5) * 0.2
        pattern.extend([entry_price, exit_price])
    underlying = daily_frame(warmup + pattern, start="2024-03-01")
    start_ts = underlying.index[30]
    end_ts = underlying.index[-1]

    # Build weekly Friday expirations covering the entire backtest + max_dte window.
    first_date = underlying.index[0].tz_convert("America/New_York").date()
    last_date = underlying.index[-1].tz_convert("America/New_York").date() + timedelta(days=60)
    expirations: list[date] = []
    cursor = first_date
    while cursor <= last_date:
        if cursor.weekday() == 4:  # Friday
            expirations.append(cursor)
        cursor += timedelta(days=1)

    contracts: list[dict[str, Any]] = []
    bars_by_symbol: dict[str, pd.DataFrame] = {}
    strikes = [95.0, 100.0, 105.0, 110.0]
    for exp in expirations:
        for strike in strikes:
            sym = option_symbol("SPY", exp, "call", strike)
            contracts.append(
                {
                    "symbol": sym,
                    "underlying": "SPY",
                    "type": "call",
                    "style": "american",
                    "tradable": True,
                    "expiration_date": exp.isoformat(),
                    "strike_price": f"{strike:.2f}",
                    "status": "inactive",
                }
            )
            # Option bars trade from 50 days before expiration through expiration.
            exp_ts = pd.Timestamp(exp, tz="America/New_York").tz_convert("UTC")
            open_ts = exp_ts - pd.Timedelta(days=50)
            idx = underlying.index[(underlying.index >= open_ts) & (underlying.index <= exp_ts)]
            if len(idx) == 0:
                continue
            # Deterministic smooth premium curve.
            prices = [2.0 + 0.05 * (k % 7) for k in range(len(idx))]
            bars_by_symbol[sym] = pd.DataFrame(
                {
                    "open": prices,
                    "high": [p * 1.02 for p in prices],
                    "low": [p * 0.98 for p in prices],
                    "close": prices,
                    "volume": 500.0,
                },
                index=idx,
            )

    def_dict = option_definition(
        timeframe="1Day",
        warmup_bars=30,
        entry=condition(">", 100),
        exit=condition("<", 100),
        option={
            **OPTION_CONFIG,
            "min_dte": 14,
            "max_dte": 45,
            "stop_loss_pct": None,
            "take_profit_pct": None,
            "close_dte": 1,
        },
        risk={"max_symbol_pct": 25, "max_positions": 8, "cooldown_bars": 0},
    )
    definition_model = RuleDefinition.model_validate(def_dict)
    return definition_model, def_dict, underlying, start_ts, end_ts, contracts, bars_by_symbol


def test_50_signal_backtest_prefetches_contracts_in_o1_chunks_and_matches_legacy():
    definition_model, _def_dict, underlying, start_ts, end_ts, contracts, bars_by_symbol = (
        _build_50_signal_fixture()
    )

    # 1. Optimized run using RecordingOptionHistory (prefetches contracts + batches bars).
    optimized_client = MockAlpacaOptionClient(contracts, bars_by_symbol)
    optimized_history = RecordingOptionHistory(optimized_client, definition_model.timeframe)
    optimized_result = run_option_backtest(
        definition_model,
        {"SPY": underlying},
        optimized_history,
        slippage_bps=5,
        start=start_ts,
        end=end_ts,
    )

    # Verify we actually executed >= 50 trades (one per entry/exit cycle).
    assert len(optimized_result.trades) >= 50

    # Regression guard: contract discovery calls must scale with 60-day chunks, NOT 50+ entry signals.
    expected_span_days = (
        (underlying.index[-1].tz_convert("America/New_York").date() + timedelta(days=45))
        - (start_ts.tz_convert("America/New_York").date() + timedelta(days=14))
    ).days + 1
    expected_chunks = math.ceil(expected_span_days / CONTRACT_PREFETCH_WINDOW_DAYS)
    assert len(optimized_client.contract_calls) == expected_chunks
    assert len(optimized_client.contract_calls) <= 5  # O(1) chunks instead of 50+ per-signal calls

    # Verify chunk windows are <= CONTRACT_PREFETCH_WINDOW_DAYS, contiguous, and non-overlapping.
    for idx, call in enumerate(optimized_client.contract_calls):
        span = (call["expiration_lte"] - call["expiration_gte"]).days + 1
        assert 1 <= span <= CONTRACT_PREFETCH_WINDOW_DAYS
        assert call["include_expired"] is True
        if idx > 0:
            prev_end = optimized_client.contract_calls[idx - 1]["expiration_lte"]
            assert call["expiration_gte"] == prev_end + timedelta(days=1)

    # 2. Legacy baseline double (no prefetch_contracts / no prefetch_bars: per-signal contracts + serial bars).
    class LegacyPerSignalHistory:
        def __init__(self, client: MockAlpacaOptionClient):
            self.client = client
            self.frames: dict[str, pd.DataFrame] = {}

        def contracts(
            self, underlying, right, expiration_gte, expiration_lte, strike_gte, strike_lte
        ):
            return self.client.get_option_contracts(
                underlying,
                right=right,
                expiration_gte=expiration_gte,
                expiration_lte=expiration_lte,
                strike_gte=strike_gte,
                strike_lte=strike_lte,
                include_expired=True,
            )

        def bars(self, symbol, start, end):
            if symbol not in self.frames:
                fetched = self.client.get_option_bars(
                    [symbol], definition_model.timeframe, start.to_pydatetime(), end.to_pydatetime()
                )
                self.frames[symbol] = fetched.get(symbol, pd.DataFrame())
            return self.frames[symbol]

    legacy_client = MockAlpacaOptionClient(contracts, bars_by_symbol)
    legacy_result = run_option_backtest(
        definition_model,
        {"SPY": underlying},
        LegacyPerSignalHistory(legacy_client),
        slippage_bps=5,
        start=start_ts,
        end=end_ts,
    )

    assert len(legacy_client.contract_calls) >= 50
    assert optimized_result.trades == legacy_result.trades
    assert optimized_result.equity_curve == legacy_result.equity_curve
    assert optimized_result.metrics == legacy_result.metrics


def test_candidate_bar_batching_fetches_uncached_candidates_in_one_call_and_preserves_rank_order():
    """When first 3 ranked candidates lack pre-signal bars, 1 batched bar call covers all uncached candidates."""
    underlying = daily_frame([100.0] * 31 + [101.0, 102.0, 103.0], start="2025-03-03")
    signal_day = underlying.index[30]
    expiry = (signal_day.tz_convert("America/New_York") + pd.Timedelta(days=30)).date()

    # Create 6 ranked candidates at the same expiry with strikes moving away from ATM=100.
    # Rank order for ATM call (tie prefers OTM = higher strike):
    # 1: 100.0 (listed after signal)
    # 2: 101.0 (never traded / empty)
    # 3: 99.0  (listed after signal)
    # 4: 102.0 (listed BEFORE signal -> must be selected!)
    # 5: 98.0  (listed BEFORE signal -> lower rank than 102.0, must NOT be selected)
    # 6: 103.0 (listed BEFORE signal)
    strikes = [100.0, 101.0, 99.0, 102.0, 98.0, 103.0]
    symbols = [option_symbol("SPY", expiry, "call", s) for s in strikes]

    def make_bars(index: pd.DatetimeIndex, price: float) -> pd.DataFrame:
        return pd.DataFrame(
            {"open": price, "high": price, "low": price, "close": price, "volume": 50.0},
            index=index,
        )

    contracts = [
        {
            "symbol": sym,
            "underlying": "SPY",
            "type": "call",
            "style": "american",
            "tradable": True,
            "expiration_date": expiry.isoformat(),
            "strike_price": f"{strike:.2f}",
            "status": "active",
        }
        for sym, strike in zip(symbols, strikes, strict=True)
    ]
    bars_by_symbol = {
        symbols[0]: make_bars(underlying.index[31:], 3.0),  # listed after signal
        symbols[1]: pd.DataFrame(),  # never traded
        symbols[2]: make_bars(underlying.index[31:], 3.2),  # listed after signal
        symbols[3]: make_bars(underlying.index[25:], 2.5),  # 4th ranked, valid pre-signal bar
        symbols[4]: make_bars(underlying.index[25:], 2.8),  # 5th ranked, also valid
        symbols[5]: make_bars(underlying.index[25:], 2.1),  # 6th ranked, also valid
    }

    client = MockAlpacaOptionClient(contracts, bars_by_symbol)
    history = RecordingOptionHistory(client, "1Day")
    model = RuleDefinition.model_validate(
        option_definition(
            timeframe="1Day",
            option={
                **OPTION_CONFIG,
                "min_dte": 20,
                "max_dte": 40,
                "take_profit_pct": None,
                "stop_loss_pct": None,
            },
        )
    )

    result = run_option_backtest(
        model, {"SPY": underlying}, history, slippage_bps=0, start=signal_day
    )

    # Exact rank_contracts() preference order selects the 4th candidate (strike 102.0).
    assert len(result.trades) == 1
    assert result.trades[0]["symbol"] == symbols[3]

    # Regression guard: exactly 1 batched get_option_bars() call covering all 6 uncached candidates.
    assert len(client.bar_calls) == 1
    assert client.bar_calls[0]["symbols"] == symbols[:LISTING_CANDIDATES]
    assert len(client.contract_calls) == 1


def test_pack_and_replay_identical_for_prefetched_and_legacy_chain_key_artifacts():
    """Both new prefetched-catalog artifacts and legacy per-signal chain_key artifacts replay identically."""
    definition_model, def_dict, underlying, start_ts, end_ts, contracts, bars_by_symbol = (
        _build_50_signal_fixture()
    )
    payload_dict = BacktestRequest(
        strategy_id="strat-opt-1",
        start=start_ts.to_pydatetime(),
        end=end_ts.to_pydatetime(),
        initial_cash=100_000,
        slippage_bps=5,
        commission=0,
        benchmark="SPY",
    ).model_dump(mode="json")
    risk_settings = {"max_positions": 8, "max_symbol_pct": 25, "max_total_exposure_pct": 100}

    # 1. Live run with prefetched catalog.
    client = MockAlpacaOptionClient(contracts, bars_by_symbol)
    history = RecordingOptionHistory(client, definition_model.timeframe)
    live_result = run_option_backtest(
        definition_model,
        {"SPY": underlying},
        history,
        initial_cash=100_000,
        slippage_bps=5,
        commission=0,
        benchmark=underlying.loc[underlying.index >= start_ts],
        start=start_ts,
        end=end_ts,
        risk_settings=risk_settings,
    )

    # New artifact stores only the prefetched envelope key(s), not 50+ per-signal keys.
    assert len(history.chains) == 1
    new_bundle, new_meta = pack_experiment(
        def_dict,
        payload_dict,
        {"SPY": underlying, **history.frames},
        risk_settings,
        option_chains=history.chains,
    )
    assert new_meta["option_chains_sha256"]

    replayed_new = replay_experiment(new_bundle)
    assert replayed_new.trades == live_result.trades
    assert replayed_new.equity_curve == live_result.equity_curve
    assert replayed_new.metrics == live_result.metrics

    # 2. Construct a legacy artifact where option_chains is keyed by exact per-signal chain_key.
    legacy_chains: dict[str, list[dict[str, Any]]] = {}

    class LegacyRecorder:
        def __init__(self):
            self.frames: dict[str, pd.DataFrame] = {}

        def contracts(self, underlying_sym, right, exp_gte, exp_lte, strike_gte, strike_lte):
            key = RecordingOptionHistory.chain_key(
                underlying_sym, right, exp_gte, exp_lte, strike_gte, strike_lte
            )
            if key not in legacy_chains:
                rows = client.get_option_contracts(
                    underlying_sym,
                    right=right,
                    expiration_gte=exp_gte,
                    expiration_lte=exp_lte,
                    strike_gte=strike_gte,
                    strike_lte=strike_lte,
                    include_expired=True,
                )
                legacy_chains[key] = [
                    {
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
                    }
                    | {"tradable": True}
                    for row in rows
                ]
            return legacy_chains[key]

        def bars(self, symbol, start, end):
            if symbol not in self.frames:
                self.frames[symbol] = bars_by_symbol.get(symbol, pd.DataFrame()).copy()
            return self.frames[symbol]

    legacy_rec = LegacyRecorder()
    legacy_live = run_option_backtest(
        definition_model,
        {"SPY": underlying},
        legacy_rec,
        initial_cash=100_000,
        slippage_bps=5,
        commission=0,
        benchmark=underlying.loc[underlying.index >= start_ts],
        start=start_ts,
        end=end_ts,
        risk_settings=risk_settings,
    )
    assert len(legacy_chains) >= 50

    legacy_bundle, legacy_meta = pack_experiment(
        def_dict,
        payload_dict,
        {"SPY": underlying, **legacy_rec.frames},
        risk_settings,
        option_chains=legacy_chains,
    )
    assert legacy_meta["option_chains_sha256"]

    replayed_legacy = replay_experiment(legacy_bundle)
    assert replayed_legacy.trades == live_result.trades == legacy_live.trades
    assert replayed_legacy.equity_curve == live_result.equity_curve == legacy_live.equity_curve
    assert replayed_legacy.metrics == live_result.metrics == legacy_live.metrics


def test_replay_option_history_raises_when_missing_chain_and_deduplicates_prefetch():
    replay = ReplayOptionHistory({}, {})
    with pytest.raises(ValueError, match="回测快照缺少期权合约列表"):
        replay.contracts("SPY", "call", date(2025, 4, 1), date(2025, 5, 1), 80.0, 120.0)

    # Deduplication across overlapping/duplicate rows returned by client.
    dup_row = {
        "symbol": option_symbol("SPY", date(2025, 5, 16), "call", 100.0),
        "underlying": "SPY",
        "type": "call",
        "style": "american",
        "tradable": True,
        "expiration_date": "2025-05-16",
        "strike_price": "100.00",
        "status": "active",
    }
    client = MockAlpacaOptionClient([dup_row, dup_row], {})
    history = RecordingOptionHistory(client, "1Day")
    prefetched = history.prefetch_contracts(
        "SPY", "call", date(2025, 4, 1), date(2025, 9, 1), 80.0, 120.0
    )
    assert len(prefetched) == 1
    # 154 days / 60-day slices = 3 slices.
    assert len(client.contract_calls) == 3
    # Subsequent subset query serves from memory with zero extra broker calls.
    subset = history.contracts("SPY", "call", date(2025, 5, 1), date(2025, 6, 1), 90.0, 110.0)
    assert len(subset) == 1
    assert len(client.contract_calls) == 3
