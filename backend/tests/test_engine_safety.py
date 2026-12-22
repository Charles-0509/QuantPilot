import asyncio
import threading
from datetime import UTC

import pytest
from app import database
from app.config import Settings
from app.database import Base
from app.models import (
    EngineState,
    ExecutionIncident,
    OrderRecord,
    Strategy,
    StrategyPosition,
)
from app.services import engine as engine_module
from app.services.engine import ExecutionQuarantineError, TradingEngine
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker


class FakeAlpaca:
    configured = False

    def stop_streams(self) -> None:
        return None


class SafetyAlpaca(FakeAlpaca):
    configured = True

    def __init__(self, *, cancel_fails: bool = False) -> None:
        self.positions = [{"symbol": "SPY", "qty": "4"}]
        self.open_orders = [
            {
                "id": "qp-trailing",
                "client_order_id": "qp-t-safety",
                "symbol": "SPY",
                "side": "sell",
                "type": "trailing_stop",
                "qty": "5",
                "filled_qty": "0",
                "status": "new",
            }
        ]

        self.all_orders = list(self.open_orders)
        self.cancel_fails = cancel_fails
        self.cancel_calls: list[str] = []

    def get_orders(self, status: str = "all") -> list[dict]:
        source = self.open_orders if status == "open" else self.all_orders
        return [dict(order) for order in source]

    def get_open_orders_fresh(self) -> list[dict]:
        return self.get_orders("open")

    def get_positions(self) -> list[dict]:
        return [dict(position) for position in self.positions]

    def get_positions_fresh(self) -> list[dict]:
        return self.get_positions()

    def get_order_by_id(self, order_id):
        if order_id == "qp-trailing":
            if self.open_orders:
                return self.open_orders[0]
            return dict(
                id=order_id, symbol="SPY", side="sell", qty=5, filled_qty=0, status="canceled"
            )
        return None

    def cancel_order(self, order_id: str) -> None:
        self.cancel_calls.append(order_id)
        if self.cancel_fails:
            raise ConnectionError("cancel response lost")
        self.open_orders = [order for order in self.open_orders if order["id"] != order_id]


def test_fill_deltas_create_strategy_owned_positions_idempotently(tmp_path, monkeypatch) -> None:
    database_engine = create_engine(f"sqlite:///{tmp_path / 'engine-safety.db'}")
    Base.metadata.create_all(database_engine)
    sessions = sessionmaker(bind=database_engine, expire_on_commit=False)
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)
    monkeypatch.setattr(database, "SessionLocal", sessions)
    engine = TradingEngine(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")),
        FakeAlpaca(),
        user_id=7,
    )

    with sessions() as db:
        buy = OrderRecord(
            id="buy-order",
            user_id=7,
            client_order_id="buy-client",
            strategy_id="strategy-1",
            signal_id="signal-1",
            symbol="SPY",
            side="buy",
            order_type="market",
            qty=10,
            notional=5000,
            status="partially_filled",
        )
        db.add(buy)
        db.flush()
        engine._apply_fill_delta(db, buy, {"filled_qty": "4"})
        engine._apply_fill_delta(db, buy, {"filled_qty": "4"})
        engine._apply_fill_delta(db, buy, {"filled_qty": "10"})
        db.commit()

        position = db.scalar(select(StrategyPosition))
        assert position is not None
        assert position.qty == 10
        assert buy.filled_qty == 10

        sell = OrderRecord(
            id="sell-order",
            user_id=7,
            client_order_id="sell-client",
            strategy_id="strategy-1",
            signal_id="signal-2",
            symbol="SPY",
            side="sell",
            order_type="market",
            qty=3,
            notional=None,
            status="filled",
        )
        db.add(sell)
        db.flush()
        engine._apply_fill_delta(db, sell, {"filled_qty": "3"})
        db.commit()
        assert position.qty == 7
        assert engine._owned_qty("strategy-1", "SPY") == 7

    database_engine.dispose()


