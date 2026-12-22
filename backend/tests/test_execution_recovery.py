from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from app.config import Settings
from app.models import (
    EngineState,
    ExecutionIncident,
    OrderRecord,
    RiskSettings,
    Signal,
    Strategy,
    StrategyPosition,
)
from app.services import engine as engine_module
from app.services.engine import TradingEngine
from app.services.execution_scope import ROLE_PROTECTIVE, halt_plan
from sqlalchemy import select
from tests.test_engine_order_outbox import OutboxAlpaca, _engine, _sessions
from tests.test_protection_repair import DEFINITION, Broker, setup


async def test_account_actions_reject_stale_confirmation_before_pause_or_request(
    tmp_path, monkeypatch
):
    broker = Broker()
    engine, sessions = setup(tmp_path, monkeypatch, broker)
    original_context = engine.control_context
    engine.reset_connection()
    for action in [engine.cancel_all_orders, engine.emergency_liquidate]:
        with pytest.raises(ValueError, match="连接已变化"):
            await action(expected=original_context)
    with sessions() as db:
        assert db.scalar(select(EngineState.status)) == "running"


async def test_emergency_waits_for_exact_flat_confirmation_across_restart(tmp_path, monkeypatch):
    from app.models import RiskAction
    from app.services.engine import ExecutionQuarantineError

    broker = Broker(position=20)
    engine, sessions = setup(tmp_path, monkeypatch, broker)
    calls = []
    close = dict(id="close", symbol="SPY", side="sell", status="new", qty=20, filled_qty=0)
    broker.close_all_positions = lambda: calls.append("request") or [{"body": dict(close)}]
    broker.get_order_by_id = lambda key: dict(close)
    broker.get_position_qty = lambda symbol: broker.position
    await engine.emergency_liquidate()
    with sessions() as db:
        assert db.scalar(select(StrategyPosition.qty)) == 20
        assert db.scalar(select(RiskAction.status)) == "pending_reconciliation"
    restarted = TradingEngine(Settings(_env_file=None), broker)
    with pytest.raises(ExecutionQuarantineError):
        await restarted.resume()
    broker.position = 0
    await restarted.recheck_risk_actions()
    with sessions() as db:
        assert db.scalar(select(StrategyPosition.qty)) == 20
    close.update(status="filled", filled_qty=20)
    await restarted.recheck_risk_actions()
    with sessions() as db:
        assert db.scalar(select(StrategyPosition.qty)) == 0
        assert db.scalar(select(EngineState.status)) == "paused"
        assert db.scalar(select(RiskAction.status)) == "completed"
    assert calls == ["request"]


async def test_missing_symbol_lookup_cannot_release_uncertain_hold(tmp_path, monkeypatch):
    broker = Broker()
    engine, sessions = setup(tmp_path, monkeypatch, broker)
    engine._activate_execution_incident(
        "SPY",
        "lookup",
        destructive=False,
        details={"kind": "snapshot_uncertain", "lookup_error": "TimeoutError"},
    )
    await engine._resolve_ownership_lag_holds()
    with sessions() as db:
        assert db.scalar(select(ExecutionIncident.status)) == "active"
    broker.get_position_qty = lambda symbol: 57
    await engine._resolve_ownership_lag_holds()
    with sessions() as db:
        assert db.scalar(select(ExecutionIncident.status)) == "contained"
        assert db.scalar(select(EngineState.status)) == "running"


async def test_quarantine_does_not_strip_other_owners_valid_stop_or_manual_order(
    tmp_path, monkeypatch
):
    broker = Broker(position=20)
    engine, sessions = setup(tmp_path, monkeypatch, broker)
    broker.open = [
        dict(
            id="protect",
            client_order_id="qp-t-s",
            symbol="SPY",
            side="sell",
            type="trailing_stop",
            qty=20,
            filled_qty=0,
            status="new",
        ),
        dict(
            id="external",
            client_order_id="qp-b-external",
            symbol="SPY",
            side="buy",
            type="limit",
            qty=5,
            filled_qty=0,
            status="new",
        ),
    ]
    cancelled = []
    broker.cancel_order = cancelled.append
    with sessions() as db:
        db.add(
            OrderRecord(
                id="protect",
                user_id=1,
                client_order_id="qp-t-s",
                symbol="SPY",
                strategy_id="s",
                side="sell",
                order_type="trailing_stop",
                qty=20,
                status="new",
            )
        )
        db.add(StrategyPosition(user_id=1, strategy_id="other", symbol="SPY", qty=15))
        db.commit()
    engine._activate_execution_incident("SPY", "ownership mismatch")
    assert not await engine._contain_active_execution_incidents()
    assert not cancelled
    assert engine._owned_qty("other", "SPY") == 15


