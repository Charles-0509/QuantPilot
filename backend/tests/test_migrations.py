from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from sqlalchemy import create_engine, inspect, text

ROOT = Path(__file__).resolve().parents[2]


def alembic(db_path: Path, revision: str, action: str = "upgrade") -> None:
    environment = os.environ.copy()
    environment["INVESTOR_DB_PATH"] = str(db_path)
    subprocess.run(
        [sys.executable, "-m", "alembic", action, revision],
        cwd=ROOT,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )


def test_auth_migration_handles_fresh_and_existing_sqlite(tmp_path: Path) -> None:
    fresh_path = tmp_path / "fresh.db"
    alembic(fresh_path, "head")
    fresh = create_engine(f"sqlite:///{fresh_path}")
    assert {"auth_users", "oauth_access_tokens"}.issubset(inspect(fresh).get_table_names())
    fresh.dispose()

    existing_path = tmp_path / "existing.db"
    alembic(existing_path, "0002_connection_config")
    existing = create_engine(f"sqlite:///{existing_path}")
    # 0001 uses current metadata, so remove the new tables to reproduce a real
    # pre-1.1.0 database stamped at 0002.
    with existing.begin() as connection:
        connection.execute(text("DROP TABLE IF EXISTS oauth_access_tokens"))
        connection.execute(text("DROP TABLE IF EXISTS auth_users"))
        connection.execute(text("CREATE TABLE preserved_records (value TEXT NOT NULL)"))
        connection.execute(text("INSERT INTO preserved_records (value) VALUES ('keep-me')"))
    existing.dispose()

    alembic(existing_path, "head")
    upgraded = create_engine(f"sqlite:///{existing_path}")
    assert {"auth_users", "oauth_access_tokens", "preserved_records"}.issubset(
        inspect(upgraded).get_table_names()
    )
    with upgraded.connect() as connection:
        assert connection.scalar(text("SELECT value FROM preserved_records")) == "keep-me"
        assert (
            connection.scalar(text("SELECT version_num FROM alembic_version"))
            == "0018_trailing_stop_indexes"
        )
    upgraded.dispose()


def test_0015_orders_preserve_owners_nested_legs_and_real_fill_times(tmp_path):
    import json

    path = tmp_path / "old-orders.db"
    legacy = create_engine(f"sqlite:///{path}")
    with legacy.begin() as conn:
        conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)"))
        conn.execute(text("INSERT INTO alembic_version VALUES ('0015_decision_and_research')"))
        conn.execute(text("CREATE TABLE auth_users (id INTEGER PRIMARY KEY)"))
        conn.execute(
            text(
                "CREATE TABLE orders (id TEXT PRIMARY KEY, user_id INTEGER, strategy_id TEXT, "
                "symbol TEXT, client_order_id TEXT UNIQUE, filled_qty FLOAT, raw JSON)"
            )
        )
        orders = [
            (
                "entry",
                1,
                2,
                {
                    "order": {
                        "legs": [{"id": "stop"}, {"id": "other"}],
                        "filled_at": "2026-05-01T15:34:11-04:00",
                    }
                },
            ),
            (
                "stop",
                1,
                1,
                {
                    "event": "partial_fill",
                    "timestamp": "2026-05-02T14:30:00Z",
                    "order": {"replaces": "old"},
                },
            ),
            ("other", 2, 1, {"parent_order_id": "entry"}),
            ("take", 1, 1, {"parent_order_id": "entry", "filled_at": "not-a-timestamp"}),
        ]
        for order_id, user_id, filled, raw in orders:
            conn.execute(
                text("INSERT INTO orders VALUES (:id,:user,'s','AAA',:id,:filled,:raw)"),
                {"id": order_id, "user": user_id, "filled": filled, "raw": json.dumps(raw)},
            )
    legacy.dispose()
    alembic(path, "head")
    alembic(path, "head")
    with legacy.connect() as conn:
        rows = {item["id"]: item for item in conn.execute(text("SELECT * FROM orders")).mappings()}
        assert len(rows) == 4 and rows["entry"]["execution_at"].startswith("2026-05-01 19:34:11")
        assert rows["stop"]["execution_at"].startswith("2026-05-02 14:30:00")
        assert rows["stop"]["replaces_id"] == "old" and rows["stop"]["filled_qty"] == 1
        for key in ["stop", "take"]:
            assert rows[key]["parent_order_id"] == "entry" and rows[key]["purpose"] == "protective"
        assert rows["other"]["parent_order_id"] is None
        assert rows["take"]["execution_at"] is None
        assert conn.scalar(text("PRAGMA quick_check")) == "ok"
        assert conn.scalar(text("SELECT count(*) FROM auxiliary_intents")) == 0
    legacy.dispose()


