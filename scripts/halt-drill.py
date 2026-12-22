#!/usr/bin/env python3
"""Bounded Alpaca Paper drill for checklist 01: a circuit breaker keeps protections.

Run inside the application container, during regular hours, with explicit user
authorization.  The drill uses one symbol that no strategy trades and 1 share:

  start    A: a manual GTC limit buy far below the market (not a QuantPilot order)
           B: a strategy GTC limit bracket entry far below the market (stays unfilled)
           C: a strategy market bracket entry that fills (1 share, stop/take +-3%)
  trigger  runs the automatic circuit breaker (``halt_new_risk``) and verifies:
           A still open, B cancelled, C's stop/take legs still open, protection 1/1
  finish   cancels A, closes C (cancel legs, sell 1 share), restores the engine to
           its previous running state through the API, leaves the drill strategy
           disabled for the audit trail.

Strategy orders go through the engine's normal reconciliation (pending signal +
``known_remote_order``) so ownership, legs and the ledger are recorded exactly as in
production.  start/trigger/finish need --execute; check and status are read-only.
"""

import argparse
import asyncio
import hashlib
import importlib.util
import json
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config import get_settings  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.models import (  # noqa: E402
    EngineState,
    ExecutionIncident,
    OrderRecord,
    RiskAction,
    Signal,
    Strategy,
    StrategyPosition,
)
from app.services import execution_scope, order_state  # noqa: E402
from sqlalchemy import select  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "paper_validation", ROOT / "scripts" / "paper-validation.py"
)
_base = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_base)
api_session, broker, save, utc = _base.api_session, _base.broker, _base.save, _base.utc

CANDIDATES = ["DIA", "IWM", "XLF", "XLE", "KO", "PFE", "T", "F"]
MAX_NOTIONAL = 1000.0
UNRESOLVED = ("pending_submission", "pending_reconciliation")


def client_id(prefix: str, run_id: str, label: str) -> str:
    return f"{prefix}-" + hashlib.sha256(f"drill:{run_id}:{label}".encode()).hexdigest()[:40]


def open_orders(alpaca) -> list[dict]:
    from app.services.engine import TradingEngine

    return TradingEngine._flatten_orders(alpaca.get_open_orders_fresh())


def preflight(alpaca, user_id: int, *, require_open: bool = True) -> dict:
    if getattr(alpaca, "broker_name", "alpaca") != "alpaca" or not getattr(alpaca, "paper", True):
        raise RuntimeError("演练只获授权使用 Alpaca Paper")
    clock = alpaca.get_clock()
    now = datetime.now(UTC)
    if require_open and (
        not clock.get("is_open") or utc(clock["next_close"]) - now < timedelta(minutes=35)
    ):
        raise RuntimeError("需要常规开盘且距收盘至少35分钟")
    held = {str(p.get("symbol", "")).upper() for p in alpaca.get_positions_fresh()}
    orders = open_orders(alpaca)
    busy = held | {str(o.get("symbol", "")).upper() for o in orders}
    with SessionLocal() as db:
        used = set()
        for strategy in db.scalars(
            select(Strategy).where(
                Strategy.owner_user_id == user_id, Strategy.is_template.is_(False)
            )
        ).all():
            used.update(s.upper() for s in (strategy.definition or {}).get("symbols", []))
        pending = db.scalar(
            select(Signal.id).where(Signal.user_id == user_id, Signal.status.in_(UNRESOLVED))
        )
        incident = db.scalar(
            select(ExecutionIncident.id).where(
                ExecutionIncident.user_id == user_id, ExecutionIncident.status == "active"
            )
        )
        open_action = db.scalar(
            select(RiskAction.id).where(
                RiskAction.user_id == user_id, RiskAction.status == "pending_reconciliation"
            )
        )
        roles, _owners, _configured = _engine(alpaca, user_id)._known_order_roles()
    if pending or incident or open_action:
        raise RuntimeError("存在待对账信号、活动隔离或待对账的风控处置，先处理后再演练")
    symbol, price = None, 0.0
    for candidate in (s for s in CANDIDATES if s not in used and s not in busy):
        price = reference_price(alpaca, candidate)
        if 0 < price <= MAX_NOTIONAL:
            symbol = candidate
            break
    if symbol is None:
        raise RuntimeError("没有可用的演练标的（候选标的被策略或持仓占用，或单股超过上限）")
    other_entries = [
        execution_scope.summarize(o, execution_scope.order_role(o, roles))
        for o in orders
        if execution_scope.cancel_on_halt(execution_scope.order_role(o, roles))
    ]
    return {"clock": clock, "symbol": symbol, "price": price, "other_entries": other_entries}