async def test_take_only_or_completed_sibling_never_creates_free_capacity(tmp_path, monkeypatch):
    broker = Broker(position=20)
    engine, sessions = setup(tmp_path, monkeypatch, broker)
    take = dict(
        id="take",
        symbol="SPY",
        side="sell",
        type="limit",
        qty=20,
        filled_qty=0,
        parent_order_id="entry",
        order_class="bracket",
        status="new",
    )
    broker.by_client["qp-b-entry"] = dict(
        id="entry", symbol="SPY", side="buy", status="filled", legs=[]
    )
    group = await engine._with_held_sibling_legs([take])
    assert engine.protection_status(group, broker.get_positions_fresh())[0]["status"] == "unknown"
    filled = {**take, "id": "stop", "type": "stop", "filled_qty": 20, "status": "filled"}
    assert engine._reserved_sell_qty([take, filled], "SPY") == 20


async def test_broker_only_covers_one_strategy_cannot_sell_another_owners_inventory(
    tmp_path, monkeypatch
):
    from app.services.alpaca_service import AlpacaTransientError

    broker = Broker(position=20)
    engine, sessions = setup(tmp_path, monkeypatch, broker)
    with sessions() as db:
        db.add(StrategyPosition(user_id=1, strategy_id="other", symbol="SPY", qty=20))
        db.commit()
    with pytest.raises(AlpacaTransientError):
        await engine._verify_long_only_sell_capacity("SPY", 20, "qp-s-ours", strategy_id="s")
    assert engine._owned_qty("other", "SPY") == 20


@pytest.mark.parametrize("qty", [None, "NaN", "not a number"])
async def test_invalid_observation_is_not_a_zero_position(tmp_path, monkeypatch, qty):
    from app.services.alpaca_service import AlpacaTransientError

    broker = Broker()
    broker.get_positions_fresh = lambda: [{"symbol": "SPY", "qty": qty}]
    engine, _ = setup(tmp_path, monkeypatch, broker)
    with pytest.raises(AlpacaTransientError):
        await engine._fresh_positions()


@pytest.mark.parametrize("filled", [20, 7, None])
async def test_exit_fences_fill_during_cancel(tmp_path, monkeypatch, filled):
    database, sessions, now = _sessions(tmp_path, monkeypatch)
    sessions.configure(autoflush=False)
    broker = OutboxAlpaca()
    engine = _engine(tmp_path, broker)
    broker.positions = [{"symbol": "SPY", "qty": "40"}]
    leg = dict(
        id="stop",
        client_order_id="broker-child",
        symbol="SPY",
        side="sell",
        type="stop",
        status="new",
        qty=20,
        filled_qty=0,
    )
    broker.remote_orders["broker-child"] = leg
    with sessions() as db:
        strategy = db.get(Strategy, "strategy-1")
        db.add_all(
            [
                StrategyPosition(user_id=7, strategy_id=strategy.id, symbol="SPY", qty=20),
                StrategyPosition(user_id=7, strategy_id="other", symbol="SPY", qty=20),
                OrderRecord(
                    id="stop",
                    user_id=7,
                    strategy_id=strategy.id,
                    client_order_id="broker-child",
                    symbol="SPY",
                    side="sell",
                    order_type="stop",
                    status="new",
                    qty=20,
                    raw={**leg, "parent_order_id": "parent"},
                ),
            ]
        )
        db.commit()

    def cancel(order_id):
        assert order_id == "stop"
        broker.remote_orders.clear()
        if filled is not None:
            broker.positions[0]["qty"] = str(40 - filled)
            leg.update(
                status="filled" if filled == 20 else "canceled",
                filled_qty=filled,
                filled_avg_price=95,
            )

    broker.cancel_order = cancel
    broker.get_order_by_id = lambda order_id: dict(leg) if filled is not None else None
    signal = await engine._persist_order_intent(
        strategy,
        "SPY",
        now["value"],
        "sell",
        100,
        "exit",
        {
            "client_order_id": "qp-s-risk",
            "qty": 20,
            "side": "sell",
            "order_type": "market",
            "intent_version": 1,
            "cancel_strategy_orders": True,
        },
    )
    await engine._submit_pending_signal(signal.id, [], positions=broker.get_positions_fresh())
    assert engine._owned_qty("other", "SPY") == 20
    assert broker.exit_submit_calls == (1 if filled == 7 else 0)
    if filled == 7:
        assert float(broker.remote_orders["qp-s-risk"]["qty"]) == 13
    with sessions() as db:
        assert (
            db.get(Signal, signal.id).status
            == {None: "pending_submission", 7: "submitted", 20: "cancelled"}[filled]
        )
    database.dispose()


