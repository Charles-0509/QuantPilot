"""Unit tests for inline single-order cancel, single-position close, and IBKR close_position."""

from __future__ import annotations

import asyncio

import pytest
from app.api import get_engine, router
from app.config import Settings
from app.database import Base
from app.models import EngineState, OrderRecord, RiskAction, Signal, Strategy
from app.services import engine as engine_module
from app.services.engine import TradingEngine
from app.services.ibkr_service import IBKRError, IBKRService
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker


class MockAlpacaBroker:
    broker_name = "alpaca"
    configured = True
    paper = True

    def __init__(self) -> None:
        self.orders = [
            {
                "id": "ord-aapl-1",
                "client_order_id": "manual-aapl",
                "symbol": "AAPL",
                "side": "buy",
                "type": "limit",
                "qty": "50",
                "filled_qty": "0",
                "status": "new",
            },
            {
                "id": "ord-nvda-parent",
                "client_order_id": "qp-b-nvda",
                "symbol": "NVDA",
                "side": "buy",
                "type": "market",
                "qty": "20",
                "filled_qty": "20",
                "status": "filled",
                "legs": [
                    {
                        "id": "ord-nvda-sl",
                        "client_order_id": "qp-p-nvda-sl",
                        "symbol": "NVDA",
                        "side": "sell",
                        "type": "stop",
                        "qty": "20",
                        "filled_qty": "0",
                        "status": "new",
                    },
                    {
                        "id": "ord-nvda-tp",
                        "client_order_id": "qp-p-nvda-tp",
                        "symbol": "NVDA",
                        "side": "sell",
                        "type": "limit",
                        "qty": "20",
                        "filled_qty": "0",
                        "status": "new",
                    },
                ],
            },
            {
                "id": "ord-msft-1",
                "client_order_id": "manual-msft",
                "symbol": "MSFT",
                "side": "buy",
                "type": "limit",
                "qty": "30",
                "filled_qty": "0",
                "status": "new",
            },
        ]
        self.positions = [
            {"symbol": "NVDA", "qty": "20"},
            {"symbol": "AAPL", "qty": "50"},
        ]
        self.cancel_calls: list[str] = []
        self.close_position_calls: list[str] = []

    def stop_streams(self) -> None:
        return None

    def get_open_orders_fresh(self) -> list[dict]:
        result = []
        for order in self.orders:
            open_legs = [
                dict(leg)
                for leg in order.get("legs", [])
                if leg["status"] not in {"filled", "canceled"}
            ]
            if order["status"] not in {"filled", "canceled"} or open_legs:
                result.append(dict(order, legs=open_legs))
        return result

    def get_orders(self, status: str = "all") -> list[dict]:
        return self.get_open_orders_fresh()

    def get_order_by_id(self, order_id: str) -> dict | None:
        return next(
            (row for row in TradingEngine._flatten_orders(self.orders) if row["id"] == order_id),
            None,
        )

    def get_positions_fresh(self) -> list[dict]:
        return [dict(item) for item in self.positions]

    get_positions = get_positions_fresh

    def cancel_order(self, order_id: str) -> None:
        self.cancel_calls.append(order_id)
        for order in self.orders:
            if order["id"] == order_id:
                order["status"] = "canceled"
                for leg in order.get("legs", []):
                    leg["status"] = "canceled"
            for leg in order.get("legs", []):
                if leg["id"] == order_id:
                    leg["status"] = "canceled"

    def close_position(self, symbol: str) -> dict:
        target = symbol.upper()
        self.close_position_calls.append(target)
        for order in self.orders:
            if order["symbol"] == target:
                if order["status"] not in {"filled", "canceled"}:
                    order["status"] = "canceled"
                for leg in order.get("legs", []):
                    if leg["status"] not in {"filled", "canceled"}:
                        leg["status"] = "canceled"
        self.positions = [p for p in self.positions if p["symbol"] != target]
        return {"id": f"close-{target.lower()}", "symbol": target, "side": "sell", "status": "new"}


def _build_engine(tmp_path, monkeypatch, broker=None):
    database_engine = create_engine(f"sqlite:///{tmp_path / 'inline_actions.db'}")
    Base.metadata.create_all(database_engine)
    sessions = sessionmaker(bind=database_engine, expire_on_commit=False)
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)

    async def no_broadcast(*_args, **_kwargs):
        return None

    monkeypatch.setattr(engine_module.websocket_manager, "broadcast", no_broadcast)
    broker = broker or MockAlpacaBroker()
    engine = TradingEngine(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")),
        broker,
        user_id=1,
    )
    with sessions() as db:
        db.add(EngineState(user_id=1, status="running", reason="test"))
        db.add(
            Strategy(
                id="strat-1",
                owner_user_id=1,
                name="动量突破策略",
                definition={
                    "name": "动量突破策略",
                    "symbols": ["NVDA", "AAPL"],
                    "entry": {"children": []},
                    "exit": {"children": []},
                    "order": {"stop_loss": {"value": 2}, "take_profit": {"value": 4}},
                },
                enabled=True,
            )
        )
        db.add(
            Signal(
                id="sig-1",
                user_id=1,
                unique_key="sig-1",
                strategy_id="strat-1",
                symbol="NVDA",
                bar_timestamp=engine_module.datetime.now(engine_module.UTC),
                action="buy",
                price=130.0,
                status="submitted",
            )
        )
        db.add(
            OrderRecord(
                id="ord-nvda-sl",
                user_id=1,
                client_order_id="qp-p-nvda-sl",
                strategy_id="strat-1",
                signal_id="sig-1",
                symbol="NVDA",
                side="sell",
                order_type="stop",
                qty=20,
                status="new",
                filled_qty=0,
                raw={"parent_order_id": "ord-nvda-parent"},
            )
        )
        db.commit()
    return engine, broker, sessions


