"""Regression and performance tests for batch-preloaded, offloaded order reconciliation."""

from __future__ import annotations

import asyncio
import gc
import time
from datetime import UTC, datetime, timedelta

import pytest
from app.config import Settings
from app.database import Base
from app.models import (
    AuxiliaryIntent,
    EngineState,
    ExecutionIncident,
    OrderRecord,
    Signal,
    Strategy,
    StrategyPosition,
)
from app.services import engine as engine_module
from app.services import order_state
from app.services.engine import TradingEngine
from sqlalchemy import create_engine, event, select
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import sessionmaker


class BenchmarkBroker:
    configured = True
    paper = True
    base_url = "https://paper-api.alpaca.markets"

    def __init__(
        self,
        orders: list[dict],
        open_orders: list[dict] | None = None,
        positions: list[dict] | None = None,
    ):
        self.orders = orders
        self.open_orders = open_orders or []
        self.positions = positions or []

    def get_orders(self, status: str = "all") -> list[dict]:
        return self.orders if status == "all" else self.open_orders

    def get_open_orders_fresh(self) -> list[dict]:
        return self.open_orders

    def get_positions_fresh(self) -> list[dict]:
        return self.positions

    def cancel_order(self, order_id: str) -> None:
        pass


def _seed_reconciliation_dataset(
    sessions,
    *,
    user_id: int,
    account_scope: str,
    historical_rows: int,
    bracket_orders: int = 200,
    single_orders: int = 250,
    external_orders: int = 50,
) -> list[dict]:
    """Seed historical rows and build a 500-order broker snapshot (900 flattened orders)."""
    symbols = ["AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "TSLA", "SPY", "QQQ", "AMD"]
    now = datetime.now(UTC)
    ts = (now - timedelta(hours=2)).isoformat()
    broker_orders: list[dict] = []

    with sessions() as db:
        db.add(EngineState(user_id=user_id, status="running"))
        db.add(
            Strategy(
                id="strat-1",
                owner_user_id=user_id,
                name="Bench Strategy",
                definition={"order": {}},
            )
        )

        db_records: list[OrderRecord] = []
        db_signals: list[Signal] = []

        # 1. Bracket orders (each has 2 nested legs -> 3 flattened dicts per broker order)
        for i in range(bracket_orders):
            sym = symbols[i % len(symbols)]
            pid = f"brk-{i}"
            sig_id = f"sig-brk-{i}"
            db_signals.append(
                Signal(
                    id=sig_id,
                    user_id=user_id,
                    unique_key=f"uniq-{sig_id}",
                    strategy_id="strat-1",
                    symbol=sym,
                    bar_timestamp=now - timedelta(hours=2),
                    action="buy",
                    price=100.0,
                    status="submitted",
                    payload={"client_order_id": f"qp-entry-{pid}"},
                )
            )
            leg1_id = f"brk-{i}-tp"
            leg2_id = f"brk-{i}-sl"
            leg1 = {
                "id": leg1_id,
                "client_order_id": f"leg-{leg1_id}",
                "symbol": sym,
                "side": "sell",
                "type": "limit",
                "qty": "1",
                "filled_qty": "0",
                "status": "canceled",
                "updated_at": ts,
            }
            leg2 = {
                "id": leg2_id,
                "client_order_id": f"leg-{leg2_id}",
                "symbol": sym,
                "side": "sell",
                "type": "stop",
                "qty": "1",
                "filled_qty": "0",
                "status": "canceled",
                "updated_at": ts,
            }
            parent_order = {
                "id": pid,
                "client_order_id": f"qp-entry-{pid}",
                "symbol": sym,
                "side": "buy",
                "type": "market",
                "qty": "1",
                "filled_qty": "1",
                "filled_avg_price": "100.0",
                "status": "filled",
                "updated_at": ts,
                "legs": [leg1, leg2],
            }
            broker_orders.append(parent_order)

            db_records.append(
                OrderRecord(
                    id=pid,
                    user_id=user_id,
                    client_order_id=f"qp-entry-{pid}",
                    strategy_id="strat-1",
                    signal_id=sig_id,
                    purpose="entry",
                    account_scope=account_scope,
                    symbol=sym,
                    side="buy",
                    order_type="market",
                    qty=1.0,
                    status="filled",
                    filled_qty=1.0,
                    raw=parent_order,
                )
            )
            for leg in (leg1, leg2):
                db_records.append(
                    OrderRecord(
                        id=leg["id"],
                        user_id=user_id,
                        client_order_id=leg["client_order_id"],
                        strategy_id="strat-1",
                        parent_order_id=pid,
                        purpose="protective",
                        account_scope=account_scope,
                        symbol=sym,
                        side="sell",
                        order_type=leg["type"],
                        qty=1.0,
                        status="canceled",
                        filled_qty=0.0,
                        raw={**leg, "parent_order_id": pid},
                    )
                )

        # 2. Single strategy orders
        for i in range(single_orders):
            sym = symbols[i % len(symbols)]
            oid = f"sng-{i}"
            sig_id = f"sig-sng-{i}"
            db_signals.append(
                Signal(
                    id=sig_id,
                    user_id=user_id,
                    unique_key=f"uniq-{sig_id}",
                    strategy_id="strat-1",
                    symbol=sym,
                    bar_timestamp=now - timedelta(hours=2),
                    action="buy",
                    price=100.0,
                    status="submitted",
                    payload={"client_order_id": f"qp-single-{oid}"},
                )
            )
            order = {
                "id": oid,
                "client_order_id": f"qp-single-{oid}",
                "symbol": sym,
                "side": "buy",
                "type": "market",
                "qty": "1",
                "filled_qty": "1",
                "filled_avg_price": "100.0",
                "status": "filled",
                "updated_at": ts,
            }
            broker_orders.append(order)
            db_records.append(
                OrderRecord(
                    id=oid,
                    user_id=user_id,
                    client_order_id=order["client_order_id"],
                    strategy_id="strat-1",
                    signal_id=sig_id,
                    purpose="entry",
                    account_scope=account_scope,
                    symbol=sym,
                    side="buy",
                    order_type="market",
                    qty=1.0,
                    status="filled",
                    filled_qty=1.0,
                    raw=order,
                )
            )

        # 3. External orders (strategy_id=None)
        for i in range(external_orders):
            sym = symbols[i % len(symbols)]
            oid = f"ext-{i}"
            order = {
                "id": oid,
                "client_order_id": f"manual-{oid}",
                "symbol": sym,
                "side": "buy",
                "type": "market",
                "qty": "1",
                "filled_qty": "1",
                "filled_avg_price": "100.0",
                "status": "filled",
                "updated_at": ts,
            }
            broker_orders.append(order)
            db_records.append(
                OrderRecord(
                    id=oid,
                    user_id=user_id,
                    client_order_id=order["client_order_id"],
                    strategy_id=None,
                    purpose=None,
                    account_scope=account_scope,
                    symbol=sym,
                    side="buy",
                    order_type="market",
                    qty=1.0,
                    status="filled",
                    filled_qty=1.0,
                    raw=order,
                )
            )

        # 4. Additional historical rows outside the 500-order broker window
        existing_count = len(db_records)
        extra_needed = max(0, historical_rows - existing_count)
        for i in range(extra_needed):
            sym = symbols[i % len(symbols)]
            oid = f"hist-{i}"
            sig_id = f"sig-hist-{i}"
            has_submitted_trail = i % 10 == 0
            sig_payload: dict[str, object] = {"client_order_id": f"qp-hist-{oid}"}
            if has_submitted_trail:
                sig_payload["trailing_stop"] = {"mode": "percent", "value": 5.0}
                sig_payload["trailing_stop_intent"] = {
                    "status": "submitted",
                    "client_order_id": f"qp-trail-{oid}",
                    "order_id": f"trail-{oid}",
                }
            db_signals.append(
                Signal(
                    id=sig_id,
                    user_id=user_id,
                    unique_key=f"uniq-{sig_id}",
                    strategy_id="strat-1",
                    symbol=sym,
                    bar_timestamp=now - timedelta(hours=3, minutes=i),
                    action="buy",
                    price=100.0,
                    status="submitted",
                    payload=sig_payload,
                )
            )
            db_records.append(
                OrderRecord(
                    id=oid,
                    user_id=user_id,
                    client_order_id=f"qp-hist-{oid}",
                    strategy_id="strat-1",
                    signal_id=sig_id,
                    purpose="entry",
                    account_scope=account_scope,
                    symbol=sym,
                    side="buy",
                    order_type="market",
                    qty=1.0,
                    status="filled",
                    filled_qty=1.0,
                    raw={"id": oid, "symbol": sym, "status": "filled", "padding": "x" * 200},
                )
            )
            if has_submitted_trail:
                db_records.append(
                    OrderRecord(
                        id=f"trail-{oid}",
                        user_id=user_id,
                        client_order_id=f"qp-trail-{oid}",
                        strategy_id="strat-1",
                        signal_id=sig_id,
                        purpose="protective",
                        account_scope=account_scope,
                        symbol=sym,
                        side="sell",
                        order_type="trailing_stop",
                        qty=1.0,
                        status="filled",
                        filled_qty=1.0,
                        raw={"id": f"trail-{oid}", "symbol": sym, "status": "filled"},
                    )
                )

        db.bulk_save_objects(db_signals)
        db.bulk_save_objects(db_records)
        db.commit()

    return broker_orders


def _setup_engine(tmp_path, monkeypatch, db_name: str, broker: BenchmarkBroker, user_id: int = 11):
    db_engine = create_engine(f"sqlite:///{tmp_path / db_name}")
    Base.metadata.create_all(db_engine)
    sessions = sessionmaker(bind=db_engine, expire_on_commit=False)
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)

    async def no_broadcast(*args, **kwargs):
        pass

    monkeypatch.setattr(engine_module.websocket_manager, "broadcast", no_broadcast)
    engine = TradingEngine(Settings(_env_file=None), broker, user_id=user_id)
    return engine, db_engine, sessions