async def test_hold_commits_before_resume_and_preserves_manual_pause(tmp_path, monkeypatch):
    broker = Broker()
    engine, sessions = setup(tmp_path, monkeypatch, broker)
    sessions.configure(autoflush=False)
    engine._activate_execution_incident("SPY", "lag", destructive=False)
    await engine._resolve_ownership_lag_holds()
    with sessions() as db:
        assert db.scalar(select(EngineState.status)) == "running"
        assert db.scalar(select(ExecutionIncident.status)) == "contained"
    await engine.pause("operator", cancel_orders=False)
    engine._activate_execution_incident("SPY", "lag", destructive=False)
    await engine._resolve_ownership_lag_holds()
    with sessions() as db:
        state = db.scalar(select(EngineState))
        assert (state.status, state.reason) == ("paused", "operator")


async def test_single_symbol_read_rechecks_all_constraints(tmp_path, monkeypatch):
    broker = Broker()
    engine, sessions = setup(tmp_path, monkeypatch, broker)
    broker.get_position_qty = lambda symbol: 20
    broker.get_orders = lambda status: list(broker.open)
    broker.open = [dict(id="manual", symbol="SPY", side="sell", status="new", qty=30)]
    broker.get_positions_fresh = lambda: []
    monkeypatch.setattr(engine_module, "INVARIANT_SNAPSHOT_RETRY_DELAYS", (0, 0, 0))
    reasons, evidence = await engine._audit_reconciliation_snapshot(broker.open, "now")
    assert reasons["SPY"] == engine_module.RESERVED_EXCEEDS_REASON
    assert evidence["SPY"]["symbol_endpoint_qty"] == 20


async def test_independent_leg_update_keeps_identity_and_finds_held_stop(tmp_path, monkeypatch):
    broker = Broker()
    engine, sessions = setup(tmp_path, monkeypatch, broker)
    sessions.configure(autoflush=False)
    take = dict(
        id="take",
        client_order_id="independent",
        symbol="SPY",
        side="sell",
        type="limit",
        qty=20,
        filled_qty=0,
        status="new",
        order_class="bracket",
    )
    stop = {**take, "id": "stop", "client_order_id": "held-stop", "type": "stop", "status": "held"}
    parent = dict(
        id="entry",
        client_order_id="qp-b-entry",
        symbol="SPY",
        side="buy",
        status="filled",
        qty=20,
        filled_qty=20,
        legs=[take, stop],
        order_class="bracket",
    )
    broker.by_client["qp-b-entry"] = parent
    with sessions() as db:
        record = db.get(OrderRecord, "entry")
        record.raw = parent
        engine._register_order_legs(db, record, parent)
        db.commit()
    await engine.handle_trade_update({"event": "new", "order": take})
    roles, _, _ = engine._known_order_roles()
    assert roles["take"] == ROLE_PROTECTIVE
    assert not halt_plan([take], roles)["cancel"]
    group = await engine._with_held_sibling_legs([take])
    assert {item["id"] for item in group} == {"take", "stop"}
    assert all(item["parent_order_id"] == "entry" for item in group)