def test_multi_user_migration_assigns_existing_records_to_admin(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy-1.2.db"
    legacy = create_engine(f"sqlite:///{db_path}")
    with legacy.begin() as connection:
        statements = [
            "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)",
            "INSERT INTO alembic_version VALUES ('0003_auth')",
            "CREATE TABLE auth_users (id INTEGER PRIMARY KEY, username VARCHAR(64) NOT NULL, username_normalized VARCHAR(64) NOT NULL UNIQUE, password_hash TEXT NOT NULL, is_active BOOLEAN NOT NULL, failed_login_count INTEGER NOT NULL, locked_until DATETIME, last_login_at DATETIME, created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)",
            "INSERT INTO auth_users VALUES (1,'admin','admin','hash',1,0,NULL,NULL,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
            "CREATE TABLE strategies (id VARCHAR(36) PRIMARY KEY, is_template BOOLEAN NOT NULL)",
            "INSERT INTO strategies VALUES ('template',1),('private',0)",
            "CREATE TABLE backtest_runs (id VARCHAR(36) PRIMARY KEY)",
            "INSERT INTO backtest_runs VALUES ('backtest')",
            "CREATE TABLE signals (id VARCHAR(36) PRIMARY KEY)",
            "INSERT INTO signals VALUES ('signal')",
            "CREATE TABLE orders (id VARCHAR(64) PRIMARY KEY)",
            "INSERT INTO orders VALUES ('order')",
            "CREATE TABLE event_logs (id INTEGER PRIMARY KEY)",
            "INSERT INTO event_logs VALUES (1)",
            "CREATE TABLE risk_settings (id INTEGER PRIMARY KEY)",
            "INSERT INTO risk_settings VALUES (1)",
            "CREATE TABLE engine_state (id INTEGER PRIMARY KEY)",
            "INSERT INTO engine_state VALUES (1)",
            "CREATE TABLE connection_config (id INTEGER PRIMARY KEY)",
            "INSERT INTO connection_config VALUES (1)",
            "CREATE TABLE watchlist (symbol VARCHAR(16) PRIMARY KEY)",
            "INSERT INTO watchlist VALUES ('SPY')",
        ]
        for statement in statements:
            connection.execute(text(statement))
    legacy.dispose()

    alembic(db_path, "head")
    upgraded = create_engine(f"sqlite:///{db_path}")
    with upgraded.connect() as connection:
        assert connection.scalar(text("SELECT role FROM auth_users WHERE id=1")) == "admin"
        assert (
            connection.scalar(text("SELECT owner_user_id FROM strategies WHERE id='private'")) == 1
        )
        assert (
            connection.scalar(text("SELECT owner_user_id FROM strategies WHERE id='template'"))
            is None
        )
        for table in (
            "backtest_runs",
            "signals",
            "orders",
            "event_logs",
            "risk_settings",
            "engine_state",
            "connection_config",
            "watchlist",
        ):
            assert connection.scalar(text(f"SELECT user_id FROM {table} LIMIT 1")) == 1
            assert (
                connection.scalar(text("SELECT version_num FROM alembic_version"))
                == "0018_trailing_stop_indexes"
            )
        assert "filled_qty" in {
            column["name"] for column in inspect(upgraded).get_columns("orders")
        }
        assert "strategy_positions" in inspect(upgraded).get_table_names()
    upgraded.dispose()


def _sqlite_indexes(db_path: Path) -> dict[str, dict[str, str]]:
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT tbl_name, name, sql FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL"
                )
            ).fetchall()
        by_table: dict[str, dict[str, str]] = {}
        for tbl_name, name, sql in rows:
            by_table.setdefault(tbl_name, {})[name] = sql
        return by_table
    finally:
        engine.dispose()