@pytest.mark.asyncio
async def test_reconcile_orders_query_count_stays_bounded(tmp_path, monkeypatch):
    """500-order snapshot (900 flattened, 50 external) must stay under 30 SQL statements and scale O(1)."""
    counts: list[int] = []
    for label, historical_rows, external_count in [
        ("1k_rows", 1000, 50),
        ("5k_rows", 5000, 100),
    ]:
        broker = BenchmarkBroker([])
        engine, db_engine, sessions = _setup_engine(tmp_path, monkeypatch, f"{label}.db", broker)
        try:
            broker.orders = _seed_reconciliation_dataset(
                sessions,
                user_id=11,
                account_scope=order_state.account_scope(broker),
                historical_rows=historical_rows,
                bracket_orders=200,
                single_orders=250 if external_count == 50 else 200,
                external_orders=external_count,
            )
            assert (
                len(TradingEngine._flatten_orders(broker.orders)) == 900
                if external_count == 50
                else 900
            )

            statements: list[str] = []

            def _count_sql(
                conn, cursor, statement, parameters, context, executemany, _stmts=statements
            ):
                _stmts.append(statement)

            event.listen(db_engine, "before_cursor_execute", _count_sql)
            try:
                await engine.reconcile_orders()
            finally:
                event.remove(db_engine, "before_cursor_execute", _count_sql)

            counts.append(len(statements))
            assert len(statements) < 30, (
                f"Expected <30 SQL statements for {label}, got {len(statements)}:\n"
                + "\n".join(statements[:40])
            )
        finally:
            db_engine.dispose()

    # Scaling historical rows (1k -> 5k) and external orders (50 -> 100) must not grow query count.
    assert abs(counts[1] - counts[0]) <= 2, f"Query count grew with scale: {counts}"