async def test_repair_uses_reservations_and_recovers_lagging_open_list(tmp_path, monkeypatch):
    broker = Broker(
        position=40,
        open_orders=[
            dict(id="manual", symbol="SPY", side="sell", type="limit", qty=10, status="new")
        ],
    )
    broker.get_latest_quotes = lambda symbols: {
        "SPY": {"bid_price": 690, "ask_price": 690.1, "timestamp": datetime.now(UTC).isoformat()}
    }
    engine, sessions = setup(tmp_path, monkeypatch, broker)
    sessions.configure(autoflush=False)
    with sessions() as db:
        db.add(
            Strategy(id="other", owner_user_id=1, name="other", definition=DEFINITION, enabled=True)
        )
        db.add(
            Signal(
                id="another",
                user_id=1,
                unique_key="another",
                strategy_id="other",
                symbol="SPY",
                action="buy",
                bar_timestamp=datetime.now(UTC),
                price=680,
                status="submitted",
            )
        )
        db.add(
            OrderRecord(
                id="entry2",
                client_order_id="qp-b-second",
                user_id=1,
                strategy_id="other",
                signal_id="another",
                symbol="SPY",
                side="buy",
                order_type="market",
                qty=20,
                status="filled",
                filled_qty=20,
                filled_avg_price=680,
            )
        )
        db.add(StrategyPosition(user_id=1, strategy_id="other", symbol="SPY", qty=20))
        db.commit()
    await engine.repair_missing_protection()
    assert len(broker.submitted) == 1
    broker.open = broker.open[:1]
    restarted = TradingEngine(engine.settings, broker, user_id=1)
    restarted.log = AsyncMock()
    await restarted.repair_missing_protection()
    assert len(broker.submitted) == 1


@pytest.mark.parametrize("status,filled", [("new", 0), ("partially_filled", 10), ("filled", 20)])
def test_same_cycle_entries_reserve_the_whole_request(status, filled):
    engine = TradingEngine(Settings(_env_file=None), OutboxAlpaca(), user_id=7)
    orders = []
    signal = Signal(id="first", action="buy", symbol="SPY", payload={"notional": 15000})
    engine._remember_cycle_entry(
        signal, dict(id="first", symbol="SPY", status=status, qty=20, filled_qty=filled), orders
    )
    assert engine.risk.pending_buy_exposure(orders, 750) == {"SPY": 15000}


@pytest.mark.parametrize("day,fresh", [(9, False), (11, True)])
def test_cross_session_daily_uses_previous_exchange_day(day, fresh):
    stamp = datetime(2026, 12, day, 5, 0, tzinfo=UTC)
    now = datetime(2026, 12, 14, 14, 35, tzinfo=UTC)
    assert TradingEngine._entry_intent_is_fresh(stamp, stamp, "1Day", now, 900) is fresh


async def test_breached_protection_cannot_silently_rearm_after_rebound(tmp_path, monkeypatch):
    broker = Broker(bid=650)
    engine, _ = setup(tmp_path, monkeypatch, broker)
    result = await engine.repair_missing_protection()
    assert result[0]["status"] == "skipped"
    broker.bid = 688
    restarted = TradingEngine(engine.settings, broker)
    status = restarted.protection_status([], broker.get_positions_fresh())[0]
    assert status["review_required"] and status["bid"] == 650
    assert status["quote_at"] and status["stop_price"] == 666.4
    assert (await restarted.repair_missing_protection())[0]["status"] == "skipped"
    assert not broker.submitted
    assert restarted._entry_freeze("SPY", [], broker.get_positions_fresh())


async def test_seven_allocations_across_four_symbols_keep_breached_prices_after_restart(
    tmp_path, monkeypatch
):
    from app.models import AuxiliaryIntent

    allocations = [
        ("AAA", 12),
        ("AAA", 7),
        ("AAA", 2),
        ("BBB", 4),
        ("BBB", 1),
        ("CCC", 3),
        ("DDD", 1),
    ]
    positions = [
        dict(symbol=s, qty=sum(q for code, q in allocations if code == s))
        for s in sorted(set(s for s, _ in allocations))
    ]
    broker = Broker()
    broker.get_positions_fresh = lambda: positions
    broker.get_latest_quotes = lambda symbols: {
        symbols[0]: dict(bid_price=90, ask_price=90.01, timestamp=datetime.now(UTC).isoformat())
    }
    engine, sessions = setup(tmp_path, monkeypatch, broker)
    sessions.configure(autoflush=False)
    originals = {}
    with sessions() as db:
        db.scalar(select(StrategyPosition)).qty = 0
        for index, (symbol, qty) in enumerate(allocations):
            key = str(index)
            db.add(
                Strategy(
                    id=key,
                    owner_user_id=1,
                    name=key,
                    definition={**DEFINITION, "symbols": [symbol]},
                    enabled=True,
                )
            )
            db.add(
                Signal(
                    id=key,
                    user_id=1,
                    unique_key=key,
                    strategy_id=key,
                    symbol=symbol,
                    action="buy",
                    bar_timestamp=datetime.now(UTC),
                    price=100,
                    status="submitted",
                )
            )
            db.add(StrategyPosition(user_id=1, strategy_id=key, symbol=symbol, qty=qty))
            db.add(
                OrderRecord(
                    id=key,
                    client_order_id=f"qp-b-{key}",
                    user_id=1,
                    strategy_id=key,
                    signal_id=key,
                    symbol=symbol,
                    side="buy",
                    order_type="market",
                    qty=qty,
                    status="filled",
                    filled_qty=qty,
                    filled_avg_price=100,
                )
            )
            base = dict(symbol=symbol, qty=qty, status="expired", side="sell", filled_qty=0)
            originals[key] = dict(
                id=key,
                symbol=symbol,
                side="buy",
                status="filled",
                qty=qty,
                filled_qty=qty,
                legs=[
                    dict(base, id=f"sl{key}", type="stop", stop_price=96),
                    dict(base, id=f"tp{key}", type="limit", limit_price=110),
                ],
            )
        db.commit()
    broker.get_order_by_id = originals.get
    await engine.repair_missing_protection()
    restarted = TradingEngine(engine.settings, broker)
    rows = restarted.protection_status([], positions)
    assert len(rows) == 7 and all(
        row["review_required"] and row["stop_price"] == 96 for row in rows
    )
    assert all(restarted._entry_freeze(symbol, [], positions) for symbol, _ in allocations)
    await restarted.repair_missing_protection()
    assert not broker.submitted
    with sessions() as db:
        assert len(db.scalars(select(AuxiliaryIntent)).all()) == 7


