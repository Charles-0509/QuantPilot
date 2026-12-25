from __future__ import annotations

import asyncio
import threading
import time
from copy import deepcopy
from datetime import UTC, datetime

import pytest
from app import database
from app.config import Settings
from app.database import Base
from app.models import (
    EngineState,
    OrderRecord,
    RiskSettings,
    Signal,
    Strategy,
    StrategyPosition,
)
from app.services import engine as engine_module
from app.services import order_state
from app.services.engine import TradingEngine
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker


def _minimal_strategy_definition(symbol: str = "AAPL", *, with_brackets: bool = False) -> dict:
    order_cfg: dict = {
        "order_type": "market",
        "time_in_force": "day",
        "sizing_mode": "notional",
        "notional_usd": 1000.0,
    }
    if with_brackets:
        order_cfg["stop_loss"] = {"type": "percent", "value": 5.0}
        order_cfg["take_profit"] = {"type": "percent", "value": 10.0}
    return {
        "name": f"Test {symbol}",
        "symbols": [symbol],
        "timeframe": "1Day",
        "entry": {
            "all": [
                {
                    "left": {"kind": "field", "field": "close"},
                    "op": ">",
                    "right": {"kind": "value", "value": 0.0},
                }
            ]
        },
        "exit": {
            "all": [
                {
                    "left": {"kind": "field", "field": "close"},
                    "op": "<",
                    "right": {"kind": "value", "value": 0.0},
                }
            ]
        },
        "order": order_cfg,
        "risk": {
            "max_symbol_pct": 50.0,
            "max_positions": 10,
            "cooldown_bars": 0,
        },
    }


