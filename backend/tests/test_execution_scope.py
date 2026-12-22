"""Checklist 01: circuit breakers, pauses and protective orders have explicit scopes."""

import asyncio

import pandas as pd
from app.config import Settings
from app.database import Base
from app.models import EngineState, OrderRecord, RiskAction, Signal, Strategy, StrategyPosition
from app.schemas import RuleDefinition
from app.services import engine as engine_module
from app.services import execution_scope
from app.services.backtest import run_backtest
from app.services.engine import TradingEngine
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker


def bracket(
    order_id: str, client_id: str, symbol: str, qty: float, filled: float, status: str
) -> dict:
    return {
        "id": order_id,
        "client_order_id": client_id,
        "symbol": symbol,
        "side": "buy",
        "type": "market",
        "qty": str(qty),
        "filled_qty": str(filled),
        "status": status,
        "legs": [
            {
                "id": f"{order_id}-tp",
                "client_order_id": f"{order_id}-tp-x",
                "symbol": symbol,
                "side": "sell",
                "type": "limit",
                "qty": str(qty),
                "filled_qty": "0",
                "status": "new" if status == "filled" else "held",
            },
            {
                "id": f"{order_id}-sl",
                "client_order_id": f"{order_id}-sl-x",
                "symbol": symbol,
                "side": "sell",
                "type": "stop",
                "qty": str(qty),
                "filled_qty": "0",
                "status": "new" if status == "filled" else "held",
            },
        ],
    }


class Broker:
    configured = True
    paper = True

    def __init__(self) -> None:
        self.orders = [
            # Manual GTC limit order of the user.
            {
                "id": "manual-1",
                "client_order_id": "my-own-order",
                "symbol": "AAPL",
                "side": "buy",
                "type": "limit",
                "qty": "3",
                "filled_qty": "0",
                "status": "new",
            },
            # Filled strategy entry: its stop/take legs protect 10 SPY.
            bracket("held-1", "qp-b-held", "SPY", 10, 10, "filled"),
            # Unfilled strategy entry waiting at the broker.
            bracket("pending-1", "qp-b-pending", "QQQ", 5, 0, "new"),
        ]
        self.positions = [{"symbol": "SPY", "qty": "10"}, {"symbol": "AAPL", "qty": "1"}]
        self.cancel_calls: list[str] = []
        self.lose_cancels = 0
        self.submits = 0

    def stop_streams(self) -> None:
        return None

    def _open(self) -> list[dict]:
        def live(order: dict) -> bool:
            return order["status"] not in {"filled", "canceled"} or any(
                leg["status"] not in {"filled", "canceled"} for leg in order.get("legs", [])
            )

        return [order for order in self.orders if live(order)]

    def get_open_orders_fresh(self) -> list[dict]:
        return [
            dict(order, legs=[dict(leg) for leg in order.get("legs", [])]) for order in self._open()
        ]

    def get_orders(self, status: str = "all") -> list[dict]:
        return self.get_open_orders_fresh()

    def get_order_by_id(self, order_id: str):
        return next(
            (row for row in TradingEngine._flatten_orders(self.orders) if row["id"] == order_id),
            None,
        )

    def get_positions_fresh(self) -> list[dict]:
        return [dict(item) for item in self.positions]

    get_positions = get_positions_fresh

    def cancel_order(self, order_id: str) -> None:
        self.cancel_calls.append(order_id)
        if self.lose_cancels:
            self.lose_cancels -= 1
            raise ConnectionError("cancel response lost")
        for order in self.orders:
            if order["id"] == order_id:
                order["status"] = "canceled"
                for leg in order.get("legs", []):
                    leg["status"] = "canceled"

    def cancel_all_orders(self) -> list:
        for order in self.orders:
            self.cancel_order(order["id"])
        return []

    def submit_order(self, *args, **kwargs):  # pragma: no cover - must never run
        self.submits += 1
        raise AssertionError("halts never submit orders")


