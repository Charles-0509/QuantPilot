import importlib.util
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.database import Base
from app.models import EngineState, OrderRecord
from app.services import auxiliary, fill_audit, order_state
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

spec = importlib.util.spec_from_file_location(
    "paper_audit", Path(__file__).resolve().parents[2] / "scripts/audit-paper-fills.py"
)
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)
START = datetime(2026, 12, 1, tzinfo=UTC)
END = datetime(2026, 12, 4, tzinfo=UTC)


def sample():
    batches = []
    orders = []
    for index in range(47):
        side = "buy" if index < 22 else "sell"
        qty = (109 if index == 0 else 110) if side == "buy" else (106 if index == 22 else 90)
        order = {
            "id": f"ord-{index}",
            "symbol": "SGOV",
            "client_order_id": f"qp-sweep-{side}-{index:016x}",
            "side": side,
            "submitted_at": START.isoformat(),
            "qty": qty,
            "filled_qty": qty,
            "type": "market",
            "time_in_force": "day",
            "status": "filled",
            "filled_avg_price": "100",
            "filled_at": START.isoformat(),
        }
        orders.append(order)
        for part in [1, 2, qty - 3]:
            batches.append(
                {
                    "id": f"fill-{len(batches)}",
                    "order_id": order["id"],
                    "symbol": "SGOV",
                    "side": side,
                    "qty": str(part),
                    "transaction_time": START.isoformat(),
                }
            )

    def read(path, data):
        if path == "/orders":
            return orders
        assert path == "/account/activities/FILL"
        return batches[:100] if "page_token" not in data else batches[99:]

    return SimpleNamespace(
        paper=True,
        broker_name="alpaca",
        configured=True,
        trading=SimpleNamespace(get=read),
        get_positions_fresh=lambda: [{"symbol": "SGOV", "qty": "153"}],
        get_clock=lambda: {"is_open": False},
        get_open_orders_fresh=lambda: [],
    )


def test_fill_pagination_and_cash_import_are_idempotent():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, autoflush=False, expire_on_commit=False)
    broker = sample()
    fills = fill_audit.read_fills(broker, START, END)
    assert len(fills) == 141
    history = audit.verified_cash_orders(broker, "SGOV", START, END, fills)
    assert len(history) == 47
    with sessions() as db:
        db.add(EngineState(user_id=1, status="paused"))
        db.commit()
        report = fill_audit.audit_fills(db, 1, broker, fills, START, END, history)
        assert db.scalar(select(func.count()).select_from(OrderRecord)) == 0
        assert report["symbols"][0]["cash_management"] == 153
        assert report["symbols"][0]["difference"] == 0
        assert audit.import_cash(db, 1, broker, history, report) == 47
        assert audit.import_cash(db, 1, broker, history, report) == 0
        assert auxiliary.owned_cash(db, 1, order_state.account_scope(broker), "SGOV") == 153
        broker.get_positions_fresh = lambda: [{"symbol": "SGOV", "qty": "163"}]
        mixed = fill_audit.audit_fills(db, 1, broker, fills, START, END, history)
        with pytest.raises(ValueError, match="存量"):
            audit.import_cash(db, 1, broker, history, mixed)


def test_incomplete_activity_pages_and_live_accounts_are_refused():
    broker = sample()
    broker.paper = False
    with pytest.raises(ValueError, match="模拟账户"):
        fill_audit.read_fills(broker, START, END)
    broker.paper = True
    fills = fill_audit.read_fills(broker, START, END)
    with pytest.raises(ValueError, match="分笔"):
        audit.verified_cash_orders(broker, "SGOV", START, END, fills[:-1])
    broker.trading.get = lambda path, data: fills[:100]
    with pytest.raises(ValueError, match="分页"):
        fill_audit.read_fills(broker, START, END)


def test_partial_history_or_offsetting_unknown_orders_cannot_establish_cash_ownership():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    broker = sample()
    fills = fill_audit.read_fills(broker, START, END)
    history = audit.verified_cash_orders(broker, "SGOV", START, END, fills)
    with sessionmaker(engine, autoflush=False)() as db:
        db.add(EngineState(user_id=1, status="paused"))
        db.commit()
        for side in ["buy", "sell"]:
            fills.append(dict(fills[0], id=side, order_id="external-" + side, side=side))
        report = fill_audit.audit_fills(db, 1, broker, fills, START, END, history)
        assert not report["symbols"][0]["difference"]
        with pytest.raises(ValueError, match="存量"):
            audit.import_cash(db, 1, broker, history, report)
        broker.get_clock = lambda: {}
        with pytest.raises(ValueError, match="休市"):
            audit.import_cash(db, 1, broker, history, report)
        assert db.scalar(select(func.count()).select_from(OrderRecord)) == 0
