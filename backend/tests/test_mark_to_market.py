"""Checklist 05: realized-P&L drawdown and mark-to-market drawdown are separate."""

import math
import random
import time
from datetime import UTC, date, datetime, timedelta

import pandas as pd
import pytest
from app.database import Base
from app.models import OrderRecord, Signal, Strategy
from app.services.instruments import multiplier
from app.services.performance import ET, _et_date, mark_to_market, strategy_performance
from app.services.sessions import trading_dates
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


def setup(tmp_path, *, commission: float = 0.0):
    engine = create_engine(f"sqlite:///{tmp_path / 'mtm.db'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    with sessions() as db:
        db.add(
            Strategy(
                id="s", owner_user_id=1, name="全仓", definition={"symbols": ["AAA"]}, enabled=True
            )
        )
        for sid, action, bar in (
            ("in", "buy", "2026-03-02T14:30Z"),
            ("out", "sell", "2026-03-06T14:30Z"),
        ):
            db.add(
                Signal(
                    id=sid,
                    user_id=1,
                    unique_key=sid,
                    strategy_id="s",
                    symbol="AAA",
                    bar_timestamp=pd.Timestamp(bar).to_pydatetime(),
                    action=action,
                    price=100,
                    status="filled",
                    reason=action,
                )
            )
        db.add(
            OrderRecord(
                id="b",
                user_id=1,
                client_order_id="qp-b-x",
                strategy_id="s",
                signal_id="in",
                symbol="AAA",
                side="buy",
                order_type="market",
                qty=1000,
                status="filled",
                filled_qty=1000,
                filled_avg_price=100,
                raw={"filled_at": "2026-03-02T15:00:00Z", "commission": commission},
                submitted_at=datetime(2026, 3, 2, 15, tzinfo=UTC),
            )
        )
        db.add(
            OrderRecord(
                id="s1",
                user_id=1,
                client_order_id="qp-s-x",
                strategy_id="s",
                signal_id="out",
                symbol="AAA",
                side="sell",
                order_type="market",
                qty=1000,
                status="filled",
                filled_qty=1000,
                filled_avg_price=105,
                raw={"filled_at": "2026-03-06T15:00:00Z", "commission": commission},
                submitted_at=datetime(2026, 3, 6, 15, tzinfo=UTC),
            )
        )
        db.commit()
    return sessions


CLOSES = {
    "AAA": pd.Series(
        [100.0, 90.0, 70.0, 85.0, 105.0], index=[date(2026, 3, day) for day in (2, 3, 4, 5, 6)]
    )
}


def test_full_position_round_trip_shows_both_drawdowns(tmp_path) -> None:
    sessions = setup(tmp_path)
    with sessions() as db:
        row = strategy_performance(db, 1, {}, CLOSES)[0]
    assert row["realized_max_drawdown"] == 0
    assert row["capital_base"] == 100_000
    assert row["mtm_max_drawdown_pct"] == -30.0
    assert [point["equity"] for point in row["mtm_curve"]] == [
        100_000,
        90_000,
        70_000,
        85_000,
        105_000,
    ]
    assert row["valuation_complete"]


def test_commission_reconciles_final_equity_with_the_cash_account(tmp_path) -> None:
    sessions = setup(tmp_path, commission=1.0)
    with sessions() as db:
        row = strategy_performance(db, 1, {}, CLOSES)[0]
    # Cash: -100,000 - 1 (buy) + 105,000 - 1 (sell) = +4,998 on a 100,000 base.
    assert row["fees"] == 2.0
    assert row["realized_pnl"] == 4_998.0
    assert row["mtm_curve"][-1]["equity"] == 104_998.0


def test_missing_closes_are_flagged_incomplete(tmp_path) -> None:
    sessions = setup(tmp_path)
    gaps = {"AAA": CLOSES["AAA"].drop(date(2026, 3, 4))}
    other = {"BBB": pd.Series([1.0] * 5, index=CLOSES["AAA"].index)}
    with sessions() as db:
        row = strategy_performance(db, 1, {}, {**gaps, **other})[0]
    day4 = next(point for point in row["mtm_curve"] if point["date"] == "2026-03-04")
    assert not day4["complete"] and not row["valuation_complete"]


def test_missing_session_with_no_alternate_feed_and_first_day_drawdown(tmp_path):
    sessions = setup(tmp_path, commission=1)
    closes = {
        "AAA": pd.Series(
            [70.0, 85.0, 90.0, 105.0], index=[date(2026, 3, day) for day in (2, 4, 5, 6)]
        )
    }
    with sessions() as db:
        row = strategy_performance(db, 1, {}, closes)[0]
    assert row["mtm_curve"][0]["equity"] == 69999
    assert row["mtm_max_drawdown_pct"] == -30.001
    assert not row["valuation_complete"] and "AAA" in row["valuation_missing"]
    assert row["mtm_curve"][1]["date"] == "2026-03-03" and not row["mtm_curve"][1]["complete"]
    assert row["mtm_curve"][-1]["equity"] == 104998


def _reference_mark_to_market(trades, open_lots, closes, prices, today=None):
    """Baseline brute-force mark_to_market used to verify exact equivalence."""
    closes = closes or {}
    prices = prices or {}
    today = today or datetime.now(ET).date()
    segments = []
    for trade in trades:
        segments.append(
            {
                "symbol": trade["symbol"],
                "qty": trade["qty"],
                "entry_price": trade["entry_price"],
                "sign": -1 if trade["side"] == "short" else 1,
                "mult": multiplier(trade["symbol"]),
                "entry_time": trade["entry_time"],
                "exit_time": trade["exit_time"],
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
    start = min(_et_date(seg["entry_time"]) for seg in segments)
    event_days = {_et_date(seg["entry_time"]) for seg in segments} | {
        _et_date(seg["exit_time"]) for seg in segments if seg["exit_time"] is not None
    }
    end = today if open_lots else max(event_days)
    dates = sorted(set(trading_dates(start, end)) | event_days)
    if open_lots and today not in dates and prices:
        dates.append(today)
    curve, missing = [], set()
    for day in dates:
        realized = sum(
            seg["pnl"]
            for seg in segments
            if seg["exit_time"] is not None and _et_date(seg["exit_time"]) <= day
        )
        unrealized, complete = 0.0, True
        for seg in segments:
            if _et_date(seg["entry_time"]) > day:
                continue
            if seg["exit_time"] is not None and _et_date(seg["exit_time"]) <= day:
                continue
            series = closes.get(seg["symbol"])
            mark, exact = None, False
            if day == today and prices.get(seg["symbol"]):
                mark, exact = float(prices[seg["symbol"]]), True
            elif series is not None and not series.empty:
                known = series.loc[series.index <= day]
                if not known.empty:
                    mark, exact = float(known.iloc[-1]), known.index[-1] == day
            if not exact:
                missing.add(seg["symbol"])
            if mark is None:
                mark = seg["entry_price"]
            complete = complete and exact
            unrealized += (mark - seg["entry_price"]) * seg["qty"] * seg["sign"] * seg[
                "mult"
            ] - seg["entry_fee"]
        curve.append(
            {
                "date": day.isoformat(),
                "equity": base + realized + unrealized,
                "realized": realized,
                "unrealized": unrealized,
                "complete": complete,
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


def _assert_mtm_equivalent(actual: dict, expected: dict, tol: float = 1e-9) -> None:
    assert actual["complete"] == expected["complete"]
    assert actual["missing"] == expected["missing"]
    if expected["capital_base"] is None:
        assert actual["capital_base"] is None
    else:
        assert math.isclose(
            actual["capital_base"], expected["capital_base"], rel_tol=0.0, abs_tol=tol
        )
    if expected["max_drawdown_pct"] is None:
        assert actual["max_drawdown_pct"] is None
    else:
        assert math.isclose(
            actual["max_drawdown_pct"], expected["max_drawdown_pct"], rel_tol=0.0, abs_tol=tol
        )
    assert len(actual["curve"]) == len(expected["curve"])
    for act_pt, exp_pt in zip(actual["curve"], expected["curve"], strict=True):
        assert act_pt["date"] == exp_pt["date"]
        assert act_pt["complete"] == exp_pt["complete"]
        for field in ("equity", "realized", "unrealized"):
            assert math.isclose(act_pt[field], exp_pt[field], rel_tol=0.0, abs_tol=tol), (
                f"Mismatch on {act_pt['date']} {field}: {act_pt[field]} vs {exp_pt[field]}"
            )


def test_mark_to_market_edge_cases_match_reference() -> None:
    opt_sym = "AAPL260619C00200000"
    trades = [
        # Same-day round trip: should never contribute to unrealized P&L.
        {
            "symbol": "AAA",
            "qty": 10,
            "side": "long",
            "entry_price": 100.0,
            "entry_time": datetime(2026, 3, 2, 14, 30, tzinfo=UTC),
            "exit_time": datetime(2026, 3, 2, 19, 0, tzinfo=UTC),
            "pnl": 48.0,
            "entry_fee": 1.0,
        },
        # Multi-day short stock with commission.
        {
            "symbol": "BBB",
            "qty": 20,
            "side": "short",
            "entry_price": 50.0,
            "entry_time": datetime(2026, 3, 2, 15, 0, tzinfo=UTC),
            "exit_time": datetime(2026, 3, 5, 16, 0, tzinfo=UTC),
            "pnl": 196.0,
            "entry_fee": 2.0,
        },
        # Option trade (100x multiplier) with missing intermediate close.
        {
            "symbol": opt_sym,
            "qty": 2,
            "side": "long",
            "entry_price": 3.5,
            "entry_time": datetime(2026, 3, 3, 15, 0, tzinfo=UTC),
            "exit_time": datetime(2026, 3, 6, 15, 0, tzinfo=UTC),
            "pnl": 295.0,
            "entry_fee": 2.5,
        },
    ]
    open_lots = [
        # Open lot with live price override on today.
        {
            "symbol": "AAA",
            "qty": 15,
            "side": "long",
            "entry_price": 102.0,
            "entry_time": datetime(2026, 3, 4, 15, 0, tzinfo=UTC),
            "entry_fee": 1.5,
        },
        # Open lot with NO prior closes at all -> falls back to entry_price.
        {
            "symbol": "NOPRICE",
            "qty": 5,
            "side": "short",
            "entry_price": 80.0,
            "entry_time": datetime(2026, 3, 5, 15, 0, tzinfo=UTC),
            "entry_fee": 0.75,
        },
    ]
    closes = {
        "AAA": pd.Series(
            [100.0, 101.0, 104.0, 103.0],
            index=[date(2026, 3, 2), date(2026, 3, 3), date(2026, 3, 4), date(2026, 3, 5)],
        ),
        "BBB": pd.Series(
            [49.0, 48.0, 42.0, 40.0],
            index=[date(2026, 3, 2), date(2026, 3, 3), date(2026, 3, 4), date(2026, 3, 5)],
        ),
        # Gap on 2026-03-04 for option symbol.
        opt_sym: pd.Series([4.0, 5.0], index=[date(2026, 3, 3), date(2026, 3, 5)]),
    }
    prices = {"AAA": 107.5}
    today = date(2026, 3, 6)

    actual = mark_to_market(trades, open_lots, closes, prices, today=today)
    expected = _reference_mark_to_market(trades, open_lots, closes, prices, today=today)
    _assert_mtm_equivalent(actual, expected)
    # Verify same-day round trip on AAA had no unrealized contribution on 2026-03-02.
    assert actual["curve"][0]["realized"] == 48.0
    assert "NOPRICE" in actual["missing"]
    assert opt_sym in actual["missing"]
    assert not actual["complete"]


def test_mark_to_market_unsorted_closes_matches_sorted_reference() -> None:
    trades = [
        {
            "symbol": "AAA",
            "qty": 10,
            "side": "long",
            "entry_price": 100.0,
            "entry_time": datetime(2026, 3, 2, 15, 0, tzinfo=UTC),
            "exit_time": datetime(2026, 3, 6, 15, 0, tzinfo=UTC),
            "pnl": 50.0,
            "entry_fee": 0.5,
        },
    ]
    sorted_closes = {
        "AAA": pd.Series(
            [100.0, 95.0, 102.0, 105.0],
            index=[date(2026, 3, 2), date(2026, 3, 3), date(2026, 3, 5), date(2026, 3, 6)],
        ),
    }
    unsorted_closes = {
        "AAA": pd.Series(
            [105.0, 95.0, 102.0, 100.0],
            index=[date(2026, 3, 6), date(2026, 3, 3), date(2026, 3, 5), date(2026, 3, 2)],
        ),
    }
    actual = mark_to_market(trades, [], unsorted_closes, {}, today=date(2026, 3, 6))
    expected = _reference_mark_to_market(trades, [], sorted_closes, {}, today=date(2026, 3, 6))
    _assert_mtm_equivalent(actual, expected)


def test_mark_to_market_out_of_order_today_append_matches_reference() -> None:
    # Weekend today earlier than a future-dated event day causes dates.append(today) out of order.
    trades = [
        {
            "symbol": "AAA",
            "qty": 10,
            "side": "long",
            "entry_price": 100.0,
            "entry_time": datetime(2026, 3, 2, 15, 0, tzinfo=UTC),
            "exit_time": datetime(2026, 3, 10, 15, 0, tzinfo=UTC),
            "pnl": 100.0,
            "entry_fee": 1.0,
        },
    ]
    open_lots = [
        {
            "symbol": "AAA",
            "qty": 5,
            "side": "long",
            "entry_price": 101.0,
            "entry_time": datetime(2026, 3, 3, 15, 0, tzinfo=UTC),
            "entry_fee": 0.5,
        },
    ]
    closes = {
        "AAA": pd.Series(
            [100.0, 101.0, 103.0, 104.0, 106.0, 110.0],
            index=[
                date(2026, 3, 2),
                date(2026, 3, 3),
                date(2026, 3, 4),
                date(2026, 3, 5),
                date(2026, 3, 6),
                date(2026, 3, 10),
            ],
        ),
    }
    # 2026-03-07 is Saturday (not in trading_dates and not in event_days) and < 2026-03-10.
    today = date(2026, 3, 7)
    prices = {"AAA": 108.0}

    actual = mark_to_market(trades, open_lots, closes, prices, today=today)
    expected = _reference_mark_to_market(trades, open_lots, closes, prices, today=today)
    _assert_mtm_equivalent(actual, expected)
    assert actual["curve"][-1]["date"] == "2026-03-07"


@pytest.mark.parametrize("seed", [1, 7, 42, 99, 1234])
def test_mark_to_market_randomized_equivalence(seed: int) -> None:
    rng = random.Random(seed)
    symbols = ["AAA", "BBB", "CCC", "DDD", "AAPL260619C00200000"]
    start_date = date(2025, 1, 2)
    sessions = list(trading_dates(start_date, date(2025, 6, 30)))
    today = sessions[-1]

    closes = {}
    for sym in symbols:
        price = rng.uniform(5.0, 20.0) if len(sym) > 5 else rng.uniform(40.0, 300.0)
        idx, vals = [], []
        for day in sessions:
            price = max(1.0, price * (1.0 + rng.uniform(-0.04, 0.04)))
            # Randomly drop ~12% of closes to exercise gap handling.
            if rng.random() > 0.12:
                idx.append(day)
                vals.append(round(price, 2))
        closes[sym] = pd.Series(vals, index=idx)

    trades = []
    for _ in range(40):
        sym = rng.choice(symbols)
        i = rng.randrange(0, len(sessions) - 1)
        # Mix same-day round trips and multi-day holds.
        j = i if rng.random() < 0.2 else rng.randrange(i + 1, len(sessions))
        entry_day, exit_day = sessions[i], sessions[j]
        side = rng.choice(["long", "short"])
        qty = rng.randint(1, 25)
        entry_price = round(rng.uniform(20.0, 200.0), 2)
        exit_price = round(entry_price * (1.0 + rng.uniform(-0.15, 0.15)), 2)
        entry_fee = round(rng.uniform(0.0, 3.0), 2)
        exit_fee = round(rng.uniform(0.0, 3.0), 2)
        sign = -1 if side == "short" else 1
        pnl = (exit_price - entry_price) * qty * sign * multiplier(sym) - (entry_fee + exit_fee)
        trades.append(
            {
                "symbol": sym,
                "qty": qty,
                "side": side,
                "entry_price": entry_price,
                "entry_time": datetime(
                    entry_day.year, entry_day.month, entry_day.day, 14, 30, tzinfo=UTC
                ),
                "exit_time": datetime(
                    exit_day.year, exit_day.month, exit_day.day, 19, 45, tzinfo=UTC
                ),
                "pnl": pnl,
                "entry_fee": entry_fee,
            }
        )

    open_lots = []
    for _ in range(8):
        sym = rng.choice(symbols + ["NOHIST"])
        entry_day = rng.choice(sessions[:-1])
        open_lots.append(
            {
                "symbol": sym,
                "qty": rng.randint(1, 15),
                "side": rng.choice(["long", "short"]),
                "entry_price": round(rng.uniform(20.0, 200.0), 2),
                "entry_time": datetime(
                    entry_day.year, entry_day.month, entry_day.day, 15, 0, tzinfo=UTC
                ),
                "entry_fee": round(rng.uniform(0.0, 2.0), 2),
            }
        )

    prices = {sym: round(rng.uniform(20.0, 200.0), 2) for sym in symbols if rng.random() < 0.6}

    actual = mark_to_market(trades, open_lots, closes, prices, today=today)
    expected = _reference_mark_to_market(trades, open_lots, closes, prices, today=today)
    _assert_mtm_equivalent(actual, expected)


def test_mark_to_market_scaling_regression_1000_trades_500_days() -> None:
    rng = random.Random(2026)
    start_date = date(2024, 1, 2)
    end_date = start_date + timedelta(days=730)
    sessions = list(trading_dates(start_date, end_date))[:500]
    today = sessions[-1]
    symbols = [f"SYM{i}" for i in range(10)]

    closes = {}
    for sym in symbols:
        price = 100.0
        vals = []
        for _ in sessions:
            price = max(5.0, price * (1.0 + rng.uniform(-0.02, 0.02)))
            vals.append(round(price, 2))
        closes[sym] = pd.Series(vals, index=sessions)

    trades = []
    for _ in range(1000):
        sym = rng.choice(symbols)
        i = rng.randrange(0, len(sessions) - 10)
        j = min(len(sessions) - 1, i + rng.randint(1, 20))
        entry_day, exit_day = sessions[i], sessions[j]
        entry_price = 100.0
        exit_price = 102.0
        trades.append(
            {
                "symbol": sym,
                "qty": 10,
                "side": "long",
                "entry_price": entry_price,
                "entry_time": datetime(
                    entry_day.year, entry_day.month, entry_day.day, 15, 0, tzinfo=UTC
                ),
                "exit_time": datetime(
                    exit_day.year, exit_day.month, exit_day.day, 19, 0, tzinfo=UTC
                ),
                "pnl": (exit_price - entry_price) * 10,
                "entry_fee": 0.5,
            }
        )

    # Warmup (populates trading_dates cache and JIT/imports).
    mark_to_market(trades, [], closes, {}, today=today)

    t0 = time.perf_counter()
    result = mark_to_market(trades, [], closes, {}, today=today)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert len(result["curve"]) == len(sessions)
    assert result["complete"]
    assert elapsed_ms < 100.0, f"mark_to_market took {elapsed_ms:.2f} ms (expected < 100 ms)"
