import asyncio
from datetime import UTC, datetime, timedelta

from app import api
from app.config import Settings
from app.models import EngineState, EventLog, ExecutionIncident, OrderRecord, StrategyPosition
from app.services import engine as engine_module
from app.services import portfolio
from app.services.engine import TradingEngine
from sqlalchemy import select
from tests.test_platform_snapshot import Broker, sessions_for


def test_large_internally_consistent_jump_and_wrong_user_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(portfolio, "_last_good_equity", {})
    sessions = sessions_for(tmp_path)
    good = {"id": "a", "equity": 100000, "cash": 81000, "buying_power": 100000}
    jump = {"id": "a", "equity": 300000, "cash": 281000, "buying_power": 100000}
    with sessions() as db:
        assert portfolio.build_portfolio(Broker(good, good), db, 1)["status"] == "ok"
        result = portfolio.build_portfolio(Broker(jump, jump), db, 1)
        assert result["status"] == "suspect" and "account" not in result
        assert portfolio.build_portfolio(Broker(jump, jump), db, 2)["status"] == "ok"
        switched = {**jump, "id": "b"}
        assert portfolio.build_portfolio(Broker(switched, switched), db, 1)["status"] == "ok"
        wrong_power = {**good, "buying_power": 600000}
        assert (
            portfolio.build_portfolio(Broker(wrong_power, wrong_power), db, 1)["status"]
            == "suspect"
        )
        db.add(StrategyPosition(strategy_id="s", user_id=1, symbol="QQQ", qty=1))
        db.commit()
        assert portfolio.build_portfolio(Broker(good, good), db, 1)["status"] == "suspect"


async def test_contradictory_position_does_not_pollute_daily_risk_baseline(tmp_path, monkeypatch):
    sessions = sessions_for(tmp_path)
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)
    good = {"equity": 100000, "cash": 81000, "buying_power": 100000}
    broker = Broker(good, good)
    engine = TradingEngine(Settings(_env_file=None), broker)
    with sessions() as db:
        db.add(EngineState(user_id=1, status="running"))
        db.commit()
    positions = broker.get_positions()
    assert await engine._refresh_risk_equity_snapshot(good, positions)
    positions[0]["current_price"] = 100
    assert not await engine._refresh_risk_equity_snapshot(dict(good, equity=300000), positions)
    assert "账户快照" in engine._entry_freeze("SPY", [], positions)
    with sessions() as db:
        assert db.scalar(select(EngineState.daily_high_equity)) == 100000
    assert await engine._refresh_risk_equity_snapshot(good, broker.get_positions())
    assert not engine.account_snapshot_issue


async def test_monitor_and_dashboard_share_safe_snapshot(tmp_path, monkeypatch):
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
        db.add(EngineState(user_id=1, status="running", last_heartbeat=now))
        db.add(
            ExecutionIncident(
                user_id=1,
                symbol="SPY",
                status="active",
                reason="open",
                updated_at=now - timedelta(days=5),
            )
        )
        for index in range(12):
            db.add(
                ExecutionIncident(
                    user_id=1, symbol=f"SYM{index}", status="contained", reason="closed"
                )
            )
        db.add(ExecutionIncident(user_id=2, symbol="OTHER", status="active", reason="private"))
        db.commit()
        dashboard, monitor, snapshot = await asyncio.gather(
            api.dashboard(db, broker, engine, 1),
            api.monitoring_summary(True, broker, engine, 1),
            api.portfolio(engine),
        )
        assert snapshot["status"] == "ok" and "_raw" not in snapshot
        assert (
            dashboard["portfolio"]["snapshot_id"]
            == monitor["snapshot_id"]
            == snapshot["snapshot_id"]
        )
        assert dashboard["account"] == snapshot["account"]
        assert [item["symbol"] for item in monitor["incidents"]] == ["SPY"]
        assert monitor["engine"]["accepting_new_orders"] is False
        assert monitor["version"] == api.health()["version"]
        assert monitor["trading_date_et"] == now.astimezone(api.ET).date()
        assert not db.scalar(select(EventLog.id))


def test_old_order_updates_do_not_displace_newer_executions(tmp_path):
    with sessions_for(tmp_path)() as db:
        now = datetime.now(UTC)
        db.add_all(
            [
                OrderRecord(
                    id=f"record-{index}",
                    client_order_id=f"client-{index}",
                    user_id=1,
                    strategy_id="s",
                    symbol="SPY",
                    side="sell",
                    status="filled",
                    filled_qty=1,
                    order_type="stop",
                    filled_avg_price=100,
                    updated_at=now + timedelta(minutes=index),
                    execution_at=now - timedelta(minutes=index),
                )
                for index in range(50)
            ]
        )
        db.commit()
        records = api.recent_fills(db, 1, limit=5)
        assert [row["order_id"] for row in records] == [f"record-{index}" for index in range(5)]
        assert all(row["time_confirmed"] and row["label"] == "止损" for row in records)


