from __future__ import annotations

import ast
import asyncio
import pathlib
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker

from app import api, database, main, users_api
from app.services.auth import SESSION_COOKIE, digest_secret, hash_password
from app.config import Settings
from app.database import Base, configure_sqlite
from app.models import AuthUser, EngineState, OAuthAccessToken, RiskSettings
from app.schemas import UserCreateRequest
from app.services import engine as engine_module
from app.services.engine import TradingEngine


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

    def scan_async_body(
        node: ast.AST, rel_path: str, func_name: str
    ) -> None:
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
                    direct_call_violations.append(
                        (rel_path, child.lineno, func_name, fn.id)
                    )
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
            if path.name == "api.py" and isinstance(
                node, (ast.FunctionDef, ast.AsyncFunctionDef)
            ):
                if node.name in sync_routes_required:
                    found_sync_routes[node.name] = isinstance(
                        node, ast.FunctionDef
                    )
            if isinstance(node, ast.AsyncFunctionDef):
                if path.name in route_files:
                    defaults = list(node.args.defaults or []) + [
                        d for d in (node.args.kw_defaults or []) if d is not None
                    ]
                    for default in defaults:
                        if isinstance(default, ast.Call):
                            fn = default.func
                            is_depends = (
                                isinstance(fn, ast.Name) and fn.id == "Depends"
                            ) or (
                                isinstance(fn, ast.Attribute)
                                and fn.attr == "Depends"
                            )
                            if is_depends:
                                for arg in default.args:
                                    if (
                                        isinstance(arg, ast.Name)
                                        and arg.id == "get_db"
                                    ) or (
                                        isinstance(arg, ast.Attribute)
                                        and arg.attr == "get_db"
                                    ):
                                        get_db_violations.append(
                                            (rel, node.lineno, node.name)
                                        )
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


@pytest.mark.asyncio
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
    now = datetime.now(timezone.utc)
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
