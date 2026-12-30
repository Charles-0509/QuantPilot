"""Checklist 03 and 07: explain where a backtest and Paper (or SIP and IEX) diverge."""

import pandas as pd
from app.schemas import RuleDefinition
from app.services.backtest import run_backtest
from app.services.backtest_artifacts import pack_experiment, replay_experiment
from app.services.backtest_compare import compare_feeds, compare_with_paper


def frame(closes) -> pd.DataFrame:
    index = pd.date_range("2026-01-05 05:00", periods=len(closes), freq="D", tz="UTC")
    return pd.DataFrame(
        {"open": closes, "high": closes, "low": closes, "close": closes, "volume": 1e6}, index=index
    )


def definition(**overrides) -> RuleDefinition:
    data = {
        "name": "C",
        "symbols": ["AAA", "BBB"],
        "timeframe": "1Day",
        "warmup_bars": 30,
        "entry": {
            "children": [
                {
                    "type": "condition",
                    "left": {"kind": "price", "field": "close"},
                    "operator": ">",
                    "right": {"kind": "number", "value": 100},
                }
            ]
        },
        "exit": {
            "children": [
                {
                    "type": "condition",
                    "left": {"kind": "price", "field": "close"},
                    "operator": "<",
                    "right": {"kind": "number", "value": 100},
                }
            ]
        },
        "position": {"mode": "percent_equity", "value": 10},
        "risk": {"max_symbol_pct": 100},
    }
    data.update(overrides)
    return RuleDefinition.model_validate(data)


def test_frozen_inputs_replay_to_identical_decisions() -> None:
    bars = {
        "AAA": frame([100] * 30 + [101, 102, 99, 98, 101, 103]),
        "BBB": frame([100] * 30 + [99, 101, 101, 97, 96, 95]),
    }
    first = run_backtest(definition(), bars, slippage_bps=5)
    second = run_backtest(definition(), bars, slippage_bps=5)
    assert first.decisions == second.decisions and first.decisions
    payload = {
        "strategy_id": "s",
        "start": bars["AAA"].index[0].isoformat(),
        "end": bars["AAA"].index[-1].isoformat(),
        "initial_cash": 100_000,
        "slippage_bps": 5,
        "commission": 0,
        "benchmark": "AAA",
    }
    artifact, _ = pack_experiment(definition().model_dump(mode="json"), payload, bars, {})
    assert replay_experiment(artifact).decisions == first.decisions