@pytest.mark.asyncio
async def test_ensure_trailing_intents_hydrates_zero_signals_and_constant_queries(
    tmp_path, monkeypatch
):
    """With zero active trailing stops, trailing reconciliation hydrates 0 Signals in O(1) SQL."""
    query_counts: list[int] = []
    for label, historical_rows in [("small", 100), ("large", 1000)]:
        broker = BenchmarkBroker([])
        engine, db_engine, sessions = _setup_engine(
            tmp_path, monkeypatch, f"trailing_{label}.db", broker
        )
        try:
            _seed_reconciliation_dataset(
                sessions,
                user_id=11,
                account_scope=order_state.account_scope(broker),
                historical_rows=historical_rows,
                bracket_orders=10,
                single_orders=10,
                external_orders=5,
            )

            statements: list[str] = []
            hydrated_signals: list[str] = []

            def _count_sql(
                conn, cursor, statement, parameters, context, executemany, _stmts=statements
            ):
                _stmts.append(statement)

            def _on_signal_load(target, context, _loaded=hydrated_signals):
                _loaded.append(target.id)

            event.listen(db_engine, "before_cursor_execute", _count_sql)
            event.listen(Signal, "load", _on_signal_load)
            try:
                await engine._ensure_trailing_intents_for_filled_entries()
            finally:
                event.remove(db_engine, "before_cursor_execute", _count_sql)
                event.remove(Signal, "load", _on_signal_load)

            assert hydrated_signals == [], (
                f"Expected 0 hydrated Signal ORM objects for {label}, got {len(hydrated_signals)}"
            )
            assert len(statements) == 2, (
                f"Expected exactly 2 SQL queries for {label}, got {len(statements)}:\n"
                + "\n".join(statements)
            )
            query_counts.append(len(statements))
        finally:
            db_engine.dispose()

    assert query_counts[0] == query_counts[1] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("historical_rows", [1000, 5000, 10000])
