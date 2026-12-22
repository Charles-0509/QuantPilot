"""Dec 8/9: DAY bracket legs expired at the close and left positions unprotected overnight."""

import asyncio
from datetime import UTC, datetime

import pandas as pd
from app.config import Settings
from app.database import Base
from app.models import EngineState, EventLog, OrderRecord, Signal, Strategy, StrategyPosition
from app.services import engine as engine_module
from app.services.engine import TradingEngine
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

DEFINITION = {
    "name": "布林带均值回归",
    "symbols": ["SPY"],
    "timeframe": "15Min",
    "entry": {"children": []},
    "exit": {"children": []},
    "position": {"mode": "fixed_qty", "value": 20},
    "order": {"time_in_force": "day", "stop_loss": {"value": 2}, "take_profit": {"value": 4}},
}


class Broker:
    configured = True
    paper = True

    def __init__(self, open_orders=(), bid=690.0, position=57):
        self.open = list(open_orders)
        self.bid = bid
        self.position = position
        self.submitted = []
        self.by_client = {}

    def stop_streams(self):
        return None

    def get_clock(self):
        return {"is_open": True}

    def connection_status(self):
        return {"configured": True, "state": "connected", "health": {}}

    def get_open_orders_fresh(self):
        return [dict(order) for order in self.open]

    def get_positions_fresh(self):
        return [{"symbol": "SPY", "qty": str(self.position)}]

    def get_latest_quotes(self, symbols):
        return {
            "SPY": {
                "bid_price": self.bid,
                "ask_price": self.bid + 0.01,
                "timestamp": datetime.now(UTC).isoformat(),
            }
        }

    def get_order_by_client_id(self, client_order_id):
        return self.by_client.get(client_order_id)

    def submit_protection_order(self, symbol, qty, stop, take, client_order_id):
        order = {
            "id": f"oco-{len(self.submitted)}",
            "client_order_id": client_order_id,
            "symbol": symbol,
            "side": "sell",
            "type": "limit",
            "order_class": "oco",
            "qty": str(qty),
            "filled_qty": "0",
            "status": "new",
            "limit_price": str(take),
            "legs": [
                {
                    "id": f"oco-{len(self.submitted)}-sl",
                    "client_order_id": f"leg-{len(self.submitted)}",
                    "symbol": symbol,
                    "side": "sell",
                    "type": "stop",
                    "qty": str(qty),
                    "filled_qty": "0",
                    "status": "held",
                    "stop_price": str(stop),
                }
            ],
        }
        self.submitted.append((symbol, qty, stop, take, client_order_id))
        self.by_client[client_order_id] = order
        self.open.append(order)
        return order


def setup(tmp_path, monkeypatch, broker, *, engine_status="running"):
    database_engine = create_engine(f"sqlite:///{tmp_path / 'protect.db'}")
    Base.metadata.create_all(database_engine)
    sessions = sessionmaker(bind=database_engine, expire_on_commit=False)
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)

    async def no_broadcast(*_args, **_kwargs):
        return None

    monkeypatch.setattr(engine_module.websocket_manager, "broadcast", no_broadcast)
    with sessions() as db:
        db.add(EngineState(user_id=1, status=engine_status, reason="t"))
        db.add(
            Strategy(
                id="s", owner_user_id=1, name="布林带均值回归", definition=DEFINITION, enabled=True
            )
        )
        db.add(
            Signal(
                id="sig",
                user_id=1,
                unique_key="sig",
                strategy_id="s",
                symbol="SPY",
                action="buy",
                bar_timestamp=datetime(2026, 12, 9, 16, 45, tzinfo=UTC),
                price=680,
                status="submitted",
            )
        )
        db.add(
            OrderRecord(
                id="entry",
                user_id=1,
                client_order_id="qp-b-entry",
                strategy_id="s",
                signal_id="sig",
                symbol="SPY",
                side="buy",
                order_type="market",
                qty=20,
                status="filled",
                filled_qty=20,
                filled_avg_price=680.0,
            )
        )
        db.add(StrategyPosition(user_id=1, strategy_id="s", symbol="SPY", qty=20, entry_count=1))
        db.commit()
    engine = TradingEngine(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "x.db")), broker, user_id=1
    )
    return engine, sessions


def test_expired_bracket_legs_are_rearmed_once_as_gtc_oco(tmp_path, monkeypatch):
    broker = Broker()
    engine, sessions = setup(tmp_path, monkeypatch, broker)
    first = asyncio.run(engine.repair_missing_protection())
    second = asyncio.run(engine.repair_missing_protection())
    assert [item["status"] for item in first] == ["submitted"]
    assert second == []  # the new OCO now protects the position
    assert broker.submitted == [("SPY", 20.0, 666.4, 707.2, broker.submitted[0][4])]
    assert broker.submitted[0][4].startswith("qp-p-")
    with sessions() as db:
        records = {
            row.id: row for row in db.scalars(select(OrderRecord).where(OrderRecord.side == "sell"))
        }
    assert set(records) == {"oco-0", "oco-0-sl"}
    assert all(row.strategy_id == "s" and row.signal_id == "sig" for row in records.values())