def setup(tmp_path, monkeypatch):
    database_engine = create_engine(f"sqlite:///{tmp_path / 'scope.db'}")
    Base.metadata.create_all(database_engine)
    sessions = sessionmaker(bind=database_engine, expire_on_commit=False)
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)

    async def no_broadcast(*_args, **_kwargs):
        return None

    monkeypatch.setattr(engine_module.websocket_manager, "broadcast", no_broadcast)
    definition = {
        "name": "S",
        "symbols": ["SPY", "QQQ"],
        "entry": {"children": []},
        "exit": {"children": []},
        "order": {"stop_loss": {"value": 2}, "take_profit": {"value": 4}},
    }
    with sessions() as db:
        db.add(EngineState(user_id=1, status="running", reason="test"))
        db.add(Strategy(id="s1", owner_user_id=1, name="S", definition=definition, enabled=True))
        for sid, symbol in (("sig-held", "SPY"), ("sig-pending", "QQQ")):
            db.add(
                Signal(
                    id=sid,
                    user_id=1,
                    unique_key=sid,
                    strategy_id="s1",
                    symbol=symbol,
                    bar_timestamp=pd.Timestamp("2026-11-20T15:00Z").to_pydatetime(),
                    action="buy",
                    price=100,
                    status="submitted",
                )
            )
        db.add(
            OrderRecord(
                id="held-1",
                user_id=1,
                client_order_id="qp-b-held",
                strategy_id="s1",
                signal_id="sig-held",
                symbol="SPY",
                side="buy",
                order_type="market",
                qty=10,
                status="filled",
                filled_qty=10,
            )
        )
        for leg in ("held-1-tp", "held-1-sl"):
            db.add(
                OrderRecord(
                    id=leg,
                    user_id=1,
                    client_order_id=f"leg-{leg}",
                    strategy_id="s1",
                    signal_id="sig-held",
                    symbol="SPY",
                    side="sell",
                    order_type="stop" if leg.endswith("sl") else "limit",
                    qty=10,
                    status="new",
                    filled_qty=0,
                    raw={"parent_order_id": "held-1"},
                )
            )
        db.add(
            OrderRecord(
                id="pending-1",
                user_id=1,
                client_order_id="qp-b-pending",
                strategy_id="s1",
                signal_id="sig-pending",
                symbol="QQQ",
                side="buy",
                order_type="market",
                qty=5,
                status="new",
                filled_qty=0,
            )
        )
        db.add(StrategyPosition(user_id=1, strategy_id="s1", symbol="SPY", qty=10, entry_count=1))
        db.commit()
    return sessions


def make_engine(tmp_path, broker) -> TradingEngine:
    return TradingEngine(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")), broker, user_id=1
    )


def test_circuit_breaker_cancels_only_unfilled_strategy_entries(tmp_path, monkeypatch) -> None:
    sessions = setup(tmp_path, monkeypatch)
    broker = Broker()
    engine = make_engine(tmp_path, broker)
    action_id = asyncio.run(engine.halt_new_risk("单日亏损达到 3.10%"))

    assert broker.cancel_calls == ["pending-1"]
    by_id = {order["id"]: order for order in broker.orders}
    assert by_id["manual-1"]["status"] == "new"
    assert [leg["status"] for leg in by_id["held-1"]["legs"]] == ["new", "new"]
    assert by_id["pending-1"]["status"] == "canceled"
    with sessions() as db:
        state = db.scalar(select(EngineState).where(EngineState.user_id == 1))
        action = db.get(RiskAction, action_id)
    assert state.status == "paused"
    assert action.status == "completed" and action.scope == "entries"
    assert [item["order_id"] for item in action.details["cancelled"]] == ["pending-1"]
    kept = {item["order_id"]: item["role"] for item in action.details["kept"]}
    assert kept == {"manual-1": "manual", "held-1-tp": "protective", "held-1-sl": "protective"}
    assert action.details["protection"] == [
        {
            "strategy_id": "s1",
            "symbol": "SPY",
            "owned_qty": 10.0,
            "protected_qty": 10.0,
            "status": "protected",
            "broker_qty": 10.0,
        }
    ]
    assert broker.submits == 0