@pytest.mark.parametrize("filled,status", [(0, "new"), (5, "partially_filled"), (10, "filled")])
async def test_accepted_entry_is_reserved_across_restart_until_absorbed(
    tmp_path, monkeypatch, filled, status
):
    from tests.test_engine_order_outbox import _entry_intent

    database, sessions, _ = _sessions(tmp_path, monkeypatch)
    broker = OutboxAlpaca()
    engine = _engine(tmp_path, broker)
    signal = await _entry_intent(engine, sessions, qty=10)
    engine._update_signal_state(
        signal.id,
        "pending_submission",
        extra={"broker_qty_before_submit": 50, "exposure_pending": True},
    )
    remote = dict(
        id="one",
        client_order_id=signal.payload["client_order_id"],
        symbol="SPY",
        side="buy",
        qty=10,
        filled_qty=filled,
        filled_avg_price=100,
        status=status,
    )
    engine._save_submitted_order(signal.id, remote)
    restarted = _engine(tmp_path, broker)
    stale = restarted._enrich_open_orders([], [{"symbol": "SPY", "qty": 50}])
    assert restarted.risk.pending_buy_exposure(stale, 100) == {"SPY": 1000}
    current = restarted._enrich_open_orders(
        [remote] if filled < 10 else [], [{"symbol": "SPY", "qty": 50 + filled}]
    )
    assert restarted.risk.pending_buy_exposure(current, 100).get("SPY", 0) == (10 - filled) * 100
    database.dispose()


async def test_lost_protection_response_is_recovered_without_resubmitting(tmp_path, monkeypatch):
    broker = Broker()
    engine, sessions = setup(tmp_path, monkeypatch, broker)
    submit = broker.submit_protection_order

    def lose(*args):
        submit(*args)
        broker.open.clear()
        raise TimeoutError()

    broker.submit_protection_order = lose
    await engine.repair_missing_protection()
    restarted = TradingEngine(engine.settings, broker)
    await restarted._recover_auxiliary([])
    await restarted.repair_missing_protection()
    assert len(broker.submitted) == 1
    with sessions() as db:
        assert db.get(OrderRecord, "oco-0-sl").parent_order_id == "oco-0"


async def test_pausing_while_reading_quote_prevents_repair(tmp_path, monkeypatch):
    broker = Broker()
    engine, sessions = setup(tmp_path, monkeypatch, broker)
    quote = broker.get_latest_quotes

    def pause(symbols):
        with sessions() as db:
            db.scalar(select(EngineState)).status = "paused"
            db.commit()
        return quote(symbols)

    broker.get_latest_quotes = pause
    await engine.repair_missing_protection()
    assert not broker.submitted


async def test_sale_after_quote_request_does_not_create_a_protection_order(tmp_path, monkeypatch):
    broker = Broker(position=20)
    engine, _ = setup(tmp_path, monkeypatch, broker)
    original = broker.get_latest_quotes

    def quote(symbols):
        broker.position = 19
        return original(symbols)

    broker.get_latest_quotes = quote
    result = await engine.repair_missing_protection()
    assert not broker.submitted and "持仓" in result[0]["message"]