async def test_reconcile_orders_does_not_block_event_loop(tmp_path, monkeypatch, historical_rows):
    """Concurrent 10 ms asyncio ticker must observe <50 ms max event-loop stall during reconcile_orders."""
    broker = BenchmarkBroker([])
    engine, db_engine, sessions = _setup_engine(
        tmp_path, monkeypatch, f"stall_{historical_rows}.db", broker
    )
    try:
        broker.orders = _seed_reconciliation_dataset(
            sessions,
            user_id=11,
            account_scope=order_state.account_scope(broker),
            historical_rows=historical_rows,
            bracket_orders=200,
            single_orders=250,
            external_orders=50,
        )
        # Clear temporary ORM objects created during fixture seeding so Gen-2 GC
        # does not fire mid-measurement.
        gc.collect()

        max_stall_ms = 0.0
        stop = False

        async def ticker() -> None:
            nonlocal max_stall_ms
            last = time.perf_counter()
            while not stop:
                await asyncio.sleep(0.01)
                now = time.perf_counter()
                stall_ms = max(0.0, (now - last - 0.01) * 1000.0)
                if stall_ms > max_stall_ms:
                    max_stall_ms = stall_ms
                last = now

        ticker_task = asyncio.create_task(ticker())
        try:
            await asyncio.sleep(0.02)
            await engine.reconcile_orders()
        finally:
            stop = True
            await ticker_task

        assert max_stall_ms < 50.0, (
            f"Event loop stalled for {max_stall_ms:.1f} ms at {historical_rows} historical rows"
        )
    finally:
        db_engine.dispose()