def test_lost_cancel_and_restart_settle_without_new_orders(tmp_path, monkeypatch) -> None:
    sessions = setup(tmp_path, monkeypatch)
    broker = Broker()
    # The entry partly filled before the breaker: 2 of 5 QQQ.
    broker.orders[2]["filled_qty"] = "2"
    broker.orders[2]["status"] = "partially_filled"
    broker.positions.append({"symbol": "QQQ", "qty": "2"})
    with sessions() as db:
        db.add(StrategyPosition(user_id=1, strategy_id="s1", symbol="QQQ", qty=2, entry_count=1))
        db.get(OrderRecord, "pending-1").filled_qty = 2
        db.commit()
    broker.lose_cancels = 2  # both attempts lose their response and leave the order open
    action_id = asyncio.run(make_engine(tmp_path, broker).halt_new_risk("日内回撤达到 5.20%"))
    with sessions() as db:
        action = db.get(RiskAction, action_id)
    assert action.status == "pending_reconciliation"
    assert [item["order_id"] for item in action.details["still_open"]] == ["pending-1"]

    # A new process (restart) rechecks.  The cancel now goes through; Alpaca then
    # activates the legs for the 2 filled shares.
    def settle(order_id: str) -> None:
        Broker.cancel_order(broker, order_id)
        if order_id == "pending-1":
            for leg in broker.orders[2]["legs"]:
                leg.update(status="new", qty="2")

    broker.cancel_order = settle
    restarted = make_engine(tmp_path, broker)
    asyncio.run(restarted.recheck_risk_actions())
    asyncio.run(restarted.recheck_risk_actions())  # repeated processing is a no-op
    with sessions() as db:
        action = db.get(RiskAction, action_id)
        leg = db.get(OrderRecord, "pending-1-sl")
        assert leg is not None and leg.strategy_id == "s1" and leg.qty == 2
        assert leg.parent_order_id == "pending-1" and leg.status == "new"
    assert action.status == "completed"
    assert action.details["still_open"] == []
    statuses = {row["symbol"]: row["status"] for row in action.details["protection"]}
    assert statuses == {"SPY": "protected", "QQQ": "protected"}
    assert broker.submits == 0
    assert broker.cancel_calls.count("pending-1") == 3


def test_recheck_never_touches_entries_created_after_the_action(tmp_path, monkeypatch) -> None:
    setup(tmp_path, monkeypatch)
    broker = Broker()
    broker.lose_cancels = 2
    engine = make_engine(tmp_path, broker)
    asyncio.run(engine.halt_new_risk("单日亏损达到 3.10%"))
    broker.lose_cancels = 0
    broker.orders.append(bracket("later-1", "qp-b-later", "IWM", 1, 0, "new"))
    asyncio.run(engine.recheck_risk_actions())
    assert "later-1" not in broker.cancel_calls


def test_halt_survives_unavailable_initial_snapshot_and_only_retries_its_own_targets(
    tmp_path, monkeypatch
):
    sessions = setup(tmp_path, monkeypatch)
    broker = Broker()
    original = broker.get_open_orders_fresh
    broker.get_open_orders_fresh = lambda: (_ for _ in ()).throw(TimeoutError())
    action_id = asyncio.run(make_engine(tmp_path, broker).halt_new_risk("connection interrupted"))
    with sessions() as db:
        action = db.get(RiskAction, action_id)
        assert action.status == "pending_reconciliation"
        assert action.details["targets"] == ["pending-1"]
        assert db.scalar(select(EngineState.status)) == "paused"
    broker.get_open_orders_fresh = original
    broker.orders.append(bracket("later", "qp-b-later", "BBB", 1, 0, "new"))
    restarted = make_engine(tmp_path, broker)
    asyncio.run(restarted.recheck_risk_actions())
    assert broker.cancel_calls == ["pending-1"]
    with sessions() as db:
        assert db.get(RiskAction, action_id).status == "completed"
        assert db.get(OrderRecord, "pending-1").status == "canceled"


