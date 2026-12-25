from __future__ import annotations

import json
from datetime import UTC, datetime

from app import api, main
from app.config import Settings
from app.models import EngineState, OrderRecord, Signal, Strategy
from app.services import engine as engine_module
from app.services import portfolio
from app.services.engine import TradingEngine
from sqlalchemy import event
from tests.test_platform_snapshot import Broker, sessions_for

REMOVED_TOP_LEVEL_KEYS = {
    "account",
    "positions",
    "orders",
    "clock",
    "availability",
    "data_errors",
    "snapshot_at",
}

EXPECTED_TOP_LEVEL_KEYS = {
    "connection",
    "portfolio",
    "engine",
    "events",
    "signals",
    "fills",
}


class PopulatedBroker(Broker):
    """Broker stub with multiple positions and open orders for payload sizing tests."""

    def __init__(self, position_count: int = 12, order_count: int = 10):
        positions = []
        total_market_value = 0.0
        for idx in range(position_count):
            symbol = f"SYM{idx:02d}"
            qty = 10 + idx
            price = 100.0 + idx * 5.0
            market_value = qty * price
            total_market_value += market_value
            positions.append(
                {
                    "symbol": symbol,
                    "qty": qty,
                    "side": "long",
                    "avg_entry_price": price - 2.0,
                    "current_price": price,
                    "market_value": market_value,
                    "unrealized_pl": qty * 2.0,
                    "unrealized_plpc": 0.02,
                }
            )
        cash = 50000.0
        equity = cash + total_market_value
        account = {
            "id": "acct-populated",
            "equity": equity,
            "last_equity": equity,
            "cash": cash,
            "buying_power": equity * 2,
        }
        super().__init__(account, account)
        self._positions = positions
        self._orders = [
            {
                "id": f"ord-{idx:02d}",
                "client_order_id": f"qp-order-{idx:02d}",
                "symbol": f"SYM{idx % position_count:02d}",
                "side": "buy" if idx % 2 == 0 else "sell",
                "type": "limit",
                "status": "new",
                "qty": 5 + idx,
                "filled_qty": 0,
                "limit_price": 100.0 + idx,
                "stop_price": None,
                "submitted_at": "2026-12-20T14:30:00Z",
            }
            for idx in range(order_count)
        ]

    def get_positions(self):
        return [dict(item) for item in self._positions]

    def get_orders(self, status="open", limit=100):
        return [dict(item) for item in self._orders]


async def test_dashboard_omits_duplicate_portfolio_keys_and_cuts_payload_size(
    tmp_path, monkeypatch
):
    sessions = sessions_for(tmp_path)
    monkeypatch.setattr(portfolio, "_last_good_equity", {})
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)
    monkeypatch.setattr(api, "SessionLocal", sessions)

    broker = PopulatedBroker(position_count=12, order_count=10)
    broker.connection_status = lambda: {
        "state": "connected",
        "configured": True,
        "connected": True,
        "paper": True,
        "feed": "iex",
    }
    engine = TradingEngine(Settings(_env_file=None), broker)
    now = datetime.now(UTC)
    engine.last_reconciled_at = now

    with sessions() as db:
        db.add(EngineState(user_id=1, status="running", last_heartbeat=now))
        db.commit()

    response = await api.dashboard(broker, engine, 1)

    assert set(response.keys()) == EXPECTED_TOP_LEVEL_KEYS
    assert REMOVED_TOP_LEVEL_KEYS.isdisjoint(response.keys())
    assert response["portfolio"]["status"] == "ok"
    assert len(response["portfolio"]["positions"]) == 12
    assert len(response["portfolio"]["orders"]) == 10

    # Compare deduplicated JSON byte size against the legacy duplicated structure.
    portfolio_snapshot = response["portfolio"]
    legacy_response = {
        **response,
        "account": portfolio_snapshot.get("account"),
        "positions": portfolio_snapshot.get("positions"),
        "orders": portfolio_snapshot.get("orders"),
        "clock": {
            "is_open": portfolio_snapshot["market_open"],
            "next_open": portfolio_snapshot.get("next_open"),
            "next_close": portfolio_snapshot.get("next_close"),
        },
        "availability": {key: "fresh" for key in ("account", "positions", "orders", "clock")},
        "data_errors": {},
        "snapshot_at": portfolio_snapshot["as_of"],
    }

    before_bytes = len(json.dumps(legacy_response, default=str).encode("utf-8"))
    after_bytes = len(json.dumps(response, default=str).encode("utf-8"))
    portfolio_bytes = len(json.dumps(portfolio_snapshot, default=str).encode("utf-8"))

    assert after_bytes < before_bytes
    assert (before_bytes - after_bytes) >= int(portfolio_bytes * 0.85)