@pytest.mark.asyncio
async def test_untracked_manual_sell_is_quarantined_and_cancels_qp_sell_orders(
    tmp_path, monkeypatch
) -> None:
    database_engine = create_engine(f"sqlite:///{tmp_path / 'manual-sell.db'}")
    Base.metadata.create_all(database_engine)
    sessions = sessionmaker(bind=database_engine, expire_on_commit=False)
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)

    async def no_broadcast(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(engine_module.websocket_manager, "broadcast", no_broadcast)
    alpaca = SafetyAlpaca()
    engine = TradingEngine(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")),
        alpaca,
        user_id=7,
    )
    with sessions() as db:
        db.add_all(
            [
                Strategy(
                    id="strategy-1",
                    owner_user_id=7,
                    name="Safety strategy",
                    description="",
                    is_template=False,
                    enabled=True,
                    definition={},
                ),
                EngineState(user_id=7, status="running", reason="test"),
                StrategyPosition(user_id=7, strategy_id="strategy-1", symbol="SPY", qty=5),
                OrderRecord(
                    id="qp-trailing",
                    user_id=7,
                    client_order_id="qp-t-safety",
                    strategy_id="strategy-1",
                    signal_id=None,
                    symbol="SPY",
                    side="sell",
                    order_type="trailing_stop",
                    qty=5,
                    notional=None,
                    status="new",
                ),
            ]
        )
        db.commit()

    await engine.handle_trade_update(
        {
            "event": "fill",
            "order": {
                "id": "manual-order",
                "symbol": "SPY",
                "side": "sell",
                "status": "filled",
                "filled_qty": "1",
            },
        }
    )

    with sessions() as db:
        position = db.scalar(select(StrategyPosition))
        state = db.scalar(select(EngineState).where(EngineState.user_id == 7))
        incident = db.scalar(select(ExecutionIncident))
        # The manual sale removed 1 share: ownership drops to the broker's 4, not to 0.
        assert position is not None and position.qty == 4
        assert state is not None and state.status == "paused"
        assert incident is not None and incident.status == "contained"
        assert incident.details["ledger_adjustment"]["owned_after"] == {"strategy-1": 4.0}
    assert alpaca.cancel_calls == ["qp-trailing"]
    database_engine.dispose()


@pytest.mark.asyncio
async def test_active_manual_sell_quarantine_blocks_resume_until_fresh_cancel_confirmed(
    tmp_path, monkeypatch
) -> None:
    database_engine = create_engine(f"sqlite:///{tmp_path / 'manual-sell-retry.db'}")
    Base.metadata.create_all(database_engine)
    sessions = sessionmaker(bind=database_engine, expire_on_commit=False)
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)

    async def no_broadcast(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(engine_module.websocket_manager, "broadcast", no_broadcast)
    alpaca = SafetyAlpaca(cancel_fails=True)
    engine = TradingEngine(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")),
        alpaca,
        user_id=7,
    )
    with sessions() as db:
        db.add_all(
            [
                Strategy(
                    id="strategy-1",
                    owner_user_id=7,
                    name="Safety strategy",
                    description="",
                    is_template=False,
                    enabled=True,
                    definition={},
                ),
                EngineState(user_id=7, status="running", reason="test"),
                StrategyPosition(user_id=7, strategy_id="strategy-1", symbol="SPY", qty=5),
                OrderRecord(
                    id="qp-trailing",
                    user_id=7,
                    client_order_id="qp-t-safety",
                    strategy_id="strategy-1",
                    signal_id=None,
                    symbol="SPY",
                    side="sell",
                    order_type="trailing_stop",
                    qty=5,
                    notional=None,
                    status="new",
                ),
            ]
        )
        db.commit()

    await engine.handle_trade_update(
        {
            "event": "fill",
            "order": {
                "id": "manual-order",
                "client_order_id": "manual-order-client",
                "symbol": "SPY",
                "side": "sell",
                "status": "filled",
                "qty": "1",
                "filled_qty": "1",
            },
        }
    )
    with pytest.raises(ExecutionQuarantineError):
        await engine.resume("unsafe resume")

    alpaca.cancel_fails = False
    assert await engine._contain_active_execution_incidents() is True
    await engine.resume("confirmed safe")
    with sessions() as db:
        incident = db.scalar(select(ExecutionIncident))
        state = db.scalar(select(EngineState).where(EngineState.user_id == 7))
    assert incident is not None and incident.status == "contained"
    assert state is not None and state.status == "running"
    database_engine.dispose()


@pytest.mark.asyncio
async def test_rest_reconciliation_detects_manual_sell_when_stream_was_missed(
    tmp_path, monkeypatch
) -> None:
    database_engine = create_engine(f"sqlite:///{tmp_path / 'manual-sell-rest.db'}")
    Base.metadata.create_all(database_engine)
    sessions = sessionmaker(bind=database_engine, expire_on_commit=False)
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)

    async def no_broadcast(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(engine_module.websocket_manager, "broadcast", no_broadcast)
    alpaca = SafetyAlpaca()
    alpaca.all_orders.append(
        {
            "id": "manual-rest-sell",
            "filled_at": engine_module.datetime.now(UTC).isoformat(),
            "client_order_id": "manual-rest-client",
            "symbol": "SPY",
            "side": "sell",
            "type": "market",
            "qty": "1",
            "filled_qty": "1",
            "status": "filled",
        }
    )
    engine = TradingEngine(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")),
        alpaca,
        user_id=7,
    )
    with sessions() as db:
        db.add_all(
            [
                Strategy(
                    id="strategy-1",
                    owner_user_id=7,
                    name="Safety strategy",
                    description="",
                    is_template=False,
                    enabled=True,
                    definition={},
                ),
                EngineState(user_id=7, status="running", reason="test"),
                StrategyPosition(user_id=7, strategy_id="strategy-1", symbol="SPY", qty=5),
                OrderRecord(
                    id="qp-trailing",
                    user_id=7,
                    client_order_id="qp-t-safety",
                    strategy_id="strategy-1",
                    signal_id=None,
                    symbol="SPY",
                    side="sell",
                    order_type="trailing_stop",
                    qty=5,
                    notional=None,
                    status="new",
                ),
            ]
        )
        db.commit()

    await engine.reconcile_orders()

    with sessions() as db:
        incident = db.scalar(select(ExecutionIncident))
        state = db.scalar(select(EngineState).where(EngineState.user_id == 7))
        position = db.scalar(select(StrategyPosition))
        external = db.get(OrderRecord, "manual-rest-sell")
    assert incident is not None and incident.status == "contained"
    assert state is not None and state.status == "paused"
    assert position is not None and position.qty == 4
    assert external is not None and external.strategy_id is None
    assert alpaca.cancel_calls == ["qp-trailing"]
    database_engine.dispose()


@pytest.mark.asyncio
async def test_pause_persists_hard_boundary_before_cancel_request(tmp_path, monkeypatch) -> None:
    database_engine = create_engine(f"sqlite:///{tmp_path / 'pause-boundary.db'}")
    Base.metadata.create_all(database_engine)
    sessions = sessionmaker(bind=database_engine, expire_on_commit=False)
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)

    async def no_broadcast(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(engine_module.websocket_manager, "broadcast", no_broadcast)

    observed: list[str] = []

    class PausingAlpaca(FakeAlpaca):
        configured = True
        open_orders = [
            {
                "id": "entry-1",
                "client_order_id": "qp-b-pause",
                "symbol": "SPY",
                "side": "buy",
                "type": "limit",
                "qty": "1",
                "filled_qty": "0",
                "status": "new",
            }
        ]

        def get_open_orders_fresh(self) -> list[dict]:
            return [dict(order) for order in self.open_orders]

        def get_positions_fresh(self) -> list[dict]:
            return []

        def cancel_all_orders(self) -> list[object]:
            raise AssertionError("a pause must never cancel the whole account")

        def cancel_order(self, order_id: str) -> None:
            with sessions() as db:
                state = db.scalar(select(EngineState).where(EngineState.user_id == 7))
                observed.append(state.status)
            self.open_orders = [order for order in self.open_orders if order["id"] != order_id]

    with sessions() as db:
        db.add(EngineState(user_id=7, status="running", reason="test"))
        db.add(
            OrderRecord(
                id="entry-1",
                user_id=7,
                strategy_id="s",
                client_order_id="qp-b-pause",
                symbol="SPY",
                side="buy",
                order_type="limit",
                status="new",
                qty=1,
            )
        )
        db.commit()

    engine = TradingEngine(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")),
        PausingAlpaca(),
        user_id=7,
    )
    await engine.pause("test pause", cancel_orders=True)

    with sessions() as db:
        state = db.scalar(select(EngineState).where(EngineState.user_id == 7))
        assert state is not None
        assert state.status == "paused"
        assert state.reason == "test pause"
    assert observed == ["paused"]
    database_engine.dispose()


@pytest.mark.asyncio
async def test_emergency_liquidation_holds_gate_until_close_request_finishes(
    tmp_path, monkeypatch
) -> None:
    database_engine = create_engine(f"sqlite:///{tmp_path / 'emergency-gate.db'}")
    Base.metadata.create_all(database_engine)
    sessions = sessionmaker(bind=database_engine, expire_on_commit=False)
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)

    async def no_broadcast(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(engine_module.websocket_manager, "broadcast", no_broadcast)
    close_started = threading.Event()
    allow_close = threading.Event()

    class BlockingCloseAlpaca(FakeAlpaca):
        configured = True

        def get_positions_fresh(self):
            return []

        def get_open_orders_fresh(self):
            return []

        def close_all_positions(self) -> list[object]:
            close_started.set()
            assert allow_close.wait(timeout=2)
            return []

    with sessions() as db:
        db.add(EngineState(user_id=7, status="running", reason="test"))
        db.commit()
    engine = TradingEngine(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")),
        BlockingCloseAlpaca(),
        user_id=7,
    )

    liquidation = asyncio.create_task(engine.emergency_liquidate("test emergency"))
    assert await asyncio.to_thread(close_started.wait, 1)
    resume = asyncio.create_task(engine.resume("resume after emergency"))
    await asyncio.sleep(0.05)
    assert resume.done() is False
    allow_close.set()
    await liquidation
    await resume

    with sessions() as db:
        state = db.scalar(select(EngineState).where(EngineState.user_id == 7))
    assert state is not None and state.status == "running"
    database_engine.dispose()


def test_inactive_bracket_children_do_not_reserve_unfilled_entry_quantity():
    parent = {
        "id": "entry",
        "symbol": "SPY",
        "side": "buy",
        "status": "partially_filled",
        "order_class": "bracket",
        "qty": "20",
        "filled_qty": "12",
        "legs": [
            {"id": "take", "symbol": "SPY", "side": "sell", "status": "held", "qty": "20"},
            {"id": "stop", "symbol": "SPY", "side": "sell", "status": "held", "qty": "20"},
        ],
    }
    assert TradingEngine._reserved_sell_qty([parent], "SPY") == 0
    parent["status"] = "filled"
    parent["filled_qty"] = "20"
    for leg in parent["legs"]:
        leg["status"] = "new"
    assert TradingEngine._reserved_sell_qty([parent], "SPY") == 20
    # Unidentified held sells remain conservatively reserved.
    assert TradingEngine._reserved_sell_qty([parent["legs"][0] | {"status": "held"}], "SPY") == 20


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "unsafe",
    ["open_sell", "short", "ownership", "pending", "pending_trailing", "unavailable", "safe"],
)
async def test_manual_incident_clear_requires_fresh_safe_snapshot(tmp_path, monkeypatch, unsafe):
    from app.models import Signal

    db_engine = create_engine(f"sqlite:///{tmp_path / 'clear.db'}")
    Base.metadata.create_all(db_engine)
    sessions = sessionmaker(bind=db_engine, expire_on_commit=False)
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)
    alpaca = SafetyAlpaca()
    alpaca.positions = [{"symbol": "SPY", "qty": "-1" if unsafe == "short" else "4"}]
    alpaca.open_orders = [] if unsafe != "open_sell" else alpaca.open_orders
    if unsafe == "unavailable":

        def fail():
            raise ConnectionError("snapshot unavailable")

        alpaca.get_positions_fresh = fail
    with sessions() as db:
        db.add(ExecutionIncident(user_id=7, symbol="SPY", status="active", reason="audit"))
        db.add(ExecutionIncident(user_id=8, symbol="SPY", status="active", reason="other user"))
        db.add(EngineState(user_id=7, status="paused", reason="audit"))
        if unsafe == "ownership":
            db.add(StrategyPosition(user_id=7, strategy_id="s", symbol="SPY", qty=5))
        if unsafe in {"pending", "pending_trailing"}:
            db.add(
                Signal(
                    user_id=7,
                    strategy_id="s",
                    symbol="SPY",
                    unique_key="pending",
                    bar_timestamp=engine_module.datetime.now(UTC),
                    action="buy",
                    price=100,
                    status="pending_submission" if unsafe == "pending" else "submitted",
                    payload={"trailing_stop_intent": {"status": "pending_submission"}}
                    if unsafe == "pending_trailing"
                    else {},
                )
            )
        db.commit()
    engine = TradingEngine(Settings(_env_file=None), alpaca, user_id=7)
    if unsafe == "safe":
        assert await engine.clear_execution_incidents() == ["SPY"]
    else:
        with pytest.raises((ExecutionQuarantineError, ConnectionError)):
            await engine.clear_execution_incidents()
    with sessions() as db:
        assert db.scalar(
            select(ExecutionIncident).where(ExecutionIncident.user_id == 7)
        ).status == ("contained" if unsafe == "safe" else "active")
        assert (
            db.scalar(select(ExecutionIncident).where(ExecutionIncident.user_id == 8)).status
            == "active"
        )
        assert db.scalar(select(EngineState)).status == "paused"
    db_engine.dispose()