def reference_price(alpaca, symbol: str) -> float:
    """Ask during the session; bid or the last daily close when the book is empty."""
    quote = (alpaca.get_latest_quotes([symbol]) or {}).get(symbol) or {}
    price = float(quote.get("ask_price") or quote.get("bid_price") or 0)
    if price <= 0:
        frame = alpaca.recent_bars([symbol], "1Day", 5).get(symbol)
        price = float(frame["close"].iloc[-1]) if frame is not None and not frame.empty else 0.0
    return price


def _engine(alpaca, user_id: int):
    from app.services.engine import TradingEngine

    return TradingEngine(get_settings(), alpaca, user_id=user_id)


def submit_tracked(alpaca, run: dict, strategy_id: str, label: str, action: str, **order) -> dict:
    """Persist a pending signal, submit, and hand the broker answer to reconciliation."""
    prefix = {"buy": "qp-b", "sell": "qp-s"}[action]
    cid = client_id(prefix, run["run_id"], label)
    now = datetime.now(UTC)
    payload = {
        "intent_version": 1,
        "client_order_id": cid,
        "side": order.get("side", "buy" if action == "buy" else "sell"),
        "qty": order["qty"],
        "order_type": order.get("order_type", "market"),
        "drill": run["run_id"],
        # Keep reconciliation from declaring the order missing before submit returns.
        "next_attempt_at": (now + timedelta(seconds=90)).isoformat(),
    }
    with SessionLocal() as db:
        signal = Signal(
            user_id=run["user_id"],
            unique_key=f"drill:{run['run_id']}:{label}",
            strategy_id=strategy_id,
            symbol=run["symbol"],
            bar_timestamp=now,
            action=action,
            price=run["price"],
            reason=f"熔断演练 {label}",
            status="pending_reconciliation",
            payload=payload,
        )
        db.add(signal)
        db.commit()
        signal_id = signal.id
    if action == "buy":
        remote = alpaca.submit_entry_order(
            symbol=run["symbol"],
            qty=order["qty"],
            notional=None,
            order_type=order.get("order_type", "market"),
            time_in_force=order["tif"],
            client_order_id=cid,
            limit_price=order.get("limit_price"),
            stop_price=order.get("stop_price"),
            take_price=order.get("take_price"),
        )
    else:
        remote = alpaca.submit_exit_order(run["symbol"], order["qty"], cid)
    with SessionLocal() as db:
        signal = db.get(Signal, signal_id)
        signal.payload = {**signal.payload, "known_remote_order": remote}
        db.commit()
    return {"signal_id": signal_id, "client_order_id": cid, "order_id": str(remote.get("id") or "")}


