from __future__ import annotations

import ast
import asyncio
import gc
import pathlib
import sqlite3
import threading
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from app import api, database, main, users_api
from app.config import Settings
from app.database import Base, configure_sqlite
from app.models import (
    AuthUser,
    EngineState,
    OAuthAccessToken,
    OrderRecord,
    RiskSettings,
    Signal,
    Strategy,
    StrategyPosition,
)
from app.schemas import RuleDefinition, UserCreateRequest
from app.services import engine as engine_module
from app.services.auth import SESSION_COOKIE, digest_secret, hash_password
from app.services.engine import LongOnlyInvariantError, PreparedStrategy, TradingEngine
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker


def test_configure_sqlite_sets_busy_timeout(tmp_path: pathlib.Path) -> None:
    db_path = tmp_path / "pragma.db"
    db_engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
    )
    event.listen(db_engine, "connect", configure_sqlite)
    try:
        with db_engine.connect() as conn:
            busy_timeout = conn.execute(text("PRAGMA busy_timeout")).scalar()
            journal_mode = conn.execute(text("PRAGMA journal_mode")).scalar()
        assert busy_timeout is not None and int(busy_timeout) >= 5000
        assert str(journal_mode).lower() == "wal"
    finally:
        db_engine.dispose()


def test_no_blocking_calls_in_async_functions() -> None:
    app_root = pathlib.Path(__file__).resolve().parents[1] / "app"
    forbidden_names = {"SessionLocal", "hash_password", "evaluate_latest"}
    direct_call_violations: list[tuple[str, int, str, str]] = []
    get_db_violations: list[tuple[str, int, str]] = []
    route_files = {"api.py", "broker_api.py", "users_api.py"}
    sync_routes_required = {
        "create_backtest",
        "create_study",
        "add_trials",
        "evaluate_study",
    }
    found_sync_routes: dict[str, bool] = {}

    def scan_async_body(node: ast.AST, rel_path: str, func_name: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef):
                # Sync helper defined inside async def for asyncio.to_thread / _run_db
                continue
            if isinstance(child, ast.AsyncFunctionDef):
                scan_async_body(child, rel_path, f"{func_name}.{child.name}")
                continue
            if isinstance(child, ast.Call):
                fn = child.func
                if isinstance(fn, ast.Name) and fn.id in forbidden_names:
                    direct_call_violations.append((rel_path, child.lineno, func_name, fn.id))
                elif isinstance(fn, ast.Attribute) and (
                    fn.attr in forbidden_names or fn.attr == "commit"
                ):
                    direct_call_violations.append(
                        (rel_path, child.lineno, func_name, f".{fn.attr}")
                    )
            scan_async_body(child, rel_path, func_name)

    for path in sorted(app_root.rglob("*.py")):
        rel = str(path.relative_to(app_root))
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if path.name == "api.py" and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name in sync_routes_required:
                    found_sync_routes[node.name] = isinstance(node, ast.FunctionDef)
            if isinstance(node, ast.AsyncFunctionDef):
                if path.name in route_files:
                    defaults = list(node.args.defaults or []) + [
                        d for d in (node.args.kw_defaults or []) if d is not None
                    ]
                    for default in defaults:
                        if isinstance(default, ast.Call):
                            fn = default.func
                            is_depends = (isinstance(fn, ast.Name) and fn.id == "Depends") or (
                                isinstance(fn, ast.Attribute) and fn.attr == "Depends"
                            )
                            if is_depends:
                                for arg in default.args:
                                    if (isinstance(arg, ast.Name) and arg.id == "get_db") or (
                                        isinstance(arg, ast.Attribute) and arg.attr == "get_db"
                                    ):
                                        get_db_violations.append((rel, node.lineno, node.name))
                scan_async_body(node, rel, node.name)

    assert direct_call_violations == [], (
        f"Blocking calls found directly in async def: {direct_call_violations}"
    )
    assert get_db_violations == [], (
        f"async def routes still injecting Depends(get_db): {get_db_violations}"
    )
    assert set(found_sync_routes) == sync_routes_required
    assert all(found_sync_routes.values()), (
        f"Expected sync def for {sync_routes_required}, got {found_sync_routes}"
    )

    # Transitive check: detect direct self.<method>() calls inside async TradingEngine
    # methods that open SessionLocal() or call .commit() without an in-memory state arg.
    engine_path = app_root / "services" / "engine.py"
    engine_tree = ast.parse(engine_path.read_text(encoding="utf-8"), filename="services/engine.py")
    engine_cls = next(
        node
        for node in engine_tree.body
        if isinstance(node, ast.ClassDef) and node.name == "TradingEngine"
    )
    sync_methods: dict[str, ast.FunctionDef] = {}
    async_methods: dict[str, ast.AsyncFunctionDef] = {}
    for item in engine_cls.body:
        if isinstance(item, ast.FunctionDef):
            sync_methods[item.name] = item
        elif isinstance(item, ast.AsyncFunctionDef):
            async_methods[item.name] = item

    def _has_non_none_state_kw(call: ast.Call) -> bool:
        return any(
            kw.arg == "state"
            and not (isinstance(kw.value, ast.Constant) and kw.value.value is None)
            for kw in call.keywords
        )

    direct_db_methods: set[str] = set()
    state_optional_db: set[str] = set()
    sync_self_calls: dict[str, list[tuple[str, bool]]] = {}

    for name, fn in sync_methods.items():
        all_params = {a.arg for a in fn.args.args + fn.args.kwonlyargs}
        hits_db = False
        callees: list[tuple[str, bool]] = []
        for sub in ast.walk(fn):
            if isinstance(sub, ast.Call):
                callee_fn = sub.func
                if isinstance(callee_fn, ast.Name) and callee_fn.id == "SessionLocal":
                    hits_db = True
                elif isinstance(callee_fn, ast.Attribute):
                    if callee_fn.attr in {"SessionLocal", "commit"}:
                        hits_db = True
                    if isinstance(callee_fn.value, ast.Name) and callee_fn.value.id == "self":
                        callees.append((callee_fn.attr, _has_non_none_state_kw(sub)))
        sync_self_calls[name] = callees
        if hits_db:
            direct_db_methods.add(name)
            if "state" in all_params:
                state_optional_db.add(name)

    db_when_no_state = set(direct_db_methods)
    changed = True
    while changed:
        changed = False
        for name, callees in sync_self_calls.items():
            if name in db_when_no_state:
                continue
            if any(callee in db_when_no_state for callee, _ in callees):
                db_when_no_state.add(name)
                changed = True

    state_safe_methods = set(state_optional_db)
    changed = True
    while changed:
        changed = False
        for name, fn in sync_methods.items():
            all_params = {a.arg for a in fn.args.args + fn.args.kwonlyargs}
            if "state" not in all_params or name in state_safe_methods or name in direct_db_methods:
                continue
            db_callees = [(c, hs) for c, hs in sync_self_calls[name] if c in db_when_no_state]
            if db_callees and all(hs and c in state_safe_methods for c, hs in db_callees):
                state_safe_methods.add(name)
                changed = True

    def _is_offload_call(call: ast.Call) -> bool:
        fn = call.func
        if isinstance(fn, ast.Name) and fn.id == "_run_db":
            return True
        return (
            isinstance(fn, ast.Attribute)
            and fn.attr == "to_thread"
            and isinstance(fn.value, ast.Name)
            and fn.value.id == "asyncio"
        )

    engine_transitive_violations: list[tuple[int, str, str]] = []

    def scan_engine_async(node: ast.AST, func_name: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef):
                continue
            if isinstance(child, ast.AsyncFunctionDef):
                scan_engine_async(child, f"{func_name}.{child.name}")
                continue
            if isinstance(child, ast.Call):
                if _is_offload_call(child):
                    # Skip a lambda passed as the worker callback, but still scan other args.
                    for idx, arg in enumerate(child.args):
                        if idx == 0 and isinstance(arg, ast.Lambda):
                            continue
                        scan_engine_async(arg, func_name)
                    for kw in child.keywords:
                        scan_engine_async(kw.value, func_name)
                    continue
                callee_fn = child.func
                if (
                    isinstance(callee_fn, ast.Attribute)
                    and isinstance(callee_fn.value, ast.Name)
                    and callee_fn.value.id == "self"
                ):
                    target = callee_fn.attr
                    if target in db_when_no_state and not (
                        target in state_safe_methods and _has_non_none_state_kw(child)
                    ):
                        engine_transitive_violations.append((child.lineno, func_name, target))
            scan_engine_async(child, func_name)

    for name, fn in sorted(async_methods.items(), key=lambda kv: kv[1].lineno):
        scan_engine_async(fn, name)

    assert engine_transitive_violations == [], (
        "Direct synchronous SQLite helper calls found in async TradingEngine methods: "
        f"{engine_transitive_violations}"
    )