def test_oco_top_level_take_profit_and_child_stop_share_one_reservation():
    orders = [
        {
            "id": "take",
            "symbol": "SPY",
            "side": "sell",
            "status": "new",
            "order_class": "oco",
            "qty": "12",
            "filled_qty": "0",
            "legs": [
                {
                    "id": "stop",
                    "symbol": "SPY",
                    "side": "sell",
                    "status": "new",
                    "order_class": "oco",
                    "qty": "12",
                    "filled_qty": "0",
                }
            ],
        }
    ]
    assert TradingEngine._reserved_sell_qty(orders, "SPY") == 12
    orders.append(
        {"id": "independent", "symbol": "SPY", "side": "sell", "status": "new", "qty": "2"}
    )
    assert TradingEngine._reserved_sell_qty(orders, "SPY") == 14


def test_reserved_cover_qty_parity_with_held_legs_exclusion_and_no_oco_capping():
    parent = {
        "id": "short-entry",
        "symbol": "SPY",
        "side": "sell",
        "status": "partially_filled",
        "order_class": "bracket",
        "qty": "20",
        "filled_qty": "12",
        "legs": [
            {"id": "take", "symbol": "SPY", "side": "buy", "status": "held", "qty": "20"},
            {"id": "stop", "symbol": "SPY", "side": "buy", "status": "held", "qty": "20"},
        ],
    }
    assert TradingEngine._reserved_cover_qty([parent], "SPY") == 0
    parent["status"] = "filled"
    parent["filled_qty"] = "20"
    for leg in parent["legs"]:
        leg["status"] = "new"
    assert TradingEngine._reserved_cover_qty([parent], "SPY") == 20
    # Unidentified held buy-to-cover orders remain conservatively reserved.
    assert TradingEngine._reserved_cover_qty([parent["legs"][0] | {"status": "held"}], "SPY") == 20
    # exclude_client_order_id omits the matching order.
    excluded = {
        "id": "cover-1",
        "client_order_id": "cid-1",
        "symbol": "SPY",
        "side": "buy",
        "status": "new",
        "qty": "5",
    }
    kept = {
        "id": "cover-2",
        "client_order_id": "cid-2",
        "symbol": "SPY",
        "side": "buy",
        "status": "new",
        "qty": "3",
    }
    assert (
        TradingEngine._reserved_cover_qty([excluded, kept], "SPY", exclude_client_order_id="cid-1")
        == 3
    )
    # OCO sibling group_filled capping remains disabled for cover reservations.
    sibling_legs = [
        {
            "id": "take",
            "parent_order_id": "p1",
            "symbol": "SPY",
            "side": "buy",
            "status": "partially_filled",
            "qty": "10",
            "filled_qty": "4",
        },
        {
            "id": "stop",
            "parent_order_id": "p1",
            "symbol": "SPY",
            "side": "buy",
            "status": "new",
            "qty": "10",
            "filled_qty": "0",
        },
    ]
    assert TradingEngine._reserved_cover_qty(sibling_legs, "SPY") == 10


