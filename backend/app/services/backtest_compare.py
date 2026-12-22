"""Explain differences between runs: SIP vs IEX (checklist 07) and backtest vs Paper (03).

Signals are matched by ``(symbol, signal bar, action)``.  For each matched or
unmatched signal the first diverging step is reported:

* ``signal``   - only one side produced the signal;
* ``risk``     - one side approved the entry, the other rejected it;
* ``quantity`` - both approved but sized it differently (share of equity);
* ``fill``     - one side filled and the other did not, or the fill price
  differs by more than ``price_tolerance_bps``.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any

import pandas as pd

STAGES = ("signal", "version", "risk", "quantity", "fill", "fees", "pending")
STAGE_LABELS = {
    "signal": "信号",
    "version": "策略版本",
    "risk": "风控",
    "quantity": "数量",
    "fill": "成交",
    "fees": "费用",
    "pending": "待核实",
    "match": "一致",
}
FILLED = {"filled", "partially_filled", "partially_filled_canceled"}
APPROVED = FILLED | {
    "submitted",
    "new",
    "accepted",
    "pending_new",
    "unfilled",
    "expired",
    "cancelled",
    "canceled",
    "pending_submission",
    "pending_reconciliation",
    "pending",
}


def _key_time(value: Any) -> str:
    stamp = pd.Timestamp(value)
    stamp = stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")
    return stamp.isoformat()


def _signal_keys(decisions: list[dict[str, Any]]) -> dict[tuple[str, str, str], dict[str, Any]]:
    return {
        (item["symbol"], _key_time(item["signal_time"]), item["action"]): item
        for item in decisions
        if item.get("signal_time")
    }


def compare_feeds(
    primary_feed: str,
    primary_actual: dict[str, str],
    primary,
    other_feed: str,
    other_actual: dict[str, str],
    other,
) -> dict[str, Any]:
    first, second = _signal_keys(primary.decisions), _signal_keys(other.decisions)
    common = sorted(set(first) & set(second))
    only_first = sorted(set(first) - set(second))
    only_second = sorted(set(second) - set(first))
    valid = (
        bool(primary_actual)
        and set(primary_actual) == set(other_actual)
        and primary_feed != other_feed
        and all(
            primary_actual[symbol] == primary_feed and other_actual[symbol] == other_feed
            for symbol in primary_actual
        )
    )
    return {
        "primary_feed": primary_feed,
        "other_feed": other_feed,
        "primary_actual": primary_actual,
        "other_actual": other_actual,
        "valid": valid,
        "note": "" if valid else "部分标的行情回退、来源不明或缺失，不是有效的 SIP/IEX 对照",
        "common_signals": len(common),
        "primary_only": len(only_first),
        "other_only": len(only_second),
        "primary_only_samples": [list(key) for key in only_first[:20]],
        "other_only_samples": [list(key) for key in only_second[:20]],
        "primary_trades": len(primary.trades),
        "other_trades": len(other.trades),
        "primary_return_pct": primary.metrics.get("total_return_pct"),
        "other_return_pct": other.metrics.get("total_return_pct"),
        "return_diff_pct": (
            None
            if primary.metrics.get("total_return_pct") is None
            or other.metrics.get("total_return_pct") is None
            else round(primary.metrics["total_return_pct"] - other.metrics["total_return_pct"], 3)
        ),
    }


def _share(notional: Any, equity: Any) -> float | None:
    try:
        notional, equity = float(notional), float(equity)
    except (TypeError, ValueError):
        return None
    return (
        notional / equity
        if math.isfinite(notional) and math.isfinite(equity) and equity > 0
        else None
    )


def compare_with_paper(
    *,
    decisions: list[dict[str, Any]],
    initial_cash: float,
    paper_signals: list[dict[str, Any]],
    paper_rejections: list[dict[str, Any]],
    strategy_version: int | None,
    price_tolerance_bps: float = 20,
    quantity_tolerance: float = 0.05,
) -> dict[str, Any]:
    """Match backtest decisions with Paper signals of the same strategy and window.

    ``paper_signals`` items: symbol, bar_timestamp, action, status, payload,
    filled_qty, fill_price, fill_time.  ``paper_rejections`` are entries the
    engine rejected before creating a signal (from the risk log).
    """
    backtest = _signal_keys(decisions)
    paper: dict[tuple[str, str, str], dict[str, Any]] = {}
    for item in paper_signals:
        paper[(item["symbol"], _key_time(item["bar_timestamp"]), item["action"])] = {
            **item,
            "source": "signal",
        }
    for item in paper_rejections:
        key = (item["symbol"], _key_time(item["bar_timestamp"]), item["action"])
        paper.setdefault(key, {**item, "status": "rejected", "source": "risk_log"})
    rows = []
    for key in sorted(set(backtest) | set(paper), key=lambda k: (k[1], k[0], k[2])):
        bt, live = backtest.get(key), paper.get(key)
        row: dict[str, Any] = {"symbol": key[0], "signal_time": key[1], "action": key[2]}
        if bt is not None:
            row["backtest"] = {
                k: bt.get(k)
                for k in (
                    "status",
                    "reason",
                    "requested_qty",
                    "approved_qty",
                    "approved_notional",
                    "fill_time",
                    "fill_price",
                    "qty",
                    "fees",
                    "equity",
                    "data_feed",
                    "signal_price",
                )
            }
        if live is not None:
            decision = (live.get("payload") or {}).get("decision") or live.get("decision") or {}
            row["paper"] = {
                "status": live.get("status"),
                "reason": live.get("reason") or decision.get("reason"),
                "requested_qty": decision.get("requested_qty"),
                "approved_qty": live.get("approved_qty", decision.get("approved_qty")),
                "approved_notional": live.get(
                    "approved_notional", decision.get("approved_notional")
                ),
                "equity": decision.get("equity"),
                "fees": live.get("fees"),
                **{
                    key: live.get(key)
                    for key in (
                        "signal_id",
                        "order_id",
                        "decision_time",
                        "submitted_at",
                        "data_feed",
                        "reference_price",
                        "signal_price",
                    )
                },
                "filled_qty": live.get("filled_qty"),
                "fill_price": live.get("fill_price"),
                "fill_time": live.get("fill_time"),
                "source": live.get("source"),
                "strategy_version": (live.get("payload") or {}).get("strategy_version"),
            }
            if strategy_version is not None and row["paper"]["strategy_version"] not in (
                None,
                strategy_version,
            ):
                row["version_mismatch"] = True
        row["stage"] = _first_divergence(row, initial_cash, price_tolerance_bps, quantity_tolerance)
        if bt and live and row["stage"] in {"match", "pending"}:
            missing = []
            if strategy_version is not None and row["paper"]["strategy_version"] is None:
                missing.append("策略版本")
            if row["paper"]["status"] == "filled":
                for source, field, label in (
                    ("backtest", "qty", "回测成交量"),
                    ("paper", "filled_qty", "模拟成交量"),
                    ("backtest", "approved_qty", "回测批准量"),
                    ("paper", "approved_qty", "模拟批准量"),
                    ("backtest", "fees", "回测费用"),
                    ("paper", "fees", "模拟费用"),
                ):
                    if row[source].get(field) is None:
                        missing.append(label)
            if missing:
                row.update(stage="pending", missing_fields=missing)
        row["stage_label"] = STAGE_LABELS[row["stage"]]
        rows.append(row)
    divergent = [row for row in rows if row["stage"] not in {"match", "pending"}]
    summary = {
        "matched": sum(1 for row in rows if row["stage"] == "match"),
        "backtest_only": sum(1 for row in rows if "paper" not in row),
        "paper_only": sum(1 for row in rows if "backtest" not in row),
        "by_stage": {stage: sum(1 for row in rows if row["stage"] == stage) for stage in STAGES},
        "total": len(rows),
    }
    return {
        "summary": summary,
        "first_divergence": (
            {
                "signal_time": divergent[0]["signal_time"],
                "symbol": divergent[0]["symbol"],
                "stage": divergent[0]["stage"],
                "stage_label": divergent[0]["stage_label"],
            }
            if divergent
            else None
        ),
        "rows": rows,
        "generated_at": datetime.now(UTC).isoformat(),
        "tolerances": {"price_bps": price_tolerance_bps, "quantity_share": quantity_tolerance},
    }


def _first_divergence(
    row: dict[str, Any], initial_cash: float, price_bps: float, qty_tol: float
) -> str:
    bt, live = row.get("backtest"), row.get("paper")
    if bt is None or live is None:
        return "signal"
    if row.get("version_mismatch"):
        return "version"
    bt_status = str(bt.get("status") or "")
    live_status = str(live.get("status") or "")
    bt_approved = bt_status != "rejected"
    live_approved = live_status != "rejected"
    if bt_approved != live_approved:
        return "risk"
    if not bt_approved:
        return "risk" if bt.get("reason") != live.get("reason") else "match"
    if live_status in {
        "pending_submission",
        "pending_reconciliation",
        "new",
        "accepted",
        "submitted",
        "pending",
        "pending_new",
        "pending_cancel",
        "partially_filled",
        "held",
        "pending_replace",
        "unknown",
        "",
    }:
        return "pending"
    if row["action"] in ("buy", "short"):
        bt_share = _share(bt.get("approved_notional"), bt.get("equity") or initial_cash)
        live_share = _share(live.get("approved_notional"), live.get("equity"))
        if bt_share is not None and live_share is not None:
            if abs(bt_share - live_share) > qty_tol * max(bt_share, live_share, 1e-12):
                return "quantity"
        elif bt.get("approved_qty") is not None and live.get("approved_qty") is not None:
            if abs(float(bt["approved_qty"]) - float(live["approved_qty"])) > 1e-6:
                return "quantity"
    bt_filled = bt_status == "filled"
    live_filled = live_status in FILLED or float(live.get("filled_qty") or 0) > 0
    if bt_filled != live_filled:
        return "fill"
    if bt_filled:
        if live_status != "filled":
            return "fill"
        if live.get("approved_qty") and live.get("filled_qty") is not None:
            expected = _share(bt.get("qty"), bt.get("approved_qty"))
            actual = _share(live.get("filled_qty"), live.get("approved_qty"))
            if (
                actual is not None
                and abs(actual - (expected if expected is not None else 1)) > 1e-6
            ):
                return "fill"
        if not all(
            value and math.isfinite(float(value)) and float(value) > 0
            for value in (bt.get("fill_price"), live.get("fill_price"))
        ):
            return "pending"
    elif bt_status.replace("cancelled", "canceled") != live_status.replace("cancelled", "canceled"):
        return "fill"
    if bt_filled and bt.get("fill_price") and live.get("fill_price"):
        diff = abs(float(live["fill_price"]) / float(bt["fill_price"]) - 1) * 10_000
        if diff > price_bps:
            return "fill"
    if bt_filled and bt.get("fees") is not None and live.get("fees") is not None:
        if abs(float(bt["fees"]) - float(live["fees"])) > 0.005:
            return "fees"
    return "match"