async def test_event_loop_stays_responsive_under_sqlite_write_lock(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "concurrency.db"
    db_engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
    )
    event.listen(db_engine, "connect", configure_sqlite)
    Base.metadata.create_all(db_engine)
    sessions = sessionmaker(bind=db_engine, expire_on_commit=False)

    monkeypatch.setattr(database, "SessionLocal", sessions)
    monkeypatch.setattr(main, "SessionLocal", sessions)
    monkeypatch.setattr(api, "SessionLocal", sessions)
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)

    raw_token = "concurrency-test-token"
    now = datetime.now(UTC)
    with sessions() as db:
        admin = AuthUser(
            id=1,
            username="admin",
            username_normalized="admin",
            password_hash=hash_password("AdminPass123!"),
            role="admin",
            is_active=True,
        )
        db.add(admin)
        db.flush()
        db.add(
            OAuthAccessToken(
                id="sess-1",
                user_id=1,
                token_hash=digest_secret(raw_token),
                csrf_token_hash=digest_secret("csrf-token"),
                expires_at=now + timedelta(days=1),
                # Older than 5 minutes so _authenticated_request writes last_used_at
                last_used_at=now - timedelta(minutes=10),
            )
        )
        db.add(EngineState(user_id=1, status="running", last_heartbeat=now))
        db.add(RiskSettings(user_id=1))
        db.commit()

    class StubBroker:
        broker_name = "alpaca"
        paper = True
        configured = True
        settings = Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db"))

        def connection_status(self) -> dict:
            return {"state": "connected", "configured": True, "paper": True}

        def connection_config(self) -> dict:
            return {"configured": True, "paper": True, "source": "web"}

        def get_account(self) -> dict:
            return {"equity": 100000.0, "cash": 50000.0, "buying_power": 100000.0}

        def get_positions(self) -> list:
            return []

        def get_orders(self, _status: str = "open") -> list:
            return []

        def get_clock(self) -> dict:
            return {"is_open": True}

    broker = StubBroker()
    trading_engine = TradingEngine(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")),
        broker,
        user_id=1,
    )
    trading_engine.last_reconciled_at = now

    class StubRuntimeManager:
        async def ensure(self, _user_id: int) -> None:
            return None

    fake_request = SimpleNamespace(
        url=SimpleNamespace(path="/api/dashboard"),
        method="GET",
        cookies={SESSION_COOKIE: raw_token},
        headers={},
        state=SimpleNamespace(),
        app=SimpleNamespace(state=SimpleNamespace(runtime_manager=StubRuntimeManager())),
    )

    async def fake_call_next(req):
        return req.state.auth_session

    lock_acquired = threading.Event()
    lock_hold_seconds = 0.35

    def hold_sqlite_write_lock() -> None:
        conn = sqlite3.connect(str(db_path), timeout=5.0)
        try:
            conn.execute("BEGIN IMMEDIATE")
            lock_acquired.set()
            time.sleep(lock_hold_seconds)
            conn.commit()
        finally:
            conn.close()

    # Flush cyclic garbage from prior tests (e.g. AST scanning) before measuring
    # event-loop lag so a stray Gen-2 GC pause does not skew max_lag_ms.
    gc.collect()

    blocker = threading.Thread(target=hold_sqlite_write_lock, daemon=True)
    blocker.start()
    assert lock_acquired.wait(timeout=2.0), "Failed to acquire SQLite write lock"

    stop_probe = False
    lags_ms: list[float] = []

    async def heartbeat_probe() -> None:
        interval = 0.01
        while not stop_probe:
            t0 = time.perf_counter()
            await asyncio.sleep(interval)
            elapsed = time.perf_counter() - t0
            lags_ms.append(max(0.0, (elapsed - interval) * 1000.0))

    probe_task = asyncio.create_task(heartbeat_probe())
    try:
        auth_result, dash_result, created_user, _ = await asyncio.gather(
            main._authenticated_request(fake_request, fake_call_next),
            api.dashboard(broker, trading_engine, 1),
            users_api.create_user(
                UserCreateRequest(
                    username="newtrader",
                    password="StrongPassword123!",
                    role="user",
                ),
                fake_request,
                _admin=SimpleNamespace(user=SimpleNamespace(id=1, role="admin")),
            ),
            trading_engine._heartbeat(),
        )
    finally:
        stop_probe = True
        await probe_task
        blocker.join(timeout=2.0)
        db_engine.dispose()

    assert auth_result is not None and auth_result.user.id == 1
    assert dash_result["engine"]["status"] == "running"
    assert created_user.username == "newtrader"
    assert len(lags_ms) >= 15, f"Expected >=15 probe ticks during lock, got {len(lags_ms)}"
    max_lag_ms = max(lags_ms)
    median_lag_ms = sorted(lags_ms)[len(lags_ms) // 2]
    assert median_lag_ms < 20.0, (
        f"Event loop median lag too high under SQLite lock / Argon2 hashing: {median_lag_ms:.2f}ms >= 20ms"
    )
    assert max_lag_ms < 100.0, (
        f"Event loop blocked under SQLite lock / Argon2 hashing: max lag {max_lag_ms:.2f}ms >= 100ms"
    )


@pytest.mark.asyncio
async def test_engine_async_methods_stay_responsive_under_sqlite_write_lock(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "engine_concurrency.db"
    db_engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
    )
    event.listen(db_engine, "connect", configure_sqlite)
    Base.metadata.create_all(db_engine)
    sessions = sessionmaker(bind=db_engine, expire_on_commit=False)

    monkeypatch.setattr(database, "SessionLocal", sessions)
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)
    monkeypatch.setattr(engine_module, "INVARIANT_SNAPSHOT_RETRY_DELAYS", (0.0, 0.0, 0.0))

    now = datetime.now(UTC)
    definition_dict = {
        "name": "ConcurrencyStrategy",
        "timeframe": "1Day",
        "symbols": ["AAPL"],
        "schedule": {"weekdays": [0, 1, 2, 3, 4]},
        "entry": {"all": [{"lhs": "close", "op": ">", "rhs": 1000000}]},
        "exit": {"all": [{"lhs": "close", "op": "<", "rhs": 0}]},
    }
    definition = RuleDefinition.model_validate(definition_dict)
    # Ensure the test stays deterministic if executed on a weekend.
    definition.schedule.weekdays = [0, 1, 2, 3, 4, 5, 6]

    class StubBroker:
        broker_name = "alpaca"
        paper = True
        configured = True
        settings = Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db"))

        def connection_status(self) -> dict:
            return {"state": "connected", "configured": True, "paper": True}

        def get_account(self) -> dict:
            return {
                "id": "acct-1",
                "equity": 100000.0,
                "cash": 50000.0,
                "buying_power": 100000.0,
            }

        def get_positions(self) -> list[dict]:
            return [
                {"symbol": "AAPL", "qty": 10.0, "market_value": 1000.0},
                {"symbol": "NVDA", "qty": -1.0, "market_value": -100.0},
                {"symbol": "GOOG", "qty": -10.0, "market_value": -1000.0},
                {"symbol": "META", "qty": 2.0, "market_value": 200.0},
            ]

        def get_positions_fresh(self) -> list[dict]:
            return self.get_positions()

        def get_position_qty(self, symbol: str) -> float:
            for row in self.get_positions():
                if row["symbol"] == symbol:
                    return float(row["qty"])
            return 0.0

        def get_orders(self, _status: str = "open") -> list[dict]:
            return []

        def get_orders_fresh(self, _status: str = "open") -> list[dict]:
            return []

        def get_clock(self) -> dict:
            return {"is_open": True}

        def get_bars(self, *_args, **_kwargs) -> dict:
            return {}

    broker = StubBroker()
    account_scope = engine_module.order_state.account_scope(broker)

    with sessions() as db:
        db.add(
            AuthUser(
                id=1,
                username="trader",
                username_normalized="trader",
                password_hash="unused-hash",
                role="admin",
                is_active=True,
            )
        )
        db.flush()
        db.add(EngineState(user_id=1, status="running", last_heartbeat=now))
        db.add(RiskSettings(user_id=1))
        strategy = Strategy(
            id="strat-1",
            owner_user_id=1,
            name="ConcurrencyStrategy",
            enabled=True,
            definition=definition_dict,
        )
        db.add(strategy)
        db.flush()
        db.add(
            Signal(
                id="sig-1",
                user_id=1,
                unique_key="strat-1:AAPL:buy:1",
                strategy_id="strat-1",
                symbol="AAPL",
                bar_timestamp=now,
                action="buy",
                price=100.0,
                reason="entry",
                status="filled",
                payload={
                    "exposure_pending": True,
                    "broker_qty_before_submit": 0.0,
                    "qty": 10.0,
                    "notional": 1000.0,
                },
            )
        )
        db.flush()
        db.add(
            OrderRecord(
                id="ord-1",
                user_id=1,
                client_order_id="qp-ord-1",
                strategy_id="strat-1",
                signal_id="sig-1",
                account_scope=account_scope,
                symbol="AAPL",
                side="buy",
                order_type="market",
                purpose="entry",
                qty=10.0,
                filled_qty=10.0,
                notional=1000.0,
                status="filled",
                submitted_at=now - timedelta(minutes=1),
            )
        )
        # Owned MSFT exceeds broker qty (0) so _audit_reconciliation_snapshot exercises
        # _audit_long_only_invariants, _possible_entry_snapshot_race, and _confirm_with_symbol_positions.
        db.add(StrategyPosition(user_id=1, strategy_id="strat-1", symbol="MSFT", qty=5.0))
        db.commit()
        db.expunge(strategy)

    trading_engine = TradingEngine(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")),
        broker,
        user_id=1,
    )
    prepared = [PreparedStrategy(strategy=strategy, definition=definition)]

    lock_acquired = threading.Event()
    lock_hold_seconds = 0.35

    def hold_sqlite_write_lock() -> None:
        conn = sqlite3.connect(str(db_path), timeout=5.0)
        try:
            conn.execute("BEGIN IMMEDIATE")
            lock_acquired.set()
            time.sleep(lock_hold_seconds)
            conn.commit()
        finally:
            conn.close()

    blocker = threading.Thread(target=hold_sqlite_write_lock, daemon=True)
    blocker.start()
    assert lock_acquired.wait(timeout=2.0), "Failed to acquire SQLite write lock"

    stop_probe = False
    lags_ms: list[float] = []

    async def heartbeat_probe() -> None:
        interval = 0.01
        while not stop_probe:
            t0 = time.perf_counter()
            await asyncio.sleep(interval)
            elapsed = time.perf_counter() - t0
            lags_ms.append(max(0.0, (elapsed - interval) * 1000.0))

    probe_task = asyncio.create_task(heartbeat_probe())
    try:
        (
            eval_res,
            audit_res,
            sell_res,
            short_res,
            cover_res,
        ) = await asyncio.gather(
            trading_engine._evaluate_prepared_strategies(prepared, now),
            trading_engine._audit_reconciliation_snapshot([], now.isoformat()),
            trading_engine._verify_long_only_sell_capacity(
                "NVDA", 5.0, "cid-sell-1", strategy_id="strat-1"
            ),
            trading_engine._verify_short_entry_capacity("GOOG", 5.0),
            trading_engine._verify_cover_capacity(
                "META", 5.0, "cid-cover-1", strategy_id="strat-1"
            ),
            return_exceptions=True,
        )
    finally:
        stop_probe = True
        await probe_task
        blocker.join(timeout=2.0)

    try:
        assert eval_res is None, f"_evaluate_prepared_strategies failed: {eval_res!r}"
        assert isinstance(audit_res, tuple)
        assert "NVDA" in audit_res[0] and "GOOG" in audit_res[0]
        assert "MSFT" in audit_res[1]
        assert isinstance(sell_res, LongOnlyInvariantError)
        assert isinstance(short_res, LongOnlyInvariantError)
        assert isinstance(cover_res, LongOnlyInvariantError)
        assert trading_engine._abort_new_orders_for_cycle is True

        with sessions() as db:
            sig = db.get(Signal, "sig-1")
            assert sig is not None and sig.payload.get("exposure_pending") is False

        assert len(lags_ms) >= 15, f"Expected >=15 probe ticks during lock, got {len(lags_ms)}"
        max_lag_ms = max(lags_ms)
        median_lag_ms = sorted(lags_ms)[len(lags_ms) // 2]
        assert median_lag_ms < 20.0, (
            f"Event loop median lag too high under SQLite write lock: {median_lag_ms:.2f}ms >= 20ms"
        )
        assert max_lag_ms < 100.0, (
            f"Event loop blocked under SQLite write lock: max lag {max_lag_ms:.2f}ms >= 100ms"
        )
    finally:
        db_engine.dispose()