def wait_for(predicate, timeout: float = 150, interval: float = 3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(interval)
    raise RuntimeError("等待超时；状态已保存，可用 status 查看后再处理")


def ledger(run: dict) -> float:
    with SessionLocal() as db:
        row = db.scalar(
            select(StrategyPosition).where(
                StrategyPosition.user_id == run["user_id"],
                StrategyPosition.strategy_id == run["strategy_id"],
                StrategyPosition.symbol == run["symbol"],
            )
        )
        return float(row.qty) if row else 0.0


def leg_ids(run: dict, parent_id: str) -> list[str]:
    with SessionLocal() as db:
        rows = db.scalars(
            select(OrderRecord).where(
                OrderRecord.user_id == run["user_id"], OrderRecord.strategy_id == run["strategy_id"]
            )
        ).all()
    return sorted(r.id for r in rows if order_state.parent_id(r) == parent_id)


def observed_orders(alpaca, run: dict) -> list[dict]:
    """Use the same bracket evidence as the engine. This read sends no mutations."""
    return asyncio.run(_engine(alpaca, run["user_id"])._fresh_open_orders())


def verify(run: dict, orders: list[dict], details: dict) -> dict:
    """Checklist 01 verdict from broker orders after the breaker and the risk action record."""
    by_id = {str(o.get("id")): o for o in orders if execution_scope.is_open(o)}
    legs = run.get("protected_legs", [])
    pending_id = run["orders"]["pending_entry"]["order_id"]
    cancelled = {
        item.get("order_id")
        for item in details.get("cancelled", [])
        if item.get("status") in {"canceled", "cancelled"} and item.get("role") == "entry"
    }
    protection = [
        row
        for row in details.get("protection", [])
        if row["strategy_id"] == run["strategy_id"] and row["symbol"] == run["symbol"]
    ]
    checks = {
        "manual_order_kept": run["orders"]["manual"]["order_id"] in by_id,
        "pending_entry_cancelled": pending_id not in by_id and pending_id in cancelled,
        "protective_legs_kept": len(set(legs)) == 2
        and all(
            leg in by_id
            and not by_id[leg].get("_group_unknown")
            and not by_id[leg].get("_unfilled_parent")
            for leg in legs
        ),
        "protection_matches_position": bool(protection)
        and protection[0]["status"] == "protected"
        and protection[0]["owned_qty"] > 0
        and protection[0].get("broker_qty") == protection[0]["owned_qty"]
        and abs(protection[0]["protected_qty"] - protection[0]["owned_qty"]) < 1e-9,
        "only_entries_cancelled": all(
            item["role"] in execution_scope.HALT_CANCEL_ROLES
            for item in details.get("cancelled", [])
        ),
        "action_completed": details.get("_status") == "completed"
        and not details.get("unconfirmed"),
    }
    return {"passed": all(checks.values()), "checks": checks}


def check(args, path):
    alpaca = broker(args.user_id)
    plan = preflight(alpaca, args.user_id, require_open=False)
    return {
        "market_open": plan["clock"].get("is_open"),
        "next_open": plan["clock"].get("next_open"),
        "symbol": plan["symbol"],
        "price": plan["price"],
        "other_entries_that_would_be_cancelled": plan["other_entries"],
    }


def start(args, path):
    if path.exists():
        raise RuntimeError("此演练已存在；请先查看 status，禁止重复启动")
    alpaca = broker(args.user_id)
    plan = preflight(alpaca, args.user_id)
    if plan["other_entries"] and not args.allow_other_entries:
        raise RuntimeError(
            "账户里还有其他策略未成交的入场单，熔断会一并撤销；确认后加 --allow-other-entries"
        )
    symbol, price = plan["symbol"], plan["price"]
    far = round(price * 0.5, 2)
    definition = {
        "version": 1,
        "name": f"[演练] 熔断范围 {symbol} {args.run_id}",
        "description": "清单 01 熔断演练，不交易。",
        "symbols": [symbol],
        "timeframe": "5Min",
        "warmup_bars": 30,
        "entry": {"type": "group", "op": "AND", "children": []},
        "exit": {"type": "group", "op": "AND", "children": []},
        "position": {"mode": "fixed_qty", "value": 1},
        "order": {
            "type": "market",
            "time_in_force": "gtc",
            "stop_loss": {"mode": "percent", "value": 3},
            "take_profit": {"mode": "percent", "value": 3},
        },
        "risk": {"max_symbol_pct": 10, "max_positions": 30, "cooldown_bars": 0},
    }
    with api_session(args.user_id) as api:
        engine = api("GET", "/engine")
        run = {
            "run_id": args.run_id,
            "user_id": args.user_id,
            "phase": "preparing",
            "symbol": symbol,
            "price": price,
            "started_at": datetime.now(UTC).isoformat(),
            "engine_before": {"status": engine["status"], "reason": engine.get("reason")},
            "broker_account_id": str(alpaca.get_account().get("id") or ""),
            "orders": {},
        }
        save(path, run)
        created = api("POST", "/strategies", {"definition": definition})
        run["strategy_id"] = created["id"]  # stays disabled: the running engine never trades it
        save(path, run)
    manual = alpaca.submit_entry_order(
        symbol=symbol,
        qty=1,
        notional=None,
        order_type="limit",
        time_in_force="gtc",
        client_order_id=f"drill-manual-{args.run_id}"[:48],
        limit_price=far,
    )
    run["orders"]["manual"] = {"order_id": str(manual.get("id")), "limit_price": far}
    save(path, run)
    run["orders"]["pending_entry"] = submit_tracked(
        alpaca,
        run,
        run["strategy_id"],
        "pending-entry",
        "buy",
        qty=1,
        order_type="limit",
        tif="gtc",
        limit_price=far,
        stop_price=round(far * 0.97, 2),
        take_price=round(far * 1.03, 2),
    )
    save(path, run)
    run["orders"]["protected_entry"] = submit_tracked(
        alpaca,
        run,
        run["strategy_id"],
        "protected-entry",
        "buy",
        qty=1,
        order_type="market",
        tif="gtc",
        stop_price=round(price * 0.97, 2),
        take_price=round(price * 1.03, 2),
    )
    save(path, run)
    parent = run["orders"]["protected_entry"]["order_id"]
    wait_for(lambda: ledger(run) >= 1 - 1e-9 and len(leg_ids(run, parent)) == 2)
    run["protected_legs"] = leg_ids(run, parent)
    run["phase"] = "armed"
    save(path, run)
    return run


def trigger(args, path):
    run = json.loads(path.read_text())
    if run["phase"] != "armed":
        raise RuntimeError(f"当前阶段为 {run['phase']}，只有 armed 阶段可以触发熔断")
    alpaca = broker(run["user_id"])
    if str(alpaca.get_account().get("id") or "") != run["broker_account_id"]:
        raise RuntimeError("账户已切换，拒绝演练")
    action_id = asyncio.run(
        _engine(alpaca, run["user_id"]).halt_new_risk(
            f"熔断演练 {run['run_id']}", kind="circuit_breaker"
        )
    )
    with SessionLocal() as db:
        action = db.get(RiskAction, action_id)
        details = {**(action.details or {}), "_status": action.status}
    run["risk_action_id"] = action_id
    run["verdict"] = verify(run, observed_orders(alpaca, run), details)
    run["phase"] = "triggered"
    save(path, run)
    return run


def status(args, path):
    run = json.loads(path.read_text())
    alpaca = broker(run["user_id"])
    orders = {
        str(o.get("id")): execution_scope.order_status(o)
        for o in observed_orders(alpaca, run)
        if execution_scope.is_open(o)
    }
    tracked = {key: value.get("order_id") for key, value in run.get("orders", {}).items()}
    return {
        "run_id": run["run_id"],
        "phase": run["phase"],
        "symbol": run["symbol"],
        "ledger": ledger(run) if run.get("strategy_id") else None,
        "open": {key: orders.get(order_id) for key, order_id in tracked.items()},
        "legs_open": {leg: orders.get(leg) for leg in run.get("protected_legs", [])},
        "verdict": run.get("verdict"),
    }


def finish(args, path):
    run = json.loads(path.read_text())
    alpaca = broker(run["user_id"])
    if str(alpaca.get_account().get("id") or "") != run["broker_account_id"]:
        raise RuntimeError("账户已切换，拒绝处理其他账户的演练")
    live = {str(o.get("id")) for o in open_orders(alpaca)}
    for key in ("manual", "pending_entry"):
        order_id = run.get("orders", {}).get(key, {}).get("order_id")
        if order_id in live:
            alpaca.cancel_order(order_id)
    for leg in run.get("protected_legs", []):
        if leg in live:
            alpaca.cancel_order(leg)
    wait_for(
        lambda: (
            not (
                {run["orders"].get("manual", {}).get("order_id"), *run.get("protected_legs", [])}
                & {str(o.get("id")) for o in open_orders(alpaca)}
            )
        ),
        timeout=60,
    )
    if ledger(run) > 1e-9:
        run["orders"]["exit"] = submit_tracked(
            alpaca, run, run["strategy_id"], "exit", "sell", qty=ledger(run)
        )
        save(path, run)
        wait_for(lambda: ledger(run) <= 1e-9)
    held = {
        str(p.get("symbol", "")).upper(): float(p.get("qty") or 0)
        for p in alpaca.get_positions_fresh()
    }
    if abs(held.get(run["symbol"], 0.0)) > 1e-9:
        raise RuntimeError(f"{run['symbol']} 仍有券商持仓，未恢复引擎；请先人工核对")
    restored = None
    if run.get("engine_before", {}).get("status") == "running":
        with SessionLocal() as db:
            state = db.scalar(select(EngineState).where(EngineState.user_id == run["user_id"]))
            paused_by_drill = (
                state is not None
                and state.status == "paused"
                and run["run_id"] in (state.reason or "")
            )
        if paused_by_drill:
            with api_session(run["user_id"]) as api:
                restored = api(
                    "POST",
                    "/engine/resume",
                    {"reason": f"熔断演练 {run['run_id']} 结束，恢复原状态"},
                )
    run["engine_restored"] = restored
    run["phase"] = "finished"
    run["finished_at"] = datetime.now(UTC).isoformat()
    save(path, run)
    return run


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["check", "start", "trigger", "status", "finish"])
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--user-id", type=int, default=1)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--allow-other-entries", action="store_true")
    args = parser.parse_args()
    if not args.run_id.replace("-", "").isalnum() or len(args.run_id) > 32:
        raise SystemExit("run-id 无效")
    if args.action in ("start", "trigger", "finish") and not args.execute:
        raise SystemExit("改变状态需要 --execute")
    path = (
        Path(get_settings().investor_db_path).parent
        / "validation"
        / f"halt-drill-{args.run_id}.json"
    )
    result = {
        "check": check,
        "start": start,
        "trigger": trigger,
        "status": status,
        "finish": finish,
    }[args.action](args, path)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