def test_paper_comparison_locates_the_first_diverging_step() -> None:
    decisions = [
        {
            "symbol": "AAA",
            "signal_time": "2026-02-04T05:00:00+00:00",
            "action": "buy",
            "status": "filled",
            "approved_qty": 99,
            "approved_notional": 10_000,
            "fill_price": 101.0,
            "qty": 99,
            "fees": 0,
        },
        {
            "symbol": "AAA",
            "signal_time": "2026-02-06T05:00:00+00:00",
            "action": "sell",
            "status": "filled",
            "fill_price": 99.0,
        },
        {
            "symbol": "BBB",
            "signal_time": "2026-02-05T05:00:00+00:00",
            "action": "buy",
            "status": "filled",
            "approved_qty": 99,
            "approved_notional": 10_000,
            "fill_price": 101.0,
        },
        {
            "symbol": "BBB",
            "signal_time": "2026-02-09T05:00:00+00:00",
            "action": "buy",
            "status": "rejected",
            "reason": "可用购买力不足",
        },
        {
            "symbol": "CCC",
            "signal_time": "2026-02-10T05:00:00+00:00",
            "action": "buy",
            "status": "filled",
            "approved_qty": 50,
            "approved_notional": 10_000,
            "fill_price": 200.0,
        },
    ]
    paper = [
        # Same signal and size share, fill 5 bps away: match.
        {
            "symbol": "AAA",
            "bar_timestamp": "2026-02-04T05:00:00Z",
            "action": "buy",
            "status": "filled",
            "payload": {
                "strategy_version": 3,
                "decision": {"approved_notional": 20_100, "equity": 200_000},
            },
            "filled_qty": 199,
            "approved_qty": 199,
            "fees": 0,
            "fill_price": 101.05,
        },
        # Exit filled 80 bps worse: fill.
        {
            "symbol": "AAA",
            "bar_timestamp": "2026-02-06T05:00:00Z",
            "action": "sell",
            "status": "filled",
            "payload": {},
            "filled_qty": 199,
            "fill_price": 98.2,
        },
        # Paper sized 20% of equity, backtest 10%: quantity.
        {
            "symbol": "BBB",
            "bar_timestamp": "2026-02-05T05:00:00Z",
            "action": "buy",
            "status": "filled",
            "payload": {"decision": {"approved_notional": 40_000, "equity": 200_000}},
            "filled_qty": 396,
            "fill_price": 101.0,
        },
        # Paper approved what the backtest rejected: risk.
        {
            "symbol": "BBB",
            "bar_timestamp": "2026-02-09T05:00:00Z",
            "action": "buy",
            "status": "submitted",
            "payload": {"decision": {"approved_notional": 20_000, "equity": 200_000}},
            "filled_qty": 0,
        },
        # Paper-only signal.
        {
            "symbol": "AAA",
            "bar_timestamp": "2026-02-11T05:00:00Z",
            "action": "buy",
            "status": "filled",
            "payload": {},
            "filled_qty": 10,
            "fill_price": 100.0,
        },
    ]
    report = compare_with_paper(
        decisions=decisions,
        initial_cash=100_000,
        paper_signals=paper,
        paper_rejections=[],
        strategy_version=3,
    )
    stages = {
        (row["symbol"], row["signal_time"][:10], row["action"]): row["stage"]
        for row in report["rows"]
    }
    assert stages == {
        ("AAA", "2026-02-04", "buy"): "match",
        ("AAA", "2026-02-06", "sell"): "fill",
        ("BBB", "2026-02-05", "buy"): "quantity",
        ("BBB", "2026-02-09", "buy"): "risk",
        ("CCC", "2026-02-10", "buy"): "signal",
        ("AAA", "2026-02-11", "buy"): "signal",
    }
    assert report["summary"]["backtest_only"] == 1 and report["summary"]["paper_only"] == 1
    assert report["first_divergence"] == {
        "signal_time": "2026-02-05T05:00:00+00:00",
        "symbol": "BBB",
        "stage": "quantity",
        "stage_label": "数量",
    }


def test_engine_rejections_before_a_signal_count_as_paper_side_rejections() -> None:
    decisions = [
        {
            "symbol": "AAA",
            "signal_time": "2026-02-04T05:00:00+00:00",
            "action": "buy",
            "status": "rejected",
            "reason": "单只股票仓位将超过 20.0%",
        }
    ]
    rejections = [
        {
            "symbol": "AAA",
            "bar_timestamp": "2026-02-04T05:00:00+00:00",
            "action": "buy",
            "decision": {"reason": "单只股票仓位将超过 20.0%"},
        }
    ]
    report = compare_with_paper(
        decisions=decisions,
        initial_cash=100_000,
        paper_signals=[],
        paper_rejections=rejections,
        strategy_version=None,
    )
    assert report["rows"][0]["stage"] == "match"
    assert report["rows"][0]["paper"]["source"] == "risk_log"


def test_partial_fills_costs_and_unconfirmed_orders_do_not_match_full_execution():
    stamp = "2026-12-04T14:32:00Z"
    base = {"symbol": "AAA", "action": "buy", "approved_qty": 20, "fill_price": 100}
    backtest = {**base, "signal_time": stamp, "qty": 20, "status": "filled", "fees": 0}
    for status, filled, fees, expected in [
        ("partially_filled_canceled", 1, 0, "fill"),
        ("filled", 1, 0, "fill"),
        ("filled", 20, 2, "fees"),
        ("pending_reconciliation", 0, 0, "pending"),
        ("filled", 20, 0, "match"),
        ("filled", None, 0, "pending"),
        ("filled", 20, None, "pending"),
        ("partially_filled", 10, 0, "pending"),
    ]:
        paper = {
            **base,
            "bar_timestamp": stamp,
            "status": status,
            "filled_qty": filled,
            "fees": fees,
            "payload": {"strategy_version": 1, "decision": {"approved_qty": 20}},
        }
        report = compare_with_paper(
            decisions=[backtest],
            initial_cash=100000,
            paper_signals=[paper],
            paper_rejections=[],
            strategy_version=1,
        )
        assert report["rows"][0]["stage"] == expected
        assert report["summary"]["matched"] == int(expected == "match")