def test_status_and_actual_gate_agree_when_quote_or_asset_unavailable():
    for channel, operation in [
        ("data", "latest_quotes"),
        ("trading", "asset"),
        ("data", "option_bars"),
    ]:
        health = {
            "state": "degraded",
            "health": {"failed_operations": [{"channel": channel, "operation": operation}]},
        }
        assert api.operational_engine_status("running", health)[
            1
        ] == TradingEngine._accepting_new_orders(health)
        broker = Broker({}, {})
        broker.connection_status = lambda current_health=health: current_health
        view = api.connection(broker)
        assert view["execution_dependencies_ready"] is (operation == "option_bars")
        assert view["operation_issues"][0]["operation"] == operation


async def test_slow_and_failed_api_requests_are_traceable_without_payloads(monkeypatch, caplog):
    from types import SimpleNamespace

    from app import main
    from starlette.requests import Request
    from starlette.responses import JSONResponse

    ticks = iter([0, 3.6, 4, 4.1])
    monkeypatch.setattr(main, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    request = Request(
        {"type": "http", "path": "/api/health", "headers": [], "query_string": b"token=secret"}
    )

    async def slow(_):
        return JSONResponse(api.health())

    async def failed(_):
        raise ValueError("token=secret")

    for call, expected in [(slow, 200), (failed, 500)]:
        response = await main.oauth_session_auth(request, call)
        assert response.status_code == expected
        assert response.headers["X-Request-ID"] in caplog.text
        assert "no-store" in response.headers["Cache-Control"]
        assert "secret" not in caplog.text
    assert "duration_ms=3600" in caplog.text
    assert api.health()["version"] == main.app.version


def test_restart_recovers_json_null_but_never_reopens_saved_report(tmp_path):
    from app.main import recover_interrupted_studies
    from app.models import ResearchStudy

    now = datetime.now(UTC)
    with sessions_for(tmp_path)() as db:
        for key, status, report in [
            ("a", "training", None),
            ("b", "evaluating", None),
            ("c", "evaluating", {"saved": True}),
        ]:
            db.add(
                ResearchStudy(
                    id=key,
                    user_id=1,
                    strategy_id="s",
                    status=status,
                    report=report,
                    train_start=now,
                    train_end=now,
                    oos_end=now,
                )
            )
        db.commit()
        db.expire_all()
        recover_interrupted_studies(db)
        db.commit()
        assert [db.get(ResearchStudy, key).status for key in "abc"] == [
            "exploring",
            "frozen",
            "evaluated",
        ]


async def test_lightweight_monitor_after_restart_uses_durable_protection_and_active_ownership(
    tmp_path, monkeypatch
):
    from app.models import AuxiliaryIntent
    from app.services.order_state import account_scope

    sessions = sessions_for(tmp_path)
    monkeypatch.setattr(api, "SessionLocal", sessions)
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)
    broker = Broker({}, {})
    broker.connection_status = lambda: {"state": "connected", "paper": True}
    broker.get_account = lambda: (_ for _ in ()).throw(
        AssertionError("no broker reads in lightweight mode")
    )
    engine = TradingEngine(Settings(_env_file=None), broker)
    with sessions() as db:
        db.add(EngineState(user_id=1, status="paused"))
        db.add(StrategyPosition(user_id=1, strategy_id="s", symbol="AAA", qty=2))
        for symbol, account in [
            ("AAA", account_scope(broker)),
            ("BBB", account_scope(broker)),
            ("CCC", "old-account"),
        ]:
            db.add(
                AuxiliaryIntent(
                    client_order_id=symbol,
                    user_id=1,
                    strategy_id="s",
                    symbol=symbol,
                    qty=2,
                    account_scope=account,
                    purpose="protective",
                    status="review_required",
                    details={"stop_price": 101, "bid": 100},
                )
            )
        db.commit()
    snapshot = await api.monitoring_summary(False, broker, engine, 1)
    assert snapshot["portfolio"] is None and snapshot["engine"]["blocked_symbols"] == ["AAA"]
    assert [row["bid"] for row in snapshot["engine"]["protection_reviews"]] == [100]
    with sessions() as db:
        db.scalar(select(StrategyPosition)).qty = 0
        db.commit()
    assert not (await api.monitoring_summary(False, broker, engine, 1))["engine"]["blocked_symbols"]