def test_user_pause_keeps_protection_and_account_cancel_is_explicit(tmp_path, monkeypatch) -> None:
    sessions = setup(tmp_path, monkeypatch)
    broker = Broker()
    engine = make_engine(tmp_path, broker)
    asyncio.run(engine.pause("用户暂停", cancel_orders=True))
    assert broker.cancel_calls == ["pending-1"]
    result = asyncio.run(engine.cancel_all_orders("用户账户级紧急撤单"))
    assert {order["status"] for order in broker.orders} == {"canceled"}
    with sessions() as db:
        kinds = [row.kind for row in db.scalars(select(RiskAction).order_by(RiskAction.id))]
    assert kinds == ["user_pause", "account_cancel"]
    assert result["protection"][0]["status"] == "unprotected"


def test_halt_plan_scopes() -> None:
    orders = [
        {"id": "a", "client_order_id": "qp-b-1", "status": "new", "qty": "1"},
        {"id": "b", "client_order_id": "qp-s-1", "status": "new", "qty": "1"},
        {"id": "c", "client_order_id": "x", "parent_order_id": "p", "status": "new", "qty": "1"},
        {"id": "d", "client_order_id": "manual", "status": "new", "qty": "1"},
        {"id": "e", "client_order_id": "qp-sweep-buy-1", "status": "accepted", "qty": "1"},
        {"id": "f", "client_order_id": "qp-b-2", "status": "filled", "qty": "1"},
    ]
    roles = {"p": "entry", "a": "entry", "e": "cash_entry"}
    entries = execution_scope.halt_plan(orders, roles)
    assert [item["order_id"] for item in entries["cancel"]] == ["a", "e"]
    assert {item["order_id"]: item["role"] for item in entries["keep"]} == {
        "b": "exit",
        "c": "protective",
        "d": "manual",
    }
    account = execution_scope.halt_plan(orders, roles, scope="account")
    assert len(account["cancel"]) == 5


def test_missing_cancel_response_cannot_settle_from_absence_or_touch_a_lookalike(
    tmp_path, monkeypatch
):
    sessions = setup(tmp_path, monkeypatch)
    broker = Broker()
    broker.orders[0]["client_order_id"] = "qp-b-manual"
    broker.get_order_by_id = lambda key: None
    engine = make_engine(tmp_path, broker)
    action_id = asyncio.run(engine.halt_new_risk("pause"))
    with sessions() as db:
        action = db.get(RiskAction, action_id)
        assert action.status == "pending_reconciliation" and not action.details["cancelled"]
    assert broker.cancel_calls == ["pending-1"]
    asyncio.run(engine.recheck_risk_actions())
    with sessions() as db:
        assert db.get(RiskAction, action_id).status == "pending_reconciliation"
    broker.get_order_by_id = lambda key: Broker.get_order_by_id(broker, key)
    asyncio.run(engine.recheck_risk_actions())
    with sessions() as db:
        action = db.get(RiskAction, action_id)
        assert action.status == "completed"
        assert [row["order_id"] for row in action.details["cancelled"]] == ["pending-1"]
    assert broker.cancel_calls == ["pending-1"]


def test_entry_fills_during_halt_and_is_never_reported_as_cancelled(tmp_path, monkeypatch):
    sessions = setup(tmp_path, monkeypatch)
    broker = Broker()

    def fill(order_id):
        assert order_id == "pending-1"
        broker.orders[2].update(status="filled", filled_qty="5", legs=[])
        broker.positions.append({"symbol": "QQQ", "qty": "5"})
        raise TimeoutError()

    broker.cancel_order = fill
    engine = make_engine(tmp_path, broker)
    action_id = asyncio.run(engine.halt_new_risk("pause"))
    with sessions() as db:
        action = db.get(RiskAction, action_id)
        assert not action.details["cancelled"]
        assert action.details["other_terminal"][0]["status"] == "filled"
        assert action.status == "pending_reconciliation"
        assert action.details["protection_problems"][0]["symbol"] == "QQQ"
        assert engine._owned_qty("s1", "QQQ") == 5


