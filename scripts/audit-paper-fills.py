#!/usr/bin/env python3
"""Audit signed quantities from Alpaca Paper, with an optional offline cash-order import."""

import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.config import get_settings
from app.database import SessionLocal
from app.models import (
    BrokerSettings,
    EngineState,
    EventLog,
    ExecutionIncident,
    OrderRecord,
    RiskSettings,
    Signal,
)
from app.services import auxiliary, execution_scope, fill_audit, order_state
from app.services.runtime import build_alpaca


def verified_cash_orders(broker, symbol, start, end, fills):
    if (
        broker.broker_name != "alpaca"
        or broker.paper is not True
        or not broker.configured
        or start >= end
    ):
        raise ValueError("仅允许核对有效时间内的 Alpaca 模拟账户")
    totals = defaultdict(Decimal)
    sides = defaultdict(set)
    last_fill = {}
    for fill in fills:
        if fill["symbol"] == symbol:
            totals[fill["order_id"]] += Decimal(str(fill["qty"]))
            sides[fill["order_id"]].add(fill["side"])
            stamp = order_state.parse_time(fill["transaction_time"])
            last_fill[fill["order_id"]] = max(last_fill.get(fill["order_id"], stamp), stamp)
    result = {}
    cursor = start
    while cursor < end:
        until = min(end, cursor + timedelta(days=5))
        page = broker.trading.get(
            "/orders",
            data={
                "status": "all",
                "symbols": symbol,
                "after": (cursor - timedelta(seconds=1)).isoformat(),
                "until": until.isoformat(),
                "limit": 500,
                "nested": "false",
            },
        )
        if not isinstance(page, list) or len(page) >= 500:
            raise ValueError("订单历史可能截断，请缩短核查区间")
        for order in page:
            client = order.get("client_order_id") or ""
            match = re.fullmatch(r"qp-sweep-(buy|sell)-[0-9a-f]{16,36}", client)
            if not match or order.get("symbol") != symbol:
                continue
            if (
                order.get("side") != match.group(1)
                or order.get("type") != "market"
                or order.get("time_in_force") != "day"
                or order.get("status") not in execution_scope.TERMINAL
                or order.get("status") in {"replaced", "done_for_day"}
            ):
                raise ValueError("现金订单属性或终态待核")
            qty, filled = Decimal(str(order["qty"])), Decimal(str(order["filled_qty"]))
            if (
                not qty.is_finite()
                or not filled.is_finite()
                or not 0 <= filled <= qty
                or qty <= 0
                or not order_state.parse_time(order.get("submitted_at"))
                or (order["status"] == "filled" and filled != qty)
                or (filled and not 0 < float(order.get("filled_avg_price") or 0) < float("inf"))
            ):
                raise ValueError("现金委托数量、成交价或时间无效")
            if filled != totals[order["id"]] or sides[order["id"]] - {order["side"]}:
                raise ValueError("现金订单与分笔数量不一致")
            item = dict(order)
            if filled:
                item["filled_at"] = last_fill[order["id"]].isoformat()
            if order["id"] in result and item != result[order["id"]]:
                raise ValueError("分页订单终态冲突")
            result[order["id"]] = item
        cursor = until
    return list(result.values())