@pytest.mark.asyncio
async def test_historical_leg_recovery_auxiliary_dirty_check_and_external_sell_quarantine(
    tmp_path, monkeypatch
):
    """Verify historical leg parent recovery, AuxiliaryIntent dirty-skip, and external sell quarantine."""
    now = datetime.now(UTC)
    recent_ts = now.isoformat()
    broker = BenchmarkBroker([])
    engine, db_engine, sessions = _setup_engine(tmp_path, monkeypatch, "correctness.db", broker)
    scope = order_state.account_scope(broker)

    try:
        with sessions() as db:
            db.add(EngineState(user_id=11, status="running"))
            db.add(Strategy(id="s1", owner_user_id=11, name="S1", definition={"order": {}}))
            db.add(StrategyPosition(user_id=11, strategy_id="s1", symbol="AAPL", qty=5.0))

            # Historical parent outside the broker snapshot, with nested leg "hist-leg-1"
            db.add(
                OrderRecord(
                    id="hist-parent-1",
                    user_id=11,
                    client_order_id="qp-hist-parent-1",
                    strategy_id="s1",
                    purpose="entry",
                    account_scope=scope,
                    symbol="AAPL",
                    side="buy",
                    order_type="market",
                    qty=5.0,
                    status="filled",
                    filled_qty=5.0,
                    raw={"id": "hist-parent-1", "symbol": "AAPL", "legs": [{"id": "hist-leg-1"}]},
                )
            )

            # Existing protective order with matching AuxiliaryIntent (status already "new")
            db.add(
                OrderRecord(
                    id="aux-ord-1",
                    user_id=11,
                    client_order_id="qp-aux-1",
                    strategy_id="s1",
                    purpose="protective",
                    account_scope=scope,
                    symbol="MSFT",
                    side="sell",
                    order_type="stop",
                    qty=2.0,
                    status="new",
                    filled_qty=0.0,
                    raw={"id": "aux-ord-1", "status": "new"},
                )
            )
            db.add(
                AuxiliaryIntent(
                    client_order_id="qp-aux-1",
                    user_id=11,
                    account_scope=scope,
                    strategy_id="s1",
                    symbol="MSFT",
                    purpose="protective",
                    qty=2.0,
                    order_id="aux-ord-1",
                    status="new",
                )
            )

            # Pending signal to be recovered along with its bracket leg in the same cycle
            db.add(
                Signal(
                    id="sig-pending-1",
                    user_id=11,
                    unique_key="k-pending-1",
                    strategy_id="s1",
                    symbol="NVDA",
                    bar_timestamp=now,
                    action="buy",
                    price=120.0,
                    status="pending_reconciliation",
                    payload={"client_order_id": "qp-pending-1", "qty": 3},
                )
            )
            db.commit()

        # Verify _apply_fill_delta does not dirty AuxiliaryIntent when status is unchanged
        with sessions() as db:
            rec = db.get(OrderRecord, "aux-ord-1")
            intent = db.get(AuxiliaryIntent, "qp-aux-1")
            engine._apply_fill_delta(
                db,
                rec,
                {"id": "aux-ord-1", "status": "new", "filled_qty": "0"},
                intents_by_client_id={"qp-aux-1": intent},
            )
            assert not sa_inspect(intent).modified
            # When status changes, it updates
            rec.status = "canceled"
            engine._apply_fill_delta(
                db,
                rec,
                {"id": "aux-ord-1", "status": "canceled", "filled_qty": "0"},
                intents_by_client_id={"qp-aux-1": intent},
            )
            assert intent.status == "canceled"
            assert sa_inspect(intent).modified
            db.rollback()

        broker.orders = [
            # Standalone historical leg whose parent is NOT in broker.orders
            {
                "id": "hist-leg-1",
                "client_order_id": "leg-hist-leg-1",
                "symbol": "AAPL",
                "side": "sell",
                "type": "limit",
                "qty": "5",
                "filled_qty": "2",
                "status": "partially_filled",
                "updated_at": recent_ts,
            },
            # Auxiliary order whose status changed to canceled
            {
                "id": "aux-ord-1",
                "client_order_id": "qp-aux-1",
                "symbol": "MSFT",
                "side": "sell",
                "type": "stop",
                "qty": "2",
                "filled_qty": "0",
                "status": "canceled",
                "updated_at": recent_ts,
            },
            # Pending signal parent + nested leg arriving together
            {
                "id": "nvda-parent-1",
                "client_order_id": "qp-pending-1",
                "symbol": "NVDA",
                "side": "buy",
                "type": "market",
                "qty": "3",
                "filled_qty": "3",
                "status": "filled",
                "updated_at": recent_ts,
                "legs": [
                    {
                        "id": "nvda-leg-1",
                        "client_order_id": "leg-nvda-leg-1",
                        "symbol": "NVDA",
                        "side": "sell",
                        "type": "stop",
                        "qty": "3",
                        "filled_qty": "0",
                        "status": "new",
                        "updated_at": recent_ts,
                    }
                ],
            },
            # New external sell fill -> must trigger quarantine
            {
                "id": "manual-sell-1",
                "client_order_id": "manual-sell-client-1",
                "symbol": "TSLA",
                "side": "sell",
                "type": "market",
                "qty": "1",
                "filled_qty": "1",
                "filled_at": recent_ts,
                "status": "filled",
                "updated_at": recent_ts,
            },
        ]
        broker.positions = [
            {"symbol": "AAPL", "qty": "3"},
            {"symbol": "NVDA", "qty": "3"},
        ]

        await engine.reconcile_orders()

        with sessions() as db:
            # 1. Historical leg linked to hist-parent-1 and decremented AAPL position 5 -> 3
            leg = db.get(OrderRecord, "hist-leg-1")
            assert leg is not None
            assert leg.strategy_id == "s1"
            assert leg.parent_order_id == "hist-parent-1"
            aapl_pos = db.scalar(
                select(StrategyPosition).where(
                    StrategyPosition.user_id == 11,
                    StrategyPosition.strategy_id == "s1",
                    StrategyPosition.symbol == "AAPL",
                )
            )
            assert aapl_pos.qty == pytest.approx(3.0)

            # 2. AuxiliaryIntent status updated to canceled
            intent = db.get(AuxiliaryIntent, "qp-aux-1")
            assert intent.status == "canceled"

            # 3. Pending signal recovered and nested leg registered under s1
            nvda_parent = db.get(OrderRecord, "nvda-parent-1")
            nvda_leg = db.get(OrderRecord, "nvda-leg-1")
            assert nvda_parent is not None and nvda_parent.strategy_id == "s1"
            assert nvda_leg is not None and nvda_leg.strategy_id == "s1"
            assert nvda_leg.parent_order_id == "nvda-parent-1"

            # 4. External sell fill quarantined TSLA
            incident = db.scalar(
                select(ExecutionIncident).where(
                    ExecutionIncident.user_id == 11,
                    ExecutionIncident.symbol == "TSLA",
                )
            )
            assert incident is not None
            assert incident.status in {"active", "contained"}
            assert incident.trigger_order_id == "manual-sell-1"
    finally:
        db_engine.dispose()