def _build_ibkr_service(
    monkeypatch, tmp_path, *, positions, orders, keep_orders_after_cancel=False
):
    service = IBKRService(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "ibkr.db")),
        account_id="DU123",
    )
    state = {
        "orders": list(orders),
        "positions": list(positions),
        "deleted": [],
        "submitted": [],
    }

    def request(method, path, **kwargs):
        if path == "/iserver/auth/status":
            return {"authenticated": True, "connected": True, "competing": False}
        if path == "/iserver/accounts":
            return {"isPaper": True, "selectedAccount": "DU123", "accounts": ["DU123"]}
        if path == "/portfolio/accounts":
            return [{"accountId": "DU123", "currency": "USD"}]
        if path == "/iserver/account/orders":
            return {"orders": list(state["orders"])}
        if method == "DELETE" and path.startswith("/iserver/account/DU123/order/"):
            raw_id = path.rsplit("/", 1)[-1]
            state["deleted"].append(raw_id)
            if not keep_orders_after_cancel:
                state["orders"] = [o for o in state["orders"] if str(o["orderId"]) != raw_id]
            return {"order_id": raw_id, "msg": "Request was submitted"}
        if path == "/portfolio/DU123/positions/0":
            return list(state["positions"])
        if path == "/iserver/secdef/search":
            symbol = kwargs.get("params", {}).get("symbol", "AAPL")
            return [{"symbol": symbol, "conid": 265598, "sections": [{"secType": "STK"}]}]
        if path == "/iserver/contract/265598/info":
            return {"symbol": "AAPL", "con_id": 265598, "currency": "USD", "instrument_type": "STK"}
        if method == "POST" and path == "/iserver/account/DU123/orders":
            state["submitted"].append(kwargs.get("payload"))
            return [{"order_id": "999", "order_status": "Submitted"}]
        raise AssertionError((method, path, kwargs))

    monkeypatch.setattr(service, "_request", request)
    return service, state


def test_cancel_single_order_cancels_only_target_and_writes_risk_action(tmp_path, monkeypatch):
    engine, broker, sessions = _build_engine(tmp_path, monkeypatch)

    result = asyncio.run(
        engine.cancel_single_order(
            "ord-nvda-sl",
            reason="用户手动撤单",
            expected=engine.control_context,
        )
    )

    assert broker.cancel_calls == ["ord-nvda-sl"]
    assert result["order_id"] == "ord-nvda-sl"
    assert result["risk_action_id"] is not None
    assert [item["order_id"] for item in result["cancelled"]] == ["ord-nvda-sl"]
    # Other open orders remain untouched
    kept_ids = {item["order_id"] for item in result["kept"]}
    assert {"ord-aapl-1", "ord-nvda-tp", "ord-msft-1"} <= kept_ids

    with sessions() as db:
        action = db.get(RiskAction, result["risk_action_id"])
        assert action is not None
        assert action.kind == "single_order_cancel"
        assert action.scope == "order"
        assert action.details["order_id"] == "ord-nvda-sl"


def test_close_single_position_cancels_symbol_orders_and_writes_risk_action(tmp_path, monkeypatch):
    engine, broker, sessions = _build_engine(tmp_path, monkeypatch)

    result = asyncio.run(
        engine.close_single_position(
            "nvda",
            reason="用户手动平仓",
            expected=engine.control_context,
        )
    )

    assert broker.close_position_calls == ["NVDA"]
    assert result["symbol"] == "NVDA"
    assert result["order"]["id"] == "close-nvda"
    assert result["risk_action_id"] is not None
    # Unrelated symbol orders and positions remain intact
    remaining_open_symbols = {o["symbol"] for o in broker.get_open_orders_fresh()}
    assert remaining_open_symbols == {"AAPL", "MSFT"}
    assert [p["symbol"] for p in broker.positions] == ["AAPL"]

    with sessions() as db:
        action = db.get(RiskAction, result["risk_action_id"])
        assert action is not None
        assert action.kind == "single_position_close"
        assert action.scope == "position"
        assert action.status == "completed"
        assert action.details["symbol"] == "NVDA"