def test_feed_comparison_flags_fallback_as_invalid() -> None:
    sip = frame([100] * 30 + [101, 102, 99, 101])
    iex = frame([100] * 30 + [101, 99.5, 99, 101])
    one = run_backtest(definition(symbols=["AAA"]), {"AAA": sip}, slippage_bps=0)
    two = run_backtest(definition(symbols=["AAA"]), {"AAA": iex}, slippage_bps=0)
    report = compare_feeds("sip", {"AAA": "sip"}, one, "iex", {"AAA": "iex"}, two)
    assert report["valid"] and report["common_signals"] >= 1
    assert report["primary_only"] + report["other_only"] >= 1
    fallback = compare_feeds("sip", {"AAA": "iex"}, one, "iex", {"AAA": "iex"}, two)
    assert not fallback["valid"] and "不是有效的 SIP/IEX 对照" in fallback["note"]


def test_dual_feed_artifact_replays_both_series_and_rejects_modified_dataset():
    import gzip
    import json

    import pytest

    sip = frame([100] * 30 + [101, 102, 99, 101])
    iex = frame([100] * 30 + [101, 99.5, 99, 101])
    sip.attrs["data_feed"] = "sip"
    iex.attrs["data_feed"] = "iex"
    rule = definition(symbols=["AAA"]).model_dump(mode="json")
    payload = {
        "strategy_id": "demo",
        "start": sip.index[0].isoformat(),
        "end": sip.index[-1].isoformat(),
        "benchmark": "AAA",
        "slippage_bps": 0,
        "data_feed": "iex",
    }
    other, _ = pack_experiment(rule, payload, {"AAA": iex}, {}, feed_by_symbol={"AAA": "iex"})
    main, meta = pack_experiment(
        rule,
        {**payload, "data_feed": "sip", "compare_feed": True},
        {"AAA": sip},
        {},
        data_feed="sip",
        feed_by_symbol={"AAA": "sip"},
        comparison=other,
    )
    assert meta["comparison_sha256"]
    report = replay_experiment(main).metrics["feed_comparison"]
    assert report["valid"] and report["common_signals"] >= 1
    assert report["primary_only"] + report["other_only"] >= 1
    modified = json.loads(gzip.decompress(main))
    modified.pop("comparison")
    with pytest.raises(ValueError, match="对照快照"):
        replay_experiment(gzip.compress(json.dumps(modified).encode()))