@pytest.mark.asyncio
async def test_bracket_leg_stream_without_parent_id_preserves_strategy_ownership(
    tmp_path, monkeypatch
):
    db_engine = create_engine(f"sqlite:///{tmp_path / 'leg-stream.db'}")
    Base.metadata.create_all(db_engine)
    sessions = sessionmaker(bind=db_engine, expire_on_commit=False)
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)
    with sessions() as db:
        db.add(EngineState(user_id=7, status="running"))
        db.add(StrategyPosition(user_id=7, strategy_id="s", symbol="SPY", qty=2))
        db.add(
            OrderRecord(
                id="parent",
                user_id=7,
                strategy_id="s",
                signal_id="signal",
                client_order_id="qp-buy-test",
                symbol="SPY",
                side="buy",
                order_type="market",
                qty=2,
                filled_qty=2,
                status="filled",
                raw={"id": "parent", "legs": [{"id": "child"}]},
            )
        )
        db.commit()
    engine = TradingEngine(Settings(_env_file=None), FakeAlpaca(), user_id=7)
    await engine.handle_trade_update(
        {
            "event": "fill",
            "order": {
                "id": "child",
                "client_order_id": "broker-generated",
                "symbol": "SPY",
                "side": "sell",
                "qty": "2",
                "filled_qty": "2",
                "status": "filled",
                "type": "limit",
                "order_class": "bracket",
            },
        }
    )
    with sessions() as db:
        child = db.get(OrderRecord, "child")
        assert child.strategy_id == "s"
        assert db.scalar(select(StrategyPosition)).qty == 0
        assert db.scalar(select(EngineState)).status == "running"
        assert db.scalar(select(ExecutionIncident)) is None
    db_engine.dispose()