def test_ibkr_close_position_cancels_symbol_orders_and_submits_exit(monkeypatch, tmp_path):
    service, state = _build_ibkr_service(
        monkeypatch,
        tmp_path,
        positions=[
            {"contractDesc": "AAPL", "position": 25, "avgCost": 180.0, "mktPrice": 190.0},
            {"contractDesc": "NVDA", "position": 10, "avgCost": 120.0, "mktPrice": 130.0},
        ],
        orders=[
            {
                "orderId": 101,
                "acct": "DU123",
                "ticker": "AAPL",
                "side": "SELL",
                "orderType": "STP",
                "totalSize": 25,
                "filledQuantity": 0,
                "status": "Submitted",
            },
            {
                "orderId": 102,
                "acct": "DU123",
                "ticker": "NVDA",
                "side": "SELL",
                "orderType": "STP",
                "totalSize": 10,
                "filledQuantity": 0,
                "status": "Submitted",
            },
        ],
    )

    outcome = service.close_position("aapl")

    assert state["deleted"] == ["101"]
    assert len(state["orders"]) == 1 and state["orders"][0]["orderId"] == 102
    assert len(state["submitted"]) == 1
    ticket = state["submitted"][0]["orders"][0]
    assert ticket["ticker"] == "AAPL"
    assert ticket["side"] == "SELL"
    assert ticket["quantity"] == 25.0
    assert outcome["id"] == "ibkr:DU123:999"


def test_ibkr_close_position_rejects_short_position(monkeypatch, tmp_path):
    service, state = _build_ibkr_service(
        monkeypatch,
        tmp_path,
        positions=[
            {"contractDesc": "AAPL", "position": -15, "avgCost": 180.0, "mktPrice": 190.0},
        ],
        orders=[
            {
                "orderId": 101,
                "acct": "DU123",
                "ticker": "AAPL",
                "side": "BUY",
                "orderType": "STP",
                "totalSize": 15,
                "filledQuantity": 0,
                "status": "Submitted",
            }
        ],
    )

    with pytest.raises(IBKRError, match="当前接入仅支持多头平仓，账户存在空头，请在IBKR处理"):
        service.close_position("AAPL")

    assert state["submitted"] == []
    assert state["deleted"] == []


def test_ibkr_close_position_rejects_unconfirmed_cancel(monkeypatch, tmp_path):
    service, state = _build_ibkr_service(
        monkeypatch,
        tmp_path,
        positions=[
            {"contractDesc": "AAPL", "position": 10, "avgCost": 180.0, "mktPrice": 190.0},
        ],
        orders=[
            {
                "orderId": 201,
                "acct": "DU123",
                "ticker": "AAPL",
                "side": "SELL",
                "orderType": "STP",
                "totalSize": 10,
                "filledQuantity": 0,
                "status": "Submitted",
            },
        ],
        keep_orders_after_cancel=True,
    )

    with pytest.raises(IBKRError, match="撤单尚未确认"):
        service.close_position("AAPL")

    assert state["deleted"] == ["201"]
    assert state["submitted"] == []


def test_api_inline_cancel_and_close_routes_validate_control_context(tmp_path, monkeypatch):
    engine, broker, sessions = _build_engine(tmp_path, monkeypatch)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_engine] = lambda: engine
    client = TestClient(app)

    wrong_context = "0" * 32
    resp = client.post(
        "/api/orders/ord-aapl-1/cancel",
        json={"reason": "撤单测试", "control_context": wrong_context},
    )
    assert resp.status_code == 409
    assert broker.cancel_calls == []

    resp = client.post(
        "/api/positions/NVDA/close",
        json={"reason": "平仓测试", "control_context": wrong_context},
    )
    assert resp.status_code == 409
    assert broker.close_position_calls == []

    # Valid control_context succeeds
    ok_cancel = client.post(
        "/api/orders/ord-aapl-1/cancel",
        json={"reason": "撤单测试", "control_context": engine.control_context},
    )
    assert ok_cancel.status_code == 200
    body = ok_cancel.json()
    assert body["order_id"] == "ord-aapl-1"
    assert isinstance(body["risk_action_id"], int)

    ok_close = client.post(
        "/api/positions/NVDA/close",
        json={"reason": "平仓测试", "control_context": engine.control_context},
    )
    assert ok_close.status_code == 200
    close_body = ok_close.json()
    assert close_body["symbol"] == "NVDA"
    assert close_body["order"]["id"] == "close-nvda"
    assert isinstance(close_body["risk_action_id"], int)

    with sessions() as db:
        actions = db.scalars(select(RiskAction).order_by(RiskAction.id)).all()
        assert [a.kind for a in actions] == ["single_order_cancel", "single_position_close"]


def test_api_close_position_surfaces_ibkr_short_rejection(tmp_path, monkeypatch):
    ibkr_service, _ = _build_ibkr_service(
        monkeypatch,
        tmp_path,
        positions=[
            {"contractDesc": "AAPL", "position": -10, "avgCost": 180.0, "mktPrice": 190.0},
        ],
        orders=[],
    )
    engine, _, _ = _build_engine(tmp_path, monkeypatch, broker=ibkr_service)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_engine] = lambda: engine
    client = TestClient(app)

    resp = client.post(
        "/api/positions/AAPL/close",
        json={"reason": "尝试平空", "control_context": engine.control_context},
    )
    assert resp.status_code == 503
    assert "当前接入仅支持多头平仓，账户存在空头，请在IBKR处理" in resp.json()["detail"]
