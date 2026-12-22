"""Checklist 02: backtest and trading engine make the same entry decisions."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pandas as pd
from app.config import Settings
from app.database import Base
from app.models import EngineState, OrderRecord, Signal, Strategy, StrategyPosition
from app.schemas import RuleDefinition
from app.services import engine as engine_module
from app.services.backtest import run_backtest
from app.services.engine import TradingEngine
from app.services.entry_decision import (
    EntryBook,
    EntryLimits,
    bars_since_entry,
    decide_entry,
    entry_eligibility,
)
from app.services.risk import RiskManager
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ALWAYS = {
    "children": [
        {
            "type": "condition",
            "left": {"kind": "price", "field": "close"},
            "operator": ">",
            "right": {"kind": "number", "value": 100.5},
        }
    ]
}
NEVER = {
    "children": [
        {
            "type": "condition",
            "left": {"kind": "price", "field": "close"},
            "operator": "<",
            "right": {"kind": "number", "value": 0},
        }
    ]
}


def rule(**overrides) -> RuleDefinition:
    data = {
        "name": "T",
        "symbols": ["AAA"],
        "timeframe": "1Day",
        "warmup_bars": 30,
        "entry": ALWAYS,
        "exit": NEVER,
    }
    data.update(overrides)
    return RuleDefinition.model_validate(data)


def test_over_limit_entry_is_rejected_whole_on_both_sides() -> None:
    definition = rule(
        position={"mode": "percent_equity", "value": 40}, risk={"max_symbol_pct": 100}
    )
    index = pd.date_range("2026-01-05 21:00", periods=33, freq="D", tz="UTC")
    frame = pd.DataFrame(
        {"open": 100.0, "high": 100.0, "low": 100.0, "close": 101.0, "volume": 1e6}, index=index
    )
    result = run_backtest(
        definition, {"AAA": frame}, slippage_bps=0, risk_settings={"max_symbol_pct": 20}
    )
    assert not result.trades  # the old backtest bought 200 shares here
    event = next(item for item in result.decisions if item["status"] == "rejected")
    assert event["requested_notional"] == 40_000 and event["limit_notional"] == 20_000

    settings = SimpleNamespace(
        max_symbol_pct=20,
        max_total_exposure_pct=100,
        max_positions=8,
        max_daily_loss_pct=3,
        max_intraday_drawdown_pct=5,
        cash_sweep_enabled=False,
    )
    state = SimpleNamespace(session_date=None, day_start_equity=None, daily_high_equity=None)
    decision = RiskManager().check_entry(
        symbol="AAA",
        desired_notional=40_000,
        account={"equity": 100_000, "buying_power": 200_000, "last_equity": 100_000},
        positions=[],
        asset={"tradable": True, "status": "active"},
        clock={"is_open": True},
        bar_timestamp=datetime.now(UTC),
        max_data_age_seconds=900,
        settings=settings,
        state=state,
        strategy_max_symbol_pct=100,
        strategy_max_positions=8,
        open_orders=[],
        reference_price=101,
    )
    assert not decision.allowed
    assert decision.reason == event["reason"].replace("$40,000.00", "$40,000.00")
    assert "本次 $40,000.00 > 上限 $20,000.00" in decision.reason


def five_minute_bars() -> pd.DataFrame:
    friday = pd.date_range(
        "2026-11-20 18:20", "2026-11-20 20:55", freq="5min", tz="UTC"
    )  # 13:20-15:55 ET
    monday = pd.date_range(
        "2026-11-23 14:30", "2026-11-23 15:30", freq="5min", tz="UTC"
    )  # 09:30-10:30 ET
    index = friday.append(monday)
    frame = pd.DataFrame(
        {"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "volume": 1e6}, index=index
    )
    frame.loc[pd.Timestamp("2026-11-20 20:50", tz="UTC"), "close"] = 101.0  # Friday 15:50 ET signal
    frame.loc[monday, "close"] = 101.0
    return frame


def test_cooldown_counts_bars_so_weekends_do_not_consume_it() -> None:
    frame = five_minute_bars()
    definition = rule(
        timeframe="5Min",
        position={"mode": "fixed_qty", "value": 1, "allow_pyramiding": True, "max_additions": 5},
        risk={"cooldown_bars": 3},
    )
    result = run_backtest(definition, {"AAA": frame}, slippage_bps=0)
    entries = [item["signal_time"] for item in result.decisions if item["action"] == "buy"]
    assert entries[0] == "2026-11-20T20:50:00+00:00"
    # Friday's last bar is the fill bar; Monday 09:30 and 09:35 are inside the cooldown.
    assert entries[1] == "2026-11-23T14:40:00+00:00"

    anchor = datetime(2026, 11, 20, 20, 50, tzinfo=UTC)
    for close_bar, expected in (("2026-11-23 14:35", "cooldown"), ("2026-11-23 14:40", "")):
        index = frame.index[frame.index <= pd.Timestamp(close_bar, tz="UTC")]
        assert (
            entry_eligibility(
                definition, has_position=True, entries=1, bars_since=bars_since_entry(index, anchor)
            )
            == expected
        )


def ledger_engine(tmp_path, monkeypatch):
    database_engine = create_engine(f"sqlite:///{tmp_path / 'ledger.db'}")
    Base.metadata.create_all(database_engine)
    sessions = sessionmaker(bind=database_engine, expire_on_commit=False)
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)
    with sessions() as db:
        db.add(EngineState(user_id=1, status="running", reason="t"))
        db.add(Strategy(id="s", owner_user_id=1, name="S", definition={}, enabled=True))
        db.commit()
    broker = SimpleNamespace(configured=False, stop_streams=lambda: None)

    def make():
        return TradingEngine(
            Settings(_env_file=None, investor_db_path=str(tmp_path / "x.db")), broker, user_id=1
        )

    return sessions, make


def test_late_limit_fill_anchors_cooldown_to_its_fill_bar_across_restart(tmp_path, monkeypatch):
    sessions, make = ledger_engine(tmp_path, monkeypatch)
    definition = rule(
        timeframe="5Min",
        position={"mode": "fixed_qty", "value": 1, "allow_pyramiding": True, "max_additions": 5},
        risk={"cooldown_bars": 3},
    )
    signal_at = datetime(2026, 11, 20, 20, 50, tzinfo=UTC)
    fill_at = datetime(2026, 11, 23, 14, 31, tzinfo=UTC)
    with sessions() as db:
        signal = Signal(
            id="late",
            user_id=1,
            unique_key="late",
            strategy_id="s",
            symbol="AAA",
            bar_timestamp=signal_at,
            action="buy",
            price=100,
            status="submitted",
        )
        record = OrderRecord(
            id="limit",
            user_id=1,
            strategy_id="s",
            signal_id="late",
            client_order_id="late",
            symbol="AAA",
            side="buy",
            order_type="limit",
            qty=2,
            filled_qty=0,
            status="filled",
        )
        db.add_all([record, signal])
        db.flush()
        make()._apply_fill_delta(
            db, record, {"filled_qty": 1, "_execution_timestamp": fill_at.isoformat()}
        )
        make()._apply_fill_delta(db, record, {"filled_qty": 2, "filled_at": "2026-11-23T14:39:00Z"})
        db.commit()
    bars = five_minute_bars()
    assert (
        make()._entry_block("s", "AAA", definition, bars.loc[:"2026-11-23 14:40"], True)
        == "cooldown"
    )
    assert make()._entry_block("s", "AAA", definition, bars.loc[:"2026-11-23 14:45"], True) == ""


def fill(
    engine,
    sessions,
    order_id: str,
    signal_id: str,
    filled: float,
    *,
    side="buy",
    bar="2026-11-23T14:30Z",
) -> None:
    with sessions() as db:
        if db.get(Signal, signal_id) is None:
            db.add(
                Signal(
                    id=signal_id,
                    user_id=1,
                    unique_key=signal_id,
                    strategy_id="s",
                    symbol="AAA",
                    bar_timestamp=pd.Timestamp(bar).to_pydatetime(),
                    action="buy" if side == "buy" else "sell",
                    price=100,
                    status="submitted",
                )
            )
        record = db.get(OrderRecord, order_id)
        if record is None:
            record = OrderRecord(
                id=order_id,
                user_id=1,
                client_order_id=f"qp-b-{order_id}",
                strategy_id="s",
                signal_id=signal_id,
                symbol="AAA",
                side=side,
                order_type="market",
                qty=10,
                status="new",
                filled_qty=0,
            )
            db.add(record)
            db.flush()
        engine._apply_fill_delta(db, record, {"filled_qty": filled})
        db.commit()


def test_partial_fills_restart_and_duplicates_count_each_entry_once(tmp_path, monkeypatch) -> None:
    sessions, make = ledger_engine(tmp_path, monkeypatch)
    engine = make()
    definition = rule(
        position={"mode": "fixed_qty", "value": 10, "allow_pyramiding": True, "max_additions": 3},
        risk={"cooldown_bars": 0},
    )
    fill(engine, sessions, "o1", "g1", 4)  # partial fill
    fill(engine, sessions, "o1", "g1", 10)  # rest of the same order
    fill(engine, sessions, "o1", "g1", 10)  # duplicate report
    fill(engine, sessions, "o2", "g2", 10, bar="2026-11-23T14:45Z")
    restarted = make()  # process restart: state comes from the ledger
    entries, anchor = restarted._entry_state("s", "AAA", definition)
    assert entries == 2 and anchor == datetime(2026, 11, 23, 14, 45, tzinfo=UTC)
    index = pd.date_range("2026-11-23 14:30", periods=10, freq="5min", tz="UTC")
    frame = pd.DataFrame({"close": 1.0}, index=index)
    assert restarted._entry_block("s", "AAA", definition, frame, True) == ""
    fill(restarted, sessions, "o3", "g3", 10, bar="2026-11-23T14:50Z")
    assert restarted._entry_block("s", "AAA", definition, frame, True) == "max_additions_reached"
    fill(restarted, sessions, "x1", "gx", 30, side="sell")
    with sessions() as db:
        position = db.query(StrategyPosition).one()
    assert position.qty == 0 and position.entry_count == 0

    # The backtest accepts the same number of entries for the same rule.
    bars = pd.DataFrame(
        {"open": 100.0, "high": 100.0, "low": 100.0, "close": 101.0, "volume": 1e6},
        index=pd.date_range("2026-01-05 21:00", periods=40, freq="D", tz="UTC"),
    )
    result = run_backtest(
        definition, {"AAA": bars}, slippage_bps=0, risk_settings={"max_symbol_pct": 100}
    )
    filled = [
        item for item in result.decisions if item["status"] == "filled" and item["action"] == "buy"
    ]
    assert len(filled) == 3


def test_fractional_capability_decides_half_share_budgets_identically() -> None:
    definition = rule(
        position={"mode": "fixed_notional", "value": 50}, order={"time_in_force": "day"}
    )
    book = EntryBook(equity=100_000, buying_power=100_000)
    limits = EntryLimits(100, 100, 100, 8)
    allowed = decide_entry(
        definition, symbol="AAA", price=100, stop=None, book=book, limits=limits, fractionable=True
    )
    blocked = decide_entry(
        definition, symbol="AAA", price=100, stop=None, book=book, limits=limits, fractionable=False
    )
    assert allowed.approved_qty == 0.5
    assert not blocked.allowed and "整股" in blocked.reason

    bars = pd.DataFrame(
        {"open": 100.0, "high": 100.0, "low": 100.0, "close": 101.0, "volume": 1e6},
        index=pd.date_range("2026-01-05 21:00", periods=33, freq="D", tz="UTC"),
    )
    with_fraction = run_backtest(definition, {"AAA": bars}, slippage_bps=0, fractionable=True)
    whole_only = run_backtest(definition, {"AAA": bars}, slippage_bps=0, fractionable=False)
    assert with_fraction.trades and with_fraction.trades[0]["qty"] == 0.5
    assert not whole_only.trades
    assert (
        "整股"
        in next(item for item in whole_only.decisions if item["status"] == "rejected")["reason"]
    )

    engine = TradingEngine.__new__(TradingEngine)
    engine.alpaca = SimpleNamespace(supports_fractional=False)
    assert not engine._fractionable({"fractionable": True})
    engine.alpaca = SimpleNamespace(supports_fractional=True)
    assert engine._fractionable({"fractionable": True})
