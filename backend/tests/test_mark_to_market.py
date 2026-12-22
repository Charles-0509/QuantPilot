"""Checklist 05: realized-P&L drawdown and mark-to-market drawdown are separate."""

from datetime import UTC, date, datetime

import pandas as pd
from app.database import Base
from app.models import OrderRecord, Signal, Strategy
from app.services.performance import strategy_performance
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