async def test_dashboard_deduplicates_strategy_name_query_and_connection_status(
    tmp_path, monkeypatch
):
    sessions = sessions_for(tmp_path)
    monkeypatch.setattr(portfolio, "_last_good_equity", {})
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)
    monkeypatch.setattr(api, "SessionLocal", sessions)

    good = {"equity": 100000, "cash": 81000, "buying_power": 100000}
    broker = Broker(good, good)
    connection_calls = 0

    def tracked_connection_status():
        nonlocal connection_calls
        connection_calls += 1
        return {
            "state": "degraded",
            "configured": True,
            "connected": True,
            "paper": True,
            "health": {
                "failed_operations": [
                    {
                        "operation": "option_bars",
                        "channel": "data",
                        "category": "rate_limit",
                        "at": "2026-12-20T14:30:00Z",
                    }
                ]
            },
        }

    broker.connection_status = tracked_connection_status
    engine = TradingEngine(Settings(_env_file=None), broker)
    now = datetime.now(UTC)
    engine.last_reconciled_at = now

    with sessions() as db:
        db.add(EngineState(user_id=1, status="running", last_heartbeat=now))
        db.add(
            Strategy(
                id="strat-1",
                owner_user_id=1,
                name="Trend Alpha",
                description="test",
                is_template=False,
                enabled=True,
                definition={"symbols": ["SPY"], "timeframe": "15Min"},
            )
        )
        db.add(
            Signal(
                user_id=1,
                unique_key="sig-1",
                strategy_id="strat-1",
                symbol="SPY",
                bar_timestamp=now,
                action="buy",
                price=500.0,
                reason="breakout",
                status="submitted",
                created_at=now,
            )
        )
        db.add(
            OrderRecord(
                id="ord-fill-1",
                client_order_id="client-fill-1",
                user_id=1,
                strategy_id="strat-1",
                symbol="SPY",
                side="buy",
                status="filled",
                filled_qty=5,
                order_type="market",
                filled_avg_price=500.0,
                execution_at=now,
                submitted_at=now,
            )
        )
        db.commit()

    # Pre-populate portfolio snapshot so we measure only dashboard()'s DB read & connection calls.
    await engine.portfolio_snapshot()

    strategy_name_queries: list[str] = []
    db_engine = sessions.kw["bind"]

    def count_queries(_conn, _cursor, statement, _parameters, _context, _executemany):
        normalized = " ".join(statement.lower().split())
        if "select strategies.id, strategies.name from strategies" in normalized:
            strategy_name_queries.append(statement)

    event.listen(db_engine, "before_cursor_execute", count_queries)
    try:
        response = await api.dashboard(broker, engine, 1)
    finally:
        event.remove(db_engine, "before_cursor_execute", count_queries)

    assert connection_calls == 1
    assert len(strategy_name_queries) == 1
    assert response["signals"][0]["strategy_name"] == "Trend Alpha"
    assert response["fills"][0]["strategy_name"] == "Trend Alpha"
    assert response["connection"]["execution_dependencies_ready"] is True
    assert response["engine"]["connection_state"] == "connected"


async def test_dashboard_does_not_requery_strategy_names_when_user_has_no_strategies(
    tmp_path, monkeypatch
):
    sessions = sessions_for(tmp_path)
    monkeypatch.setattr(portfolio, "_last_good_equity", {})
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)
    monkeypatch.setattr(api, "SessionLocal", sessions)

    good = {"equity": 100000, "cash": 81000, "buying_power": 100000}
    broker = Broker(good, good)
    broker.connection_status = lambda: {"state": "connected", "configured": True, "paper": True}
    engine = TradingEngine(Settings(_env_file=None), broker)
    now = datetime.now(UTC)
    engine.last_reconciled_at = now

    with sessions() as db:
        db.add(EngineState(user_id=1, status="paused", last_heartbeat=now))
        db.commit()

    await engine.portfolio_snapshot()

    strategy_name_queries: list[str] = []
    db_engine = sessions.kw["bind"]

    def count_queries(_conn, _cursor, statement, _parameters, _context, _executemany):
        normalized = " ".join(statement.lower().split())
        if "select strategies.id, strategies.name from strategies" in normalized:
            strategy_name_queries.append(statement)

    event.listen(db_engine, "before_cursor_execute", count_queries)
    try:
        response = await api.dashboard(broker, engine, 1)
    finally:
        event.remove(db_engine, "before_cursor_execute", count_queries)

    assert len(strategy_name_queries) == 1
    assert response["fills"] == []


def test_direct_callers_and_openapi_contracts_remain_unchanged(tmp_path):
    sessions = sessions_for(tmp_path)
    good = {"equity": 100000, "cash": 81000, "buying_power": 100000}
    broker = Broker(good, good)
    broker.connection_status = lambda: {"state": "connected", "configured": True, "paper": True}
    engine = TradingEngine(Settings(_env_file=None), broker)
    now = datetime.now(UTC)

    with sessions() as db:
        db.add(EngineState(user_id=1, status="paused", last_heartbeat=now))
        db.add(
            Strategy(
                id="strat-direct",
                owner_user_id=1,
                name="Direct Strategy",
                description="test",
                is_template=False,
                enabled=False,
                definition={"symbols": ["SPY"], "timeframe": "15Min"},
            )
        )
        db.add(
            OrderRecord(
                id="ord-direct",
                client_order_id="client-direct",
                user_id=1,
                strategy_id="strat-direct",
                symbol="SPY",
                side="buy",
                status="filled",
                filled_qty=1,
                order_type="market",
                filled_avg_price=100.0,
                execution_at=now,
                submitted_at=now,
            )
        )
        db.commit()

        conn_payload = api.connection(broker)
        assert conn_payload["state"] == "connected"
        assert conn_payload["execution_dependencies_ready"] is True

        eng_payload = api.engine_status(db, broker, engine, 1)
        assert eng_payload["status"] == "paused"

        fills_payload = api.recent_fills(db, 1)
        assert len(fills_payload) == 1
        assert fills_payload[0]["strategy_name"] == "Direct Strategy"

    schema = main.app.openapi()
    assert "requestBody" not in schema["paths"]["/api/connection"]["get"]
    assert "requestBody" not in schema["paths"]["/api/engine"]["get"]
    assert "requestBody" not in schema["paths"]["/api/dashboard"]["get"]