@pytest.mark.asyncio
async def test_prefixed_external_sell_and_manual_bracket_fills_require_verification(
    tmp_path, monkeypatch
):
    database_engine = create_engine(f"sqlite:///{tmp_path / 'external-sale.db'}")
    Base.metadata.create_all(database_engine)
    sessions = sessionmaker(bind=database_engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)
    with sessions() as db:
        db.add(EngineState(user_id=1, status="running"))
        db.commit()
    engine = TradingEngine(Settings(_env_file=None), FakeAlpaca())
    for code, client, kind in [
        ("AAA", "qp-sweep-sell-unrelated", "simple"),
        ("BBB", "manual", "bracket"),
    ]:
        await engine.handle_trade_update(
            {
                "event": "fill",
                "order": {
                    "id": code,
                    "client_order_id": client,
                    "symbol": code,
                    "side": "sell",
                    "qty": 1,
                    "filled_qty": 1,
                    "order_class": kind,
                    "status": "filled",
                },
            }
        )
    assert set(engine._active_incident_symbols()) == {"AAA", "BBB"}
    with sessions() as db:
        assert db.scalar(select(EngineState.status)) == "paused"
    database_engine.dispose()


@pytest.mark.asyncio
async def test_leg_arrives_before_parent_is_bound_by_exact_leg_id(tmp_path, monkeypatch):
    db_engine = create_engine(f"sqlite:///{tmp_path / 'early-leg.db'}")
    Base.metadata.create_all(db_engine)
    sessions = sessionmaker(bind=db_engine, expire_on_commit=False)
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)
    client = FakeAlpaca()
    engine = TradingEngine(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")), client, user_id=7
    )
    leg = {
        "id": "early-child",
        "client_order_id": "broker-random",
        "symbol": "SPY",
        "side": "sell",
        "qty": "1",
        "filled_qty": "0",
        "status": "new",
        "order_class": "bracket",
        "type": "limit",
    }
    await engine.handle_trade_update({"event": "new", "order": leg})
    with sessions() as db:
        orphan = db.get(OrderRecord, "early-child")
        assert orphan.strategy_id is None
        parent = OrderRecord(
            id="parent",
            user_id=7,
            client_order_id="qp-entry",
            strategy_id="own",
            signal_id="buy",
            symbol="SPY",
            side="buy",
            order_type="market",
            qty=1,
            filled_qty=0,
            status="filled",
            raw={"legs": [leg]},
        )
        db.add(parent)
        db.flush()
        engine._apply_fill_delta(db, parent, {"filled_qty": "1"})
        engine._register_order_legs(db, parent, {"legs": [leg]})
        db.commit()
        assert orphan.strategy_id == "own" and orphan.signal_id == "buy"
    await engine.handle_trade_update(
        {"event": "fill", "order": {**leg, "filled_qty": "1", "status": "filled"}}
    )
    assert engine._owned_qty("own", "SPY") == 0
    with sessions() as db:
        assert db.scalar(select(ExecutionIncident)) is None
    db_engine.dispose()