async def test_definite_broker_rejection_is_audited_without_a_global_pending_hold(
    tmp_path, monkeypatch
):
    from app.models import AuxiliaryIntent
    from app.services import auxiliary, order_state
    from app.services.alpaca_service import AlpacaServiceError
    from tests.test_alpaca_resilience import api_error

    broker = Broker()
    engine, sessions = setup(tmp_path, monkeypatch, broker)

    def reject():
        raise AlpacaServiceError("券商拒绝委托，购买力不足") from api_error(422)

    with sessions() as db:
        intent = auxiliary.reserve(
            db,
            client_id="qp-sweep-buy-example",
            user_id=1,
            account=order_state.account_scope(broker),
            symbol="SGOV",
            qty=5,
            purpose="cash_entry",
            details={},
        )
    assert not await engine._post_auxiliary(intent, reject)
    with sessions() as db:
        assert not auxiliary.pending(db, 1)
        assert db.get(AuxiliaryIntent, intent.client_order_id).status == "rejected"
        assert "购买力不足" in engine.recent_cash_orders(db)[0]["reason"]


async def test_unexpired_oco_is_counted_once_without_an_extra_network_read(tmp_path, monkeypatch):
    broker = Broker(position=20)
    engine, _ = setup(tmp_path, monkeypatch, broker)
    assert (await engine.repair_missing_protection())[0]["status"] == "submitted"
    broker.get_order_by_id = lambda key: (_ for _ in ()).throw(
        AssertionError("should use observed OCO")
    )
    observed = await engine._fresh_open_orders()
    assert (
        engine.protection_status(observed, broker.get_positions_fresh())[0]["status"] == "protected"
    )
    assert engine._reserved_sell_qty(observed, "SPY") == 20


@pytest.mark.parametrize("first_status", ["new", "partially_filled", "filled"])
async def test_final_gate_prevents_second_strategy_from_spending_same_budget(
    tmp_path, monkeypatch, first_status
):
    from app.schemas import RuleDefinition
    from tests.test_engine_order_outbox import _entry_intent

    database, sessions, now = _sessions(tmp_path, monkeypatch)
    broker = OutboxAlpaca()
    engine = _engine(tmp_path, broker)
    with sessions() as db:
        settings = db.scalar(select(RiskSettings))
        settings.max_symbol_pct = 25
        rule = RuleDefinition.model_validate(db.get(Strategy, "strategy-1").definition)
        rule.risk.max_symbol_pct = 100
        db.add(
            Strategy(
                id="second",
                owner_user_id=7,
                name="second",
                definition=rule.model_dump(mode="json"),
                enabled=True,
            )
        )
        db.commit()
    signal = await _entry_intent(engine, sessions, qty=150)
    engine._update_signal_state(
        signal.id,
        "pending_submission",
        extra={"broker_qty_before_submit": 0, "exposure_pending": True},
    )
    filled = {"new": 0, "partially_filled": 75, "filled": 150}[first_status]
    first = dict(
        id="first",
        client_order_id=signal.payload["client_order_id"],
        symbol="SPY",
        side="buy",
        qty=150,
        filled_qty=filled,
        filled_avg_price=100,
        status=first_status,
    )
    engine._save_submitted_order(signal.id, first)
    positions = [{"symbol": "SPY", "qty": filled, "market_value": filled * 100}] if filled else []
    broker.positions = positions
    # Deliberately lose the accepted first order from the open list.
    account = dict(equity=100000, cash=100000 - filled * 100, buying_power=200000)
    broker.get_account_fresh = lambda: account
    broker.get_clock = lambda: {"is_open": True}
    second = Signal(id="second", strategy_id="second", user_id=7, symbol="SPY", action="buy")
    data = {
        "client_order_id": "qp-b-2",
        "notional": 15000,
        "risk_reference_price": 100,
        "quote_time": now["value"].isoformat(),
    }
    reason = await _engine(tmp_path, broker)._final_entry_check(
        second, data, rule, account, positions, [], settings
    )
    assert "25.0%" in reason, reason
    assert broker.submit_calls == 0
    database.dispose()