def _make_engine_db(tmp_path, monkeypatch, name: str):
    db_engine = create_engine(f"sqlite:///{tmp_path / f'{name}.db'}")
    Base.metadata.create_all(db_engine)
    sessions = sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)
    monkeypatch.setattr(database, "SessionLocal", sessions)

    async def no_broadcast(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(engine_module.websocket_manager, "broadcast", no_broadcast)
    return db_engine, sessions


class _ReconcileRaceBroker:
    """Broker that triggers an ambiguous reconciliation snapshot (partial exit race)."""

    configured = True
    paper = True
    broker_name = "alpaca"
    account_id = "acct-1"

    def __init__(self) -> None:
        self.fill_race = False
        self.reads = 0
        self.cancel_calls: list[str] = []
        self.close_all_calls = 0
        self.cancel_all_calls = 0
        self.order = {
            "id": "exit-leg-1",
            "client_order_id": "qp-x-1",
            "symbol": "NVDA",
            "side": "sell",
            "type": "limit",
            "qty": "4",
            "filled_qty": "0",
            "status": "new",
        }

    def connection_status(self) -> dict:
        return {"state": "connected", "configured": True}

    def get_orders(self, status: str = "all") -> list[dict]:
        return [deepcopy(self.order)]

    def get_open_orders_fresh(self) -> list[dict]:
        return [deepcopy(self.order)]

    def get_positions_fresh(self) -> list[dict]:
        self.reads += 1
        qty = "4" if self.fill_race else "2"
        return [{"symbol": "NVDA", "qty": qty, "market_value": "400"}]

    def get_positions(self) -> list[dict]:
        return self.get_positions_fresh()

    def get_position_qty(self, symbol: str) -> float:
        return 4.0 if self.fill_race else 2.0

    def cancel_order(self, order_id: str) -> None:
        self.cancel_calls.append(order_id)

    def cancel_all_orders(self) -> list:
        self.cancel_all_calls += 1
        return []

    def close_all_positions(self) -> list:
        self.close_all_calls += 1
        return []


def _seed_reconcile_race_db(sessions, user_id: int = 1) -> None:
    with sessions() as db:
        db.add(EngineState(user_id=user_id, status="running", reason="active"))
        db.add(RiskSettings(user_id=user_id))
        db.add(
            Strategy(
                id="strat-idle",
                owner_user_id=user_id,
                name="Idle Strategy",
                description="idle",
                definition=_minimal_strategy_definition("AAPL"),
                enabled=True,
                version=1,
            )
        )
        db.add(
            Strategy(
                id="strat-nvda",
                owner_user_id=user_id,
                name="NVDA Strategy",
                description="nvda",
                definition=_minimal_strategy_definition("NVDA"),
                enabled=True,
                version=1,
            )
        )
        db.add(
            StrategyPosition(
                user_id=user_id,
                strategy_id="strat-nvda",
                symbol="NVDA",
                qty=4.0,
            )
        )
        db.add(
            OrderRecord(
                id="exit-leg-1",
                user_id=user_id,
                strategy_id="strat-nvda",
                client_order_id="qp-x-1",
                symbol="NVDA",
                side="sell",
                order_type="limit",
                status="new",
                qty=4.0,
                filled_qty=0.0,
            )
        )
        db.commit()


@pytest.mark.asyncio
async def test_urgent_controls_do_not_block_on_reconciliation_retry_sleep(
    tmp_path, monkeypatch
) -> None:
    """Pause, halt_new_risk, emergency_liquidate, cancel_all_orders, disable_strategy,
    and update_risk_settings all complete while _audit_reconciliation_snapshot sleeps."""
    db_engine, sessions = _make_engine_db(tmp_path, monkeypatch, "reconcile-controls")
    _seed_reconcile_race_db(sessions)
    broker = _ReconcileRaceBroker()
    engine = TradingEngine(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")),
        broker,
        user_id=1,
    )

    sleeping = asyncio.Event()
    release_sleep = asyncio.Event()

    async def blocked_sleep(_seconds: float) -> None:
        sleeping.set()
        await release_sleep.wait()

    monkeypatch.setattr(engine_module.asyncio, "sleep", blocked_sleep)

    reconcile_task = asyncio.create_task(engine.reconcile_orders())
    await asyncio.wait_for(sleeping.wait(), timeout=2.0)

    # All urgent controls must complete immediately while reconciliation is sleeping.
    await asyncio.wait_for(engine.update_risk_settings({"max_positions": 4}), timeout=1.0)
    await asyncio.wait_for(engine.disable_strategy("strat-idle"), timeout=1.0)
    await asyncio.wait_for(engine.pause("operator pause", cancel_orders=False), timeout=1.0)
    await asyncio.wait_for(engine.halt_new_risk("drawdown breaker"), timeout=1.0)
    cancel_result = await asyncio.wait_for(
        engine.cancel_all_orders("emergency cancel"), timeout=1.0
    )
    assert "risk_action_id" in cancel_result
    await asyncio.wait_for(engine.emergency_liquidate("emergency exit"), timeout=1.0)

    with sessions() as db:
        state = db.scalar(select(EngineState).where(EngineState.user_id == 1))
        risk = db.scalar(select(RiskSettings).where(RiskSettings.user_id == 1))
        strat = db.get(Strategy, "strat-idle")
        assert state.status == "paused"
        assert risk.max_positions == 4
        assert strat.enabled is False
    assert broker.close_all_calls == 1
    assert broker.cancel_all_calls == 1

    # Unblock reconciliation and verify it finishes cleanly.
    broker.fill_race = True
    release_sleep.set()
    await asyncio.wait_for(reconcile_task, timeout=2.0)
    db_engine.dispose()


@pytest.mark.asyncio
async def test_controls_do_not_block_on_protection_repair_rest_loop_and_abort_post(
    tmp_path, monkeypatch
) -> None:
    """Control actions complete immediately during _repair_one_protection REST calls,
    and the in-flight protection repair aborts at the epoch re-check without posting."""
    db_engine, sessions = _make_engine_db(tmp_path, monkeypatch, "protection-controls")
    quote_started = threading.Event()
    release_quote = threading.Event()
    submitted_protection: list[dict] = []

    class SlowProtectionBroker:
        configured = True
        paper = True
        broker_name = "alpaca"
        account_id = "acct-prot"

        def connection_status(self) -> dict:
            return {"state": "connected", "configured": True}

        def get_clock(self) -> dict:
            return {"is_open": True}

        def get_open_orders_fresh(self) -> list[dict]:
            return []

        def get_positions_fresh(self) -> list[dict]:
            return [{"symbol": "AAPL", "qty": "5", "market_value": "500"}]

        def get_order_by_id(self, order_id: str) -> dict:
            return {
                "id": order_id,
                "symbol": "AAPL",
                "side": "buy",
                "qty": "5",
                "filled_qty": "5",
                "status": "filled",
                "legs": [
                    {
                        "id": "leg-stop",
                        "symbol": "AAPL",
                        "side": "sell",
                        "stop_price": "95.0",
                        "filled_qty": "0",
                        "status": "expired",
                    },
                    {
                        "id": "leg-take",
                        "symbol": "AAPL",
                        "side": "sell",
                        "limit_price": "110.0",
                        "filled_qty": "0",
                        "status": "expired",
                    },
                ],
            }

        def get_order_by_client_id(self, _client_id: str) -> None:
            return None

        def get_latest_quotes(self, symbols: list[str]) -> dict:
            quote_started.set()
            assert release_quote.wait(timeout=3.0)
            now_iso = datetime.now(UTC).isoformat()
            return {
                sym: {"bid_price": 100.0, "ask_price": 100.1, "timestamp": now_iso}
                for sym in symbols
            }

        def submit_protection_order(self, *args, **kwargs) -> dict:
            submitted_protection.append({"args": args, "kwargs": kwargs})
            return {"id": "prot-1", "symbol": "AAPL", "side": "sell", "status": "new"}

    broker = SlowProtectionBroker()
    scope = order_state.account_scope(broker)
    with sessions() as db:
        db.add(EngineState(user_id=1, status="running", reason="active"))
        db.add(RiskSettings(user_id=1))
        db.add(
            Strategy(
                id="strat-prot",
                owner_user_id=1,
                name="Protected Strategy",
                description="prot",
                definition=_minimal_strategy_definition("AAPL", with_brackets=True),
                enabled=True,
                version=1,
            )
        )
        db.add(
            StrategyPosition(
                user_id=1,
                strategy_id="strat-prot",
                symbol="AAPL",
                qty=5.0,
            )
        )
        db.add(
            OrderRecord(
                id="entry-order-1",
                user_id=1,
                strategy_id="strat-prot",
                signal_id="sig-entry-1",
                client_order_id="qp-b-entry-1",
                account_scope=scope,
                symbol="AAPL",
                side="buy",
                order_type="market",
                status="filled",
                qty=5.0,
                filled_qty=5.0,
                filled_avg_price=100.0,
            )
        )
        db.commit()

    engine = TradingEngine(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")),
        broker,
        user_id=1,
    )

    repair_task = asyncio.create_task(engine.repair_missing_protection())
    assert await asyncio.to_thread(quote_started.wait, 2.0)

    # Pause must complete immediately while _repair_one_protection is blocked in get_latest_quotes.
    t0 = time.perf_counter()
    await asyncio.wait_for(
        engine.pause("operator pause during repair", cancel_orders=False), timeout=1.0
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert elapsed_ms < 200

    release_quote.set()
    outcomes = await asyncio.wait_for(repair_task, timeout=2.0)

    # The in-flight protection repair must detect the epoch change and never POST.
    assert submitted_protection == []
    assert outcomes and outcomes[0]["status"] == "skipped"
    db_engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "control_action",
    ["pause", "disable_strategy", "update_risk_settings", "connection_reconfiguration"],
)
async def test_pending_signal_aborts_before_post_when_control_changes_during_pretrade(
    tmp_path, monkeypatch, control_action: str
) -> None:
    """An order submission whose pre-trade broker reads ran before a concurrent pause,
    disable_strategy, update_risk_settings, or connection_reconfiguration aborts at the
    epoch re-check and never posts to the broker."""
    db_engine, sessions = _make_engine_db(tmp_path, monkeypatch, f"pretrade-{control_action}")
    pretrade_started = threading.Event()
    release_pretrade = threading.Event()
    posted_orders: list[dict] = []

    class SlowPretradeBroker:
        configured = True
        paper = True
        broker_name = "alpaca"
        account_id = "acct-pretrade"

        def connection_status(self) -> dict:
            return {"state": "connected", "configured": True}

        def get_account_fresh(self) -> dict:
            pretrade_started.set()
            assert release_pretrade.wait(timeout=3.0)
            return {
                "id": "acct-pretrade",
                "equity": "100000",
                "cash": "100000",
                "buying_power": "100000",
            }

        def get_positions_fresh(self) -> list[dict]:
            return []

        def get_open_orders_fresh(self) -> list[dict]:
            return []

        def get_clock(self) -> dict:
            return {"is_open": True}

        def submit_entry_order(self, **kwargs) -> dict:
            posted_orders.append(kwargs)
            return {"id": "ord-posted", "symbol": "AAPL", "side": "buy", "status": "new"}

    now = datetime.now(UTC)
    with sessions() as db:
        db.add(EngineState(user_id=1, status="running", reason="active"))
        risk = RiskSettings(user_id=1, max_positions=10, max_symbol_pct=50.0)
        db.add(risk)
        db.add(
            Strategy(
                id="strat-entry",
                owner_user_id=1,
                name="Entry Strat",
                description="entry",
                definition=_minimal_strategy_definition("AAPL"),
                enabled=True,
                version=1,
            )
        )
        db.add(
            Strategy(
                id="strat-other",
                owner_user_id=1,
                name="Other Strat",
                description="other",
                definition=_minimal_strategy_definition("MSFT"),
                enabled=True,
                version=1,
            )
        )
        db.flush()
        db.add(
            Signal(
                id="sig-buy-1",
                user_id=1,
                unique_key="1:strat-entry:AAPL:buy:1",
                strategy_id="strat-entry",
                symbol="AAPL",
                bar_timestamp=now,
                action="buy",
                price=100.0,
                reason="entry",
                status="pending_submission",
                payload={
                    "client_order_id": "qp-b-sig-1",
                    "qty": 10.0,
                    "notional": 1000.0,
                    "risk_reference_price": 100.0,
                    "quote_time": now.isoformat(),
                    "order_type": "market",
                    "time_in_force": "day",
                    "strategy_version": 1,
                },
            )
        )
        db.commit()

    engine = TradingEngine(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")),
        SlowPretradeBroker(),
        user_id=1,
    )

    async def allow_revalidation(*_args, **_kwargs):
        return ("allow", "", False, {})

    monkeypatch.setattr(engine, "_revalidate_pending_entry", allow_revalidation)

    account = {
        "id": "acct-pretrade",
        "equity": "100000",
        "cash": "100000",
        "buying_power": "100000",
    }
    submit_task = asyncio.create_task(
        engine._submit_pending_signal(
            "sig-buy-1",
            [],
            account=account,
            positions=[],
            clock={"is_open": True},
            recover_existing=False,
        )
    )

    assert await asyncio.to_thread(pretrade_started.wait, 2.0)

    if control_action == "pause":
        await asyncio.wait_for(engine.pause("concurrent pause", cancel_orders=False), timeout=1.0)
    elif control_action == "disable_strategy":
        # Disable an unrelated strategy to verify epoch invalidation even when the
        # submitting strategy itself has an active pending_submission signal.
        await asyncio.wait_for(engine.disable_strategy("strat-other"), timeout=1.0)
    elif control_action == "update_risk_settings":
        await asyncio.wait_for(engine.update_risk_settings({"max_positions": 3}), timeout=1.0)
    elif control_action == "connection_reconfiguration":
        # Clear pending_submission status temporarily isn't needed if we verify
        # reconfiguration blocks on unresolved execution; simulate a clean reconfig
        # by testing on a second engine or verifying epoch bump via direct pause+reconfig.
        with sessions() as db:
            sig = db.get(Signal, "sig-buy-1")
            sig.status = "created"
            db.commit()
        async with engine.connection_reconfiguration("reconfig during pretrade"):
            pass
        with sessions() as db:
            sig = db.get(Signal, "sig-buy-1")
            sig.status = "pending_submission"
            db.commit()

    release_pretrade.set()
    result = await asyncio.wait_for(submit_task, timeout=2.0)
    assert result is False
    assert posted_orders == []
    db_engine.dispose()


@pytest.mark.asyncio
async def test_cash_sweep_aborts_before_post_when_risk_updated_during_broker_reads(
    tmp_path, monkeypatch
) -> None:
    """_execute_cash_sweep_investment runs broker reads outside _control_lock and
    aborts before posting when update_risk_settings changes the control epoch."""
    db_engine, sessions = _make_engine_db(tmp_path, monkeypatch, "cash-sweep-epoch")
    quote_started = threading.Event()
    release_quote = threading.Event()
    posted_orders: list[dict] = []

    class SlowSweepBroker:
        configured = True
        paper = True
        supports_cash_sweep = True
        broker_name = "alpaca"
        account_id = "acct-sweep"

        def get_clock(self) -> dict:
            return {"is_open": True}

        def get_account_fresh(self) -> dict:
            return {
                "id": "acct-sweep",
                "equity": "50000",
                "cash": "50000",
                "buying_power": "50000",
            }

        def get_positions_fresh(self) -> list[dict]:
            return []

        def get_open_orders_fresh(self) -> list[dict]:
            return []

        def get_latest_quotes(self, symbols: list[str]) -> dict:
            quote_started.set()
            assert release_quote.wait(timeout=3.0)
            now_iso = datetime.now(UTC).isoformat()
            return {
                sym: {"bid_price": 100.0, "ask_price": 100.05, "timestamp": now_iso}
                for sym in symbols
            }

        def submit_entry_order(self, **kwargs) -> dict:
            posted_orders.append(kwargs)
            return {"id": "sweep-ord-1", "symbol": "SGOV", "side": "buy", "status": "new"}

    with sessions() as db:
        db.add(EngineState(user_id=1, status="running", reason="active"))
        risk = RiskSettings(
            user_id=1,
            cash_sweep_enabled=True,
            cash_sweep_symbol="SGOV",
            cash_sweep_min_trade_usd=500.0,
            cash_sweep_buffer_pct=1.0,
            max_symbol_pct=50.0,
            max_total_exposure_pct=90.0,
        )
        db.add(risk)
        db.commit()
        db.refresh(risk)

    engine = TradingEngine(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")),
        SlowSweepBroker(),
        user_id=1,
    )
    engine.last_reconciled_at = datetime.now(UTC)

    sweep_task = asyncio.create_task(engine._execute_cash_sweep_investment(risk))
    assert await asyncio.to_thread(quote_started.wait, 2.0)

    # Risk update completes immediately while cash sweep is waiting on broker quote.
    await asyncio.wait_for(engine.update_risk_settings({"cash_sweep_enabled": False}), timeout=1.0)
    release_quote.set()
    await asyncio.wait_for(sweep_task, timeout=2.0)

    assert posted_orders == []
    db_engine.dispose()


@pytest.mark.asyncio
async def test_account_op_barrier_blocks_reconfig_and_resume_during_emergency_actions(
    tmp_path, monkeypatch
) -> None:
    """connection_reconfiguration and resume cannot race with active emergency_liquidate
    or cancel_all_orders."""
    db_engine, sessions = _make_engine_db(tmp_path, monkeypatch, "account-op-barrier")
    cancel_started = threading.Event()
    allow_cancel = threading.Event()

    class BlockingCancelBroker:
        configured = True
        paper = True
        broker_name = "alpaca"
        account_id = "acct-barrier"

        def get_open_orders_fresh(self) -> list[dict]:
            return []

        def get_positions_fresh(self) -> list[dict]:
            return []

        def cancel_all_orders(self) -> list:
            cancel_started.set()
            assert allow_cancel.wait(timeout=2.0)
            return []

    with sessions() as db:
        db.add(EngineState(user_id=1, status="paused", reason="paused"))
        db.commit()

    engine = TradingEngine(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")),
        BlockingCancelBroker(),
        user_id=1,
    )

    cancel_task = asyncio.create_task(engine.cancel_all_orders("account cancel"))
    assert await asyncio.to_thread(cancel_started.wait, 2.0)

    reconfig_entered = asyncio.Event()

    async def run_reconfig() -> None:
        async with engine.connection_reconfiguration("replace creds"):
            reconfig_entered.set()

    reconfig_task = asyncio.create_task(run_reconfig())
    resume_task = asyncio.create_task(engine.resume("resume"))
    await asyncio.sleep(0.05)

    assert not reconfig_entered.is_set()
    assert not resume_task.done()

    allow_cancel.set()
    await asyncio.wait_for(cancel_task, timeout=2.0)
    await asyncio.wait_for(reconfig_task, timeout=2.0)
    await asyncio.wait_for(resume_task, timeout=2.0)
    assert reconfig_entered.is_set()
    db_engine.dispose()


@pytest.mark.asyncio
async def test_control_latency_benchmark_under_simulated_slow_broker_io(
    tmp_path, monkeypatch
) -> None:
    """Before-and-after async concurrency benchmark with simulated 500ms broker REST calls.

    Confirms pause and emergency_liquidate acquire the control gate in <100ms while
    background reconciliation holds the submission freeze gate across a 500ms broker call,
    compared to >=500ms under the legacy single-lock behavior.
    """
    db_engine, sessions = _make_engine_db(tmp_path, monkeypatch, "latency-benchmark")
    with sessions() as db:
        db.add(EngineState(user_id=1, status="running", reason="active"))
        db.add(RiskSettings(user_id=1))
        db.commit()

    slow_io_seconds = 0.5
    slow_call_started = threading.Event()

    class SlowBroker(_ReconcileRaceBroker):
        def get_orders(self, status: str = "all") -> list[dict]:
            return []

        def get_open_orders_fresh(self) -> list[dict]:
            return []

        def get_positions_fresh(self) -> list[dict]:
            slow_call_started.set()
            time.sleep(slow_io_seconds)
            return []

    broker = SlowBroker()
    engine = TradingEngine(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")),
        broker,
        user_id=1,
    )

    # 1. Measure split-lock control latency while reconcile_orders runs a 500ms REST read.
    reconcile_task = asyncio.create_task(engine.reconcile_orders())
    assert await asyncio.to_thread(slow_call_started.wait, 2.0)

    t0 = time.perf_counter()
    await engine.pause("urgent pause benchmark", cancel_orders=False)
    split_pause_latency = time.perf_counter() - t0

    t1 = time.perf_counter()
    await engine.update_risk_settings({"max_positions": 5})
    split_risk_latency = time.perf_counter() - t1

    await asyncio.wait_for(reconcile_task, timeout=3.0)

    # 2. Measure legacy single-lock baseline (acquiring _submission_freeze_lock during slow I/O).
    slow_call_started.clear()
    reconcile_task_2 = asyncio.create_task(engine.reconcile_orders())
    assert await asyncio.to_thread(slow_call_started.wait, 2.0)

    t2 = time.perf_counter()
    async with engine._submission_freeze_lock:
        pass
    legacy_single_lock_latency = time.perf_counter() - t2

    await asyncio.wait_for(reconcile_task_2, timeout=3.0)

    assert split_pause_latency < 0.1, f"pause took {split_pause_latency:.3f}s"
    assert split_risk_latency < 0.1, f"update_risk_settings took {split_risk_latency:.3f}s"
    assert legacy_single_lock_latency >= slow_io_seconds * 0.7
    assert legacy_single_lock_latency / max(split_pause_latency, 1e-6) >= 5.0
    db_engine.dispose()


async def test_emergency_pauses_immediately_but_drains_broker_post_before_close(
    tmp_path, monkeypatch
):
    db_engine, sessions = _make_engine_db(tmp_path, monkeypatch, "emergency-drain")
    _seed_reconcile_race_db(sessions)
    broker = _ReconcileRaceBroker()
    engine = TradingEngine(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")), broker, user_id=1
    )
    async with engine._broker_post_lock:
        initial = engine._control_epoch
        task = asyncio.create_task(engine.emergency_liquidate())
        async with asyncio.timeout(2):
            while engine._control_epoch == initial:
                await asyncio.sleep(0.01)
        with sessions() as db:
            assert db.scalar(select(EngineState.status)) == "paused"
        assert broker.close_all_calls == 0
    await asyncio.wait_for(task, timeout=2)
    assert broker.close_all_calls == 1
    db_engine.dispose()