@pytest.mark.asyncio
async def test_cancel_ack_with_order_still_open_defers_exit_without_quarantine(
    tmp_path, monkeypatch
):
    db_engine = create_engine(f"sqlite:///{tmp_path / 'cancel-ack.db'}")
    Base.metadata.create_all(db_engine)
    sessions = sessionmaker(bind=db_engine, expire_on_commit=False)
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)
    client = SafetyAlpaca()
    client.cancel_order = lambda oid: None  # Acknowledged, not yet terminal.
    engine = TradingEngine(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")), client, user_id=7
    )
    with sessions() as db:
        db.add(
            OrderRecord(
                id="qp-trailing",
                user_id=7,
                client_order_id="qp-t-safety",
                strategy_id="own",
                symbol="SPY",
                side="sell",
                order_type="trailing_stop",
                qty=4,
                filled_qty=0,
                status="new",
            )
        )
        db.commit()
    with pytest.raises(engine_module.StrategyOrderCancellationError):
        await engine._cancel_strategy_symbol_orders("own", "SPY", client.get_open_orders_fresh())
    with sessions() as db:
        assert db.scalar(select(ExecutionIncident)) is None
    db_engine.dispose()


@pytest.mark.asyncio
async def test_existing_manual_bracket_leg_is_not_inserted_again(tmp_path, monkeypatch):
    db_engine = create_engine(f"sqlite:///{tmp_path / 'manual-parent.db'}")
    Base.metadata.create_all(db_engine)
    sessions = sessionmaker(bind=db_engine, expire_on_commit=False)
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)
    client = SafetyAlpaca()
    child = {
        "id": "manual-child",
        "parent_order_id": "manual-parent",
        "client_order_id": "random-child",
        "symbol": "SPY",
        "side": "sell",
        "type": "stop",
        "qty": 1,
        "filled_qty": 0,
        "status": "held",
        "order_class": "bracket",
    }
    parent = {
        "id": "manual-parent",
        "client_order_id": "random-parent",
        "symbol": "SPY",
        "side": "buy",
        "type": "market",
        "qty": 1,
        "filled_qty": 1,
        "status": "filled",
    }
    client.all_orders = [child, parent]
    client.open_orders = [child]
    with sessions() as db:
        for order in [parent, child]:
            db.add(
                OrderRecord(
                    id=order["id"],
                    user_id=7,
                    client_order_id=order["client_order_id"],
                    symbol="SPY",
                    side=order["side"],
                    order_type=order["type"],
                    qty=1,
                    filled_qty=order["filled_qty"],
                    status=order["status"],
                    raw=order,
                )
            )
        db.commit()
    engine = TradingEngine(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")), client, user_id=7
    )
    await engine.handle_trade_update({"event": "update", "order": child})
    await engine.reconcile_orders()
    with sessions() as db:
        assert len(db.scalars(select(OrderRecord)).all()) == 2
        assert db.get(OrderRecord, "manual-child").strategy_id is None
        assert (
            db.scalar(
                select(engine_module.EventLog).where(
                    engine_module.EventLog.message.like("订单对账失败:%")
                )
            )
            is None
        )
    db_engine.dispose()