def test_0017_composite_indexes_upgrade_downgrade_and_init_db_parity(tmp_path: Path) -> None:
    from app import models
    from app.database import Base

    assert models.OrderRecord.__table__.metadata is Base.metadata

    expected_new_indexes = {
        "event_logs": {"ix_event_logs_user_created"},
        "signals": {
            "ix_signals_user_created_status",
            "ix_signals_user_strategy_status_symbol",
        },
        "orders": {
            "ix_orders_user_exec_sort",
            "ix_orders_user_scope_exec",
            "ix_orders_user_scope_status_sub",
            "ix_orders_user_symbol",
        },
        "auxiliary_intents": {"ix_auxiliary_intents_user_status_created"},
        "backtest_runs": {"ix_backtest_runs_user_created"},
        "research_studies": {
            "ix_research_studies_user_created",
            "ix_research_studies_user_strategy_created",
        },
    }
    expected_single_indexes = {
        "event_logs": {"ix_event_logs_user_id", "ix_event_logs_created_at"},
        "signals": {"ix_signals_user_id", "ix_signals_strategy_id", "ix_signals_symbol"},
        "orders": {
            "ix_orders_user_id",
            "ix_orders_symbol",
            "ix_orders_status",
            "ix_orders_execution_at",
            "ix_orders_parent_order_id",
        },
        "auxiliary_intents": {"ix_auxiliary_intents_user_id", "ix_auxiliary_intents_status"},
        "backtest_runs": {"ix_backtest_runs_user_id", "ix_backtest_runs_strategy_id"},
        "research_studies": {"ix_research_studies_user_id", "ix_research_studies_strategy_id"},
    }

    # 1. Start from a real 0016_order_safety database without any of the 11 new indexes.
    migrated_path = tmp_path / "migrated.db"
    alembic(migrated_path, "0016_order_safety")
    engine = create_engine(f"sqlite:///{migrated_path}")
    with engine.begin() as conn:
        for names in expected_new_indexes.values():
            for name in names:
                conn.execute(text(f"DROP INDEX IF EXISTS {name}"))
    engine.dispose()

    before = _sqlite_indexes(migrated_path)
    for table, names in expected_new_indexes.items():
        assert names.isdisjoint(before.get(table, {}).keys())

    # 2. Upgrade to head -> all 11 composite/expression indexes created; single-column preserved.
    alembic(migrated_path, "head")
    after_upgrade = _sqlite_indexes(migrated_path)
    for table, names in expected_new_indexes.items():
        assert names <= set(after_upgrade.get(table, {}).keys())
    for table, names in expected_single_indexes.items():
        assert names <= set(after_upgrade.get(table, {}).keys())

    # 3. Downgrade to 0016_order_safety -> all 11 removed; single-column preserved.
    alembic(migrated_path, "0016_order_safety", action="downgrade")
    after_downgrade = _sqlite_indexes(migrated_path)
    for table, names in expected_new_indexes.items():
        assert names.isdisjoint(after_downgrade.get(table, {}).keys())
    for table, names in expected_single_indexes.items():
        assert names <= set(after_downgrade.get(table, {}).keys())

    # 4. Re-upgrade to head cleanly.
    alembic(migrated_path, "head")
    reupgraded = _sqlite_indexes(migrated_path)
    for table, names in expected_new_indexes.items():
        assert names <= set(reupgraded.get(table, {}).keys())

    # 5. Fresh init_db() / Base.metadata.create_all creates the exact same 11 indexes,
    #    and running 0017 upgrade on an init_db() database stamped at 0016 is idempotent.
    init_db_path = tmp_path / "init_db.db"
    init_engine = create_engine(f"sqlite:///{init_db_path}")
    Base.metadata.create_all(bind=init_engine)
    init_engine.dispose()

    init_indexes = _sqlite_indexes(init_db_path)
    for table, names in expected_new_indexes.items():
        assert names <= set(init_indexes.get(table, {}).keys())
        for name in names:
            assert init_indexes[table][name] == reupgraded[table][name]

    alembic(init_db_path, "0016_order_safety", action="stamp")
    alembic(init_db_path, "head")
    post_stamp_indexes = _sqlite_indexes(init_db_path)
    for table, names in expected_new_indexes.items():
        assert names <= set(post_stamp_indexes.get(table, {}).keys())