def test_repair_skips_when_price_is_below_stop_or_engine_paused(tmp_path, monkeypatch):
    broker = Broker(bid=660.0)
    engine, sessions = setup(tmp_path, monkeypatch, broker)
    result = asyncio.run(engine.repair_missing_protection())
    assert result[0]["status"] == "skipped" and broker.submitted == []
    with sessions() as db:
        assert "不高于止损价" in db.scalar(select(EventLog.message).order_by(EventLog.id.desc()))
    paused = Broker()
    (tmp_path / "paused").mkdir()
    engine, _ = setup(tmp_path / "paused", monkeypatch, paused, engine_status="paused")
    assert asyncio.run(engine.repair_missing_protection()) == [] and paused.submitted == []


def test_repair_never_stacks_on_existing_protection_or_oversells(tmp_path, monkeypatch):
    leg = {
        "id": "tp",
        "client_order_id": "leg",
        "symbol": "SPY",
        "side": "sell",
        "type": "limit",
        "qty": "20",
        "filled_qty": "0",
        "status": "new",
        "parent_order_id": "entry",
    }
    broker = Broker(open_orders=[leg])
    engine, _ = setup(tmp_path, monkeypatch, broker)
    assert asyncio.run(engine.repair_missing_protection()) == [] and broker.submitted == []
    short = Broker(position=10)
    (tmp_path / "short").mkdir()
    engine, _ = setup(tmp_path / "short", monkeypatch, short)
    assert (
        asyncio.run(engine.repair_missing_protection())[0]["status"] == "skipped"
        and short.submitted == []
    )


def test_market_bracket_entries_use_gtc_so_legs_survive_the_close():
    assert (
        TradingEngine._entry_time_in_force(
            {"order_type": "market", "time_in_force": "day", "stop_price": 1, "take_price": 2}
        )
        == "gtc"
    )
    assert (
        TradingEngine._entry_time_in_force(
            {"order_type": "limit", "time_in_force": "day", "stop_price": 1, "take_price": 2}
        )
        == "day"
    )
    assert (
        TradingEngine._entry_time_in_force({"order_type": "market", "time_in_force": "day"})
        == "day"
    )


def test_held_stop_sibling_counts_as_protection(tmp_path, monkeypatch):
    take = {
        "id": "tp",
        "client_order_id": "leg-tp",
        "symbol": "SPY",
        "side": "sell",
        "type": "limit",
        "qty": "20",
        "filled_qty": "0",
        "status": "new",
        "parent_order_id": "entry",
    }
    parent = {
        "id": "entry",
        "client_order_id": "qp-b-entry",
        "symbol": "SPY",
        "side": "buy",
        "status": "filled",
        "legs": [take, {**take, "id": "sl", "type": "stop", "status": "held"}],
    }
    broker = Broker(open_orders=[take])
    broker.by_client["qp-b-entry"] = parent
    engine, _ = setup(tmp_path, monkeypatch, broker)
    completed = asyncio.run(engine._with_held_sibling_legs(broker.get_open_orders_fresh()))
    assert sorted(order["id"] for order in completed) == ["sl", "tp"]


def test_previous_session_bar_is_not_stalled_right_after_the_open():
    engine = TradingEngine.__new__(TradingEngine)
    strategy = type("S", (), {"id": "s", "name": "n"})()
    engine._evaluation_status = {}
    TradingEngine._record_evaluation(
        engine,
        strategy,
        "SPY",
        "15Min",
        "no_trigger",
        pd.Timestamp("2026-12-08T20:45Z").to_pydatetime(),
    )
    engine._evaluation_status[("s", "SPY")]["checked_at"] = "2026-12-09T14:30:30+00:00"
    at_open = datetime(2026, 12, 9, 14, 31, tzinfo=UTC)
    assert TradingEngine.evaluation_health(engine, True, at_open)["stalled"] == []
    later = datetime(2026, 12, 9, 15, 20, tzinfo=UTC)
    engine._evaluation_status[("s", "SPY")]["checked_at"] = "2026-12-09T15:19:00+00:00"
    assert TradingEngine.evaluation_health(engine, True, later)["stalled"] == ["n/SPY"]


def test_dashboard_fills_include_bracket_stop_exits(tmp_path, monkeypatch):
    from app.api import recent_fills

    engine, sessions = setup(tmp_path, monkeypatch, Broker())
    with sessions() as db:
        db.get(OrderRecord, "entry").raw = {"filled_at": "2026-12-09T17:00:12Z"}
        db.add(
            OrderRecord(
                id="sl",
                user_id=1,
                client_order_id="leg-sl",
                strategy_id="s",
                signal_id="sig",
                symbol="SPY",
                side="sell",
                order_type="stop",
                qty=20,
                status="filled",
                filled_qty=20,
                filled_avg_price=666.1,
                raw={"parent_order_id": "entry", "filled_at": "2026-12-09T19:00:00Z"},
            )
        )
        db.commit()
        fills = recent_fills(db, 1)
    assert [(fill["symbol"], fill["label"], fill["price"]) for fill in fills] == [
        ("SPY", "止损", 666.1),
        ("SPY", "开仓", 680.0),
    ]