@pytest.mark.parametrize("cash,bid", [(0.0, 100), ("0", 100), (None, 100), (20000, 0)])
async def test_cash_sweep_never_spends_margin_or_guesses_price(tmp_path, monkeypatch, cash, bid):
    broker = OutboxAlpaca()
    broker.paper = True
    broker.positions = []
    database, sessions, now = _sessions(tmp_path, monkeypatch)
    engine = _engine(tmp_path, broker)
    broker.get_clock = lambda: {"is_open": True}
    broker.get_account = lambda: {"equity": 100000, "buying_power": 20000, "cash": cash}
    broker.get_latest_quotes = lambda symbols: {
        "SGOV": {"ask_price": bid, "timestamp": now["value"].isoformat()}
    }
    with sessions() as db:
        risk = db.scalar(select(RiskSettings))
        risk.cash_sweep_enabled = True
        db.commit()
    await engine._execute_cash_sweep_investment(risk)
    assert broker.submit_calls == 0
    database.dispose()


async def test_cash_release_failure_blocks_linked_stock_purchase(tmp_path, monkeypatch):
    from tests.test_engine_order_outbox import _entry_intent, _reference_bars

    broker = OutboxAlpaca()
    broker.paper = True
    database, sessions, now = _sessions(tmp_path, monkeypatch)
    engine = _engine(tmp_path, broker)
    with sessions() as db:
        db.scalar(select(RiskSettings)).cash_sweep_enabled = True
        db.commit()
    signal = await _entry_intent(engine, sessions)
    broker.get_account = lambda: {"equity": 5000, "cash": 0, "buying_power": 20000}
    broker.get_account_fresh = broker.get_account
    broker.get_clock = lambda: {"is_open": True}
    broker.get_latest_quotes = lambda symbols: {
        symbol: {"ask_price": 100.1, "bid_price": 100, "timestamp": now["value"].isoformat()}
        for symbol in symbols
    }
    broker.positions = [{"symbol": "SGOV", "qty": 50, "market_value": 5000}]
    broker.remote_orders["manual"] = {
        "id": "manual",
        "symbol": "SGOV",
        "client_order_id": "manual",
        "side": "sell",
        "status": "new",
        "qty": "50",
        "filled_qty": "0",
    }
    from app.services.order_state import account_scope

    with sessions() as db:
        db.add(
            OrderRecord(
                id="sweep",
                user_id=7,
                client_order_id="qp-sweep-buy-previous",
                symbol="SGOV",
                side="buy",
                purpose="cash_entry",
                status="filled",
                qty=50,
                filled_qty=50,
                account_scope=account_scope(broker),
                order_type="market",
            )
        )
        db.commit()
    await engine._submit_pending_signal(
        signal.id,
        [],
        account=broker.get_account(),
        positions=broker.positions,
        clock={"is_open": True},
        reference_bars=_reference_bars(signal),
    )
    assert broker.submit_calls == broker.exit_submit_calls == 0
    with sessions() as db:
        assert db.get(Signal, signal.id).status == "pending_submission"
        assert db.scalar(select(EngineState.status)) == "paused"
        assert db.scalar(select(ExecutionIncident.symbol)) == "SGOV"
    database.dispose()


async def test_broker_uncertain_post_after_crash_is_looked_up_and_never_replayed(
    tmp_path, monkeypatch
):
    from tests.test_engine_order_outbox import SimulatedProcessCrash, _entry_intent, _reference_bars

    db_engine, sessions, _ = _sessions(tmp_path, monkeypatch)
    broker = OutboxAlpaca()
    engine = _engine(tmp_path, broker)
    signal = await _entry_intent(engine, sessions)
    args = dict(
        positions=[],
        account={"equity": 100000, "cash": 100000, "buying_power": 100000},
        clock={"is_open": True},
        reference_bars=_reference_bars(signal),
    )
    broker.crash_after_accept = True
    with pytest.raises(SimulatedProcessCrash):
        await engine._submit_pending_signal(signal.id, [], **args)
    broker.crash_after_accept = False
    broker.get_order_by_client_id = lambda key: None
    restarted = _engine(tmp_path, broker)
    await restarted._submit_pending_signal(signal.id, [], **args)
    with sessions() as db:
        assert db.get(Signal, signal.id).status == "pending_reconciliation"
    assert broker.submit_calls == 1
    await restarted.reconcile_orders()
    with sessions() as db:
        assert db.get(Signal, signal.id).status == "submitted"
        assert db.scalar(select(OrderRecord.purpose)) == "entry"
    assert broker.submit_calls == 1
    db_engine.dispose()