def test_0018_trailing_stop_indexes_upgrade_downgrade_and_init_db_parity(tmp_path: Path) -> None:
    from app import models
    from app.database import Base

    assert models.OrderRecord.__table__.metadata is Base.metadata

    expected_new_indexes = {
        "orders": {"ix_orders_user_signal_type"},
        "signals": {"ix_signals_user_trailing_intent_status"},
    }

    # 1. Start from a real 0017_composite_indexes database without the 2 new indexes.
    migrated_path = tmp_path / "migrated_0018.db"
    alembic(migrated_path, "0017_composite_indexes")
    engine = create_engine(f"sqlite:///{migrated_path}")
    with engine.begin() as conn:
        for names in expected_new_indexes.values():
            for name in names:
                conn.execute(text(f"DROP INDEX IF EXISTS {name}"))
    engine.dispose()

    before = _sqlite_indexes(migrated_path)
    for table, names in expected_new_indexes.items():
        assert names.isdisjoint(before.get(table, {}).keys())

    # 2. Upgrade to head -> both trailing-stop indexes created.
    alembic(migrated_path, "head")
    after_upgrade = _sqlite_indexes(migrated_path)
    for table, names in expected_new_indexes.items():
        assert names <= set(after_upgrade.get(table, {}).keys())

    # 3. Downgrade to 0017_composite_indexes -> both removed; 0017 indexes preserved.
    alembic(migrated_path, "0017_composite_indexes", action="downgrade")
    after_downgrade = _sqlite_indexes(migrated_path)
    for table, names in expected_new_indexes.items():
        assert names.isdisjoint(after_downgrade.get(table, {}).keys())
    assert "ix_orders_user_symbol" in after_downgrade.get("orders", {})
    assert "ix_signals_user_created_status" in after_downgrade.get("signals", {})

    # 4. Re-upgrade to head cleanly.
    alembic(migrated_path, "head")
    reupgraded = _sqlite_indexes(migrated_path)
    for table, names in expected_new_indexes.items():
        assert names <= set(reupgraded.get(table, {}).keys())

    # 5. Fresh Base.metadata.create_all creates the exact same DDL, and upgrading is idempotent.
    init_db_path = tmp_path / "init_db_0018.db"
    init_engine = create_engine(f"sqlite:///{init_db_path}")
    Base.metadata.create_all(bind=init_engine)
    init_engine.dispose()

    init_indexes = _sqlite_indexes(init_db_path)
    for table, names in expected_new_indexes.items():
        assert names <= set(init_indexes.get(table, {}).keys())
        for name in names:
            assert init_indexes[table][name] == reupgraded[table][name]

    alembic(init_db_path, "0017_composite_indexes", action="stamp")
    alembic(init_db_path, "head")
    post_stamp_indexes = _sqlite_indexes(init_db_path)
    for table, names in expected_new_indexes.items():
        assert names <= set(post_stamp_indexes.get(table, {}).keys())