def import_cash(db, user_id, broker, history, report):
    if broker.broker_name != "alpaca" or broker.paper is not True or not broker.configured:
        raise ValueError("补录仅限 Alpaca 模拟账户")
    state = db.scalar(select(EngineState).where(EngineState.user_id == user_id))
    if (
        not state
        or state.status != "paused"
        or auxiliary.pending(db, user_id)
        or db.scalar(
            select(ExecutionIncident.id).where(
                ExecutionIncident.user_id == user_id, ExecutionIncident.status == "active"
            )
        )
        or db.scalar(
            select(Signal.id).where(
                Signal.user_id == user_id,
                Signal.status.in_(["pending_submission", "pending_reconciliation"]),
            )
        )
    ):
        raise ValueError("补录时须保持引擎暂停且无待核委托")
    if broker.get_clock().get("is_open") is not False or broker.get_open_orders_fresh() != []:
        raise ValueError("仅在休市且没有开放订单时允许补录")
    if not history:
        raise ValueError("未找到可补录的现金订单")
    symbol = history[0]["symbol"]
    target = next((row for row in report["symbols"] if row["symbol"] == symbol), None)
    if (
        not target
        or target.get("origins") != ["cash_management"]
        or target.get("cash_history_incomplete")
        or target["unidentified"]
        or target["difference"]
        or target["strategy"]
        or target["manual"]
        or target["broker"] != target["cash_management"]
    ):
        raise ValueError("现金管理存量无法独立验证，保留原记录")
    positions = broker.get_positions_fresh()
    current = [float(row["qty"]) for row in positions if row["symbol"] == symbol]
    if len(current) > 1 or (current or [0])[0] != target["broker"]:
        raise ValueError("核对后券商存量已变化，请重新生成报告")
    created = 0
    for item in history:
        if (
            item["symbol"] != symbol
            or item["side"] not in {"buy", "sell"}
            or not re.fullmatch(
                r"qp-sweep-" + item["side"] + r"-[0-9a-f]{16,36}", item["client_order_id"]
            )
        ):
            raise ValueError("现金委托来源冲突")
        record = db.get(OrderRecord, item["id"])
        if record is not None:
            if (
                record.user_id != user_id
                or record.client_order_id != item["client_order_id"]
                or record.account_scope != order_state.account_scope(broker)
                or record.strategy_id
                or record.signal_id
                or record.side != item["side"]
                or record.symbol != symbol
                or record.purpose != execution_scope.order_role(item)
                or record.qty != float(item["qty"])
                or record.status != item["status"]
                or record.filled_qty != float(item["filled_qty"])
            ):
                raise ValueError("本地委托与券商信息冲突")
            continue
        db.add(
            OrderRecord(
                id=item["id"],
                user_id=user_id,
                client_order_id=item["client_order_id"],
                account_scope=order_state.account_scope(broker),
                symbol=item["symbol"],
                purpose=execution_scope.order_role(item),
                qty=float(item["qty"]),
                side=item["side"],
                order_type=item["type"],
                status=item["status"],
                filled_qty=float(item["filled_qty"]),
                filled_avg_price=float(item["filled_avg_price"] or 0),
                submitted_at=order_state.parse_time(item["submitted_at"]),
                execution_at=order_state.parse_time(item.get("filled_at")),
                raw={
                    key: item.get(key)
                    for key in (
                        "filled_at",
                        "submitted_at",
                        "type",
                        "side",
                        "status",
                        "filled_qty",
                        "qty",
                    )
                },
            )
        )
        created += 1
    db.flush()
    if (
        abs(
            auxiliary.owned_cash(db, user_id, order_state.account_scope(broker), symbol)
            - target["broker"]
        )
        > 1e-6
    ):
        raise ValueError("补录后存量不一致，已取消")
    if created:
        db.add(
            EventLog(
                user_id=user_id,
                level="info",
                category="risk",
                message=f"历史现金管理已核对补录 {created} 张订单",
                details={"symbol": symbol, "from": report["from"], "to": report["to"]},
            )
        )
    db.commit()
    return created


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--from-date", type=date.fromisoformat, required=True, help="UTC YYYY-MM-DD"
    )
    parser.add_argument("--user-id", type=int, required=True)
    parser.add_argument("--import-cash", action="store_true", help="只补录已核实的历史现金管理订单")
    args = parser.parse_args()
    with SessionLocal() as db:
        config = db.get(BrokerSettings, args.user_id)
        if config and (config.broker != "alpaca" or config.trading_mode != "paper"):
            raise ValueError("仅支持当前选择的 Alpaca Paper")
        risk = db.scalar(select(RiskSettings).where(RiskSettings.user_id == args.user_id))
        if not risk:
            raise ValueError("缺少账户配置")
        symbol = risk.cash_sweep_symbol
    broker = build_alpaca(get_settings(), args.user_id)
    start = datetime.combine(args.from_date, time.min, tzinfo=UTC)
    end = datetime.now(UTC)
    fills = fill_audit.read_fills(broker, start, end)
    history = verified_cash_orders(broker, symbol, start, end, fills)
    with SessionLocal() as db:
        report = fill_audit.audit_fills(db, args.user_id, broker, fills, start, end, history)
        report["verified_cash_orders"] = len(history)
        if args.import_cash:
            report["imported"] = import_cash(db, args.user_id, broker, history, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