def test_backtest_breaker_keeps_protection_like_the_engine() -> None:
    """Same rule on both sides: the breaker drops pending entries, protection keeps working."""
    assert execution_scope.cancel_on_halt(execution_scope.ROLE_ENTRY)
    assert not execution_scope.cancel_on_halt(execution_scope.ROLE_PROTECTIVE)
    assert not execution_scope.cancel_on_halt(execution_scope.ROLE_EXIT)
    index = pd.date_range("2026-01-05 15:00", periods=40, freq="D", tz="UTC")
    close = [100.0] * 40
    frame = pd.DataFrame(
        {"open": close, "high": close, "low": close, "close": close, "volume": 1e6}, index=index
    )
    frame.iloc[31, :4] = [90, 90, 88, 89]  # day 31 gaps down 10% at the open: the breaker trips
    frame.iloc[32:, :4] = 89  # while yesterday's entry signal is still pending
    frame.iloc[35, :4] = [89, 89, 70, 72]  # later the stop placed before the breaker still fires
    definition = RuleDefinition.model_validate(
        {
            "name": "B",
            "symbols": ["AAA"],
            "timeframe": "1Day",
            "warmup_bars": 30,
            "entry": {
                "children": [
                    {
                        "type": "condition",
                        "left": {"kind": "price", "field": "close"},
                        "operator": ">",
                        "right": {"kind": "number", "value": 0},
                    }
                ]
            },
            "exit": {"children": []},
            "position": {
                "mode": "percent_equity",
                "value": 50,
                "allow_pyramiding": True,
                "max_additions": 5,
            },
            "order": {"stop_loss": {"value": 25}, "take_profit": {"value": 50}},
            "risk": {"max_symbol_pct": 100, "cooldown_bars": 0},
        }
    )
    result = run_backtest(
        definition,
        {"AAA": frame},
        slippage_bps=0,
        risk_settings={"max_daily_loss_pct": 3, "max_symbol_pct": 100},
    )
    # The stop installed before the breaker still closes the position afterwards.
    assert any(trade["reason"].startswith("止损") for trade in result.trades)
    assert any(event.get("reason") == "熔断后撤销未成交入场" for event in result.decisions)


def test_halt_drill_verdict_matches_a_real_breaker_result(tmp_path, monkeypatch) -> None:
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "halt_drill", Path(__file__).resolve().parents[2] / "scripts" / "halt-drill.py"
    )
    drill = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(drill)
    sessions = setup(tmp_path, monkeypatch)
    broker = Broker()
    action_id = asyncio.run(make_engine(tmp_path, broker).halt_new_risk("熔断演练 r1"))
    with sessions() as db:
        action = db.get(RiskAction, action_id)
        details = {**action.details, "_status": action.status}
    run = {
        "strategy_id": "s1",
        "symbol": "SPY",
        "protected_legs": ["held-1-tp", "held-1-sl"],
        "orders": {"manual": {"order_id": "manual-1"}, "pending_entry": {"order_id": "pending-1"}},
    }
    flat = engine_module.TradingEngine._flatten_orders(broker.get_open_orders_fresh())
    verdict = drill.verify(run, flat, details)
    assert verdict["passed"], verdict
    assert not drill.verify(run, flat, {**details, "cancelled": []})["passed"]
    assert not drill.verify(run, flat, {**details, "protection": []})["passed"]
    assert not drill.verify(run, flat, {**details, "unconfirmed": ["pending-1"]})["passed"]
    assert not drill.verify(
        run, flat, {**details, "protection": [{**details["protection"][0], "broker_qty": 0}]}
    )["passed"]
    assert not drill.verify({**run, "protected_legs": ["held-1-tp"]}, flat, details)["passed"]
    # A breaker that also cancelled the protection must fail the drill.
    broker.cancel_order("held-1")
    failed = drill.verify(
        run, engine_module.TradingEngine._flatten_orders(broker.get_open_orders_fresh()), details
    )
    assert not failed["checks"]["protective_legs_kept"] and not failed["passed"]