def test_backtest_paper_comparison_handles_empty_orders_and_distinct_signal_attribution(
    tmp_path,
) -> None:
    from datetime import UTC, datetime

    from app.api import backtest_paper_comparison
    from app.database import Base
    from app.models import BacktestRun, OrderRecord, Signal
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    engine = create_engine(f"sqlite:///{tmp_path / 'compare.db'}")
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    try:
        t1 = datetime(2026, 2, 4, 14, 30, tzinfo=UTC)
        t2 = datetime(2026, 2, 5, 14, 30, tzinfo=UTC)
        t3 = datetime(2026, 2, 6, 14, 30, tzinfo=UTC)
        with session_factory() as db:
            run_empty = BacktestRun(
                id="run-empty-orders",
                user_id=1,
                strategy_id="strat-1",
                status="completed",
                parameters={
                    "start": "2026-02-01T00:00:00+00:00",
                    "end": "2026-02-10T00:00:00+00:00",
                    "symbols": ["AAA", "BBB"],
                    "initial_cash": 100_000,
                    "strategy_version": 1,
                    "fill_model": "bar-fill-v4",
                },
                decisions=[],
            )
            sig_no_order = Signal(
                id="sig-no-order",
                user_id=1,
                strategy_id="strat-1",
                symbol="AAA",
                action="buy",
                bar_timestamp=t1,
                unique_key="k-no-order",
                price=100.0,
                status="rejected",
                payload={"error": "风险限制", "qty": 5, "strategy_version": 1},
            )
            db.add_all([run_empty, sig_no_order])
            db.commit()

            # Case 1: orders is empty — must not raise UnboundLocalError
            report_empty = backtest_paper_comparison("run-empty-orders", db=db, user_id=1)
            assert len(report_empty["rows"]) == 1
            paper_empty = report_empty["rows"][0]["paper"]
            assert paper_empty["filled_qty"] == 0
            assert paper_empty["order_id"] is None
            assert paper_empty["fill_price"] is None
            assert paper_empty["fill_time"] is None
            assert paper_empty["fees"] is None
            assert paper_empty["approved_qty"] == 5

            # Case 2: multiple signals with distinct orders + one unmatched signal
            sig_a = Signal(
                id="sig-a",
                user_id=1,
                strategy_id="strat-2",
                symbol="AAA",
                action="buy",
                bar_timestamp=t1,
                unique_key="k-a",
                price=100.0,
                status="submitted",
                payload={"qty": 10, "strategy_version": 1},
            )
            sig_b = Signal(
                id="sig-b",
                user_id=1,
                strategy_id="strat-2",
                symbol="BBB",
                action="buy",
                bar_timestamp=t2,
                unique_key="k-b",
                price=200.0,
                status="submitted",
                payload={"qty": 20, "strategy_version": 1},
            )
            sig_unmatched = Signal(
                id="sig-unmatched",
                user_id=1,
                strategy_id="strat-2",
                symbol="AAA",
                action="sell",
                bar_timestamp=t3,
                unique_key="k-unmatched",
                price=110.0,
                status="rejected",
                payload={"qty": 10, "error": "拒绝", "strategy_version": 1},
            )
            ord_a = OrderRecord(
                id="ord-a",
                client_order_id="coid-a",
                user_id=1,
                strategy_id="strat-2",
                signal_id="sig-a",
                symbol="AAA",
                side="buy",
                order_type="market",
                status="filled",
                qty=10.0,
                filled_qty=10.0,
                filled_avg_price=101.25,
                execution_at=t1,
                raw={"commission": 1.25},
            )
            ord_b = OrderRecord(
                id="ord-b",
                client_order_id="coid-b",
                user_id=1,
                strategy_id="strat-2",
                signal_id="sig-b",
                symbol="BBB",
                side="buy",
                order_type="market",
                status="filled",
                qty=20.0,
                filled_qty=18.0,
                filled_avg_price=202.50,
                execution_at=t2,
                raw={"commission": 2.5},
            )
            run_multi = BacktestRun(
                id="run-multi",
                user_id=1,
                strategy_id="strat-2",
                status="completed",
                parameters={
                    "start": "2026-02-01T00:00:00+00:00",
                    "end": "2026-02-10T00:00:00+00:00",
                    "symbols": ["AAA", "BBB"],
                    "initial_cash": 100_000,
                    "strategy_version": 1,
                    "fill_model": "bar-fill-v4",
                },
                decisions=[],
            )
            db.add_all([run_multi, sig_a, sig_b, sig_unmatched, ord_a, ord_b])
            db.commit()

            report_multi = backtest_paper_comparison("run-multi", db=db, user_id=1)
            by_sig = {
                (row["symbol"], row["action"]): row["paper"] for row in report_multi["rows"]
            }
            assert by_sig[("AAA", "buy")]["order_id"] == "ord-a"
            assert by_sig[("AAA", "buy")]["filled_qty"] == 10.0
            assert by_sig[("AAA", "buy")]["fill_price"] == 101.25
            assert by_sig[("AAA", "buy")]["fees"] == 1.25

            assert by_sig[("BBB", "buy")]["order_id"] == "ord-b"
            assert by_sig[("BBB", "buy")]["filled_qty"] == 18.0
            assert by_sig[("BBB", "buy")]["fill_price"] == 202.50
            assert by_sig[("BBB", "buy")]["fees"] == 2.5

            assert by_sig[("AAA", "sell")]["order_id"] is None
            assert by_sig[("AAA", "sell")]["filled_qty"] == 0
            assert by_sig[("AAA", "sell")]["fill_price"] is None
            assert by_sig[("AAA", "sell")]["fill_time"] is None
            assert by_sig[("AAA", "sell")]["fees"] is None
    finally:
        engine.dispose()

