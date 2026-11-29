"""Out-of-sample studies and parameter stability (checklist 08).

Workflow, enforced by the API and the study status:

1. ``exploring``: every trial runs on the training window only and is kept,
   including neighbouring-parameter trials.  The trial count is part of the
   report so selection effort stays visible.
2. ``frozen``: the user picks one trial; its definition is frozen.  No more
   trials are accepted.
3. ``evaluated``: the frozen definition runs once on the out-of-sample
   window, with cost stress tests and a year/symbol breakdown.  The
   evaluation cannot be repeated for the same study.

All runs replay from the study's frozen bar snapshot.
"""

from __future__ import annotations

import copy
import gzip
import hashlib
import json
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

import pandas as pd

from app.schemas import RuleDefinition

from .backtest_artifacts import engine_identity, frame_from_json, frame_to_json, run_stock_backtest

NEIGHBOR_STEPS = (0.8, 1.2)
MAX_NEIGHBOR_TRIALS = 16
MAX_TRIALS = 60
STRESS_SCENARIOS = (
    ("基准成本", 1.0, 0.0),
    ("滑点 ×2", 2.0, 0.0),
    ("滑点 ×3", 3.0, 0.0),
    ("每笔佣金 $1", 1.0, 1.0),
    ("滑点 ×2 + 每笔佣金 $1", 2.0, 1.0),
)
SUMMARY_KEYS = ("total_return_pct", "cagr_pct", "max_drawdown_pct", "sharpe", "sortino", "trade_count",
                "win_rate_pct", "profit_factor", "final_equity", "intrabar_ambiguous")


def definition_hash(definition: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(definition, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]


def pack_study_data(frames: dict[str, pd.DataFrame], metadata: dict[str, Any]) -> tuple[bytes, str]:
    data = {symbol: frame_to_json(frame) for symbol, frame in frames.items()}
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    digest = hashlib.sha256(raw).hexdigest()
    bundle = {"format": 1, "dataset_sha256": digest, "engine": engine_identity(), **metadata, "data": data}
    return gzip.compress(json.dumps(bundle, sort_keys=True, separators=(",", ":")).encode(), mtime=0), digest


def unpack_study_data(content: bytes) -> tuple[dict[str, pd.DataFrame], dict[str, Any]]:
    bundle = json.loads(gzip.decompress(content))
    raw = json.dumps(bundle["data"], sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    if hashlib.sha256(raw).hexdigest() != bundle["dataset_sha256"]:
        raise ValueError("研究快照校验失败")
    frames = {symbol: frame_from_json(split) for symbol, split in bundle.pop("data").items()}
    return frames, bundle


def _numeric_parameters(definition: dict[str, Any]) -> list[tuple[str, tuple, float, bool]]:
    """``(label, path, value, is_int)`` for tunable numbers in the rule."""
    found: list[tuple[str, tuple, float, bool]] = []

    def operand(node: dict[str, Any], path: tuple) -> None:
        if node.get("kind") == "indicator":
            for name, value in sorted((node.get("params") or {}).items()):
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    continue
                found.append((f"{node.get('indicator')}.{name}", path + ("params", name), float(value),
                              isinstance(value, int)))
        elif node.get("kind") == "number" and isinstance(node.get("value"), (int, float)) and node["value"] != 0:
            found.append(("阈值", path + ("value",), float(node["value"]), False))

    def walk(group: dict[str, Any], path: tuple) -> None:
        for index, child in enumerate(group.get("children") or []):
            child_path = path + ("children", index)
            if child.get("type") == "group":
                walk(child, child_path)
            else:
                operand(child.get("left") or {}, child_path + ("left",))
                operand(child.get("right") or {}, child_path + ("right",))

    walk(definition.get("entry") or {}, ("entry",))
    walk(definition.get("exit") or {}, ("exit",))
    order = definition.get("order") or {}
    for name, label in (("stop_loss", "止损"), ("take_profit", "止盈"), ("trailing_stop", "移动止损")):
        guard = order.get(name)
        if isinstance(guard, dict) and isinstance(guard.get("value"), (int, float)):
            found.append((label, ("order", name, "value"), float(guard["value"]), False))
    seen, unique = set(), []
    for item in found:
        if item[1] not in seen:
            seen.add(item[1])
            unique.append(item)
    return unique


def _set(definition: dict[str, Any], path: tuple, value: Any) -> None:
    node = definition
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value


def neighbor_variants(definition: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    variants = []
    for label, path, value, is_int in _numeric_parameters(definition):
        for step in NEIGHBOR_STEPS:
            new_value: float | int = value * step
            if is_int:
                new_value = max(1, int(round(new_value)))
                if new_value == int(value):
                    continue
            else:
                new_value = round(new_value, 6)
            candidate = copy.deepcopy(definition)
            _set(candidate, path, new_value)
            try:
                RuleDefinition.model_validate(candidate)
            except Exception:
                continue
            variants.append((f"{label} {value:g} → {new_value:g}", candidate))
            if len(variants) >= MAX_NEIGHBOR_TRIALS:
                return variants
    return variants


def _window(frames: dict[str, pd.DataFrame], end: datetime) -> dict[str, pd.DataFrame]:
    stamp = pd.Timestamp(end)
    stamp = stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")
    return {symbol: frame.loc[frame.index < stamp] for symbol, frame in frames.items()}


def run_window(definition: dict[str, Any], frames: dict[str, pd.DataFrame], start: datetime, end: datetime,
               params: dict[str, Any], *, slippage_scale: float = 1.0, extra_commission: float = 0.0):
    rule = RuleDefinition.model_validate(definition)
    visible = _window(frames, end)
    benchmark = visible.get(params["benchmark"])
    stamp = pd.Timestamp(start)
    stamp = stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")
    result, _, _ = run_stock_backtest(
        rule, {symbol: visible[symbol] for symbol in rule.symbols},
        initial_cash=params["initial_cash"], slippage_bps=params["slippage_bps"] * slippage_scale,
        commission=params["commission"] + extra_commission,
        benchmark=benchmark.loc[benchmark.index >= stamp] if benchmark is not None else None,
        start=stamp, risk_settings=params.get("risk_settings") or {},
        fractionable=params.get("fractionable", True))
    return result


def summarize(result) -> dict[str, Any]:
    metrics = result.metrics or {}
    return {key: metrics.get(key) for key in SUMMARY_KEYS}


def make_trial(label: str, kind: str, definition: dict[str, Any], result, dataset_sha: str) -> dict[str, Any]:
    return {"id": str(uuid4()), "label": label, "kind": kind, "definition": definition,
            "definition_hash": definition_hash(definition), "dataset_sha256": dataset_sha,
            "metrics": summarize(result), "created_at": datetime.now(timezone.utc).isoformat()}


def stability(trials: list[dict[str, Any]], base_id: str | None) -> dict[str, Any]:
    """How much the training result changes across neighbouring parameters."""
    base = next((trial for trial in trials if trial["id"] == base_id), None)
    neighbours = [trial for trial in trials if trial["kind"] == "neighbor"]
    returns = [trial["metrics"].get("total_return_pct") for trial in neighbours
               if trial["metrics"].get("total_return_pct") is not None]
    if base is None or not returns or base["metrics"].get("total_return_pct") is None:
        return {"neighbors": len(neighbours)}
    base_return = base["metrics"]["total_return_pct"]
    worse = [value for value in returns if value < base_return]
    return {
        "neighbors": len(neighbours),
        "base_return_pct": base_return,
        "neighbor_min_return_pct": min(returns),
        "neighbor_max_return_pct": max(returns),
        "neighbor_profitable_share": round(sum(1 for value in returns if value > 0) / len(returns), 3),
        "fragile": bool(base_return > 0 and min(returns) < 0) or (len(worse) == len(returns) and len(returns) >= 4),
    }


def breakdown(result, frames: dict[str, pd.DataFrame], params: dict[str, Any], start: datetime,
              end: datetime) -> dict[str, Any]:
    initial = float(params["initial_cash"])
    trades = result.trades
    total = sum(trade["pnl"] for trade in trades)
    by_symbol: dict[str, dict[str, float]] = defaultdict(lambda: {"pnl": 0.0, "trades": 0})
    by_year: dict[int, dict[str, float]] = defaultdict(lambda: {"pnl": 0.0, "trades": 0})
    for trade in trades:
        by_symbol[trade["symbol"]]["pnl"] += trade["pnl"]
        by_symbol[trade["symbol"]]["trades"] += 1
        year = pd.Timestamp(trade["exit_time"]).year
        by_year[year]["pnl"] += trade["pnl"]
        by_year[year]["trades"] += 1
    start_ts = pd.Timestamp(start).tz_convert("UTC") if pd.Timestamp(start).tzinfo else pd.Timestamp(start, tz="UTC")
    end_ts = pd.Timestamp(end).tz_convert("UTC") if pd.Timestamp(end).tzinfo else pd.Timestamp(end, tz="UTC")

    def hold_return(symbol: str, lo: pd.Timestamp, hi: pd.Timestamp) -> float | None:
        frame = frames.get(symbol)
        if frame is None:
            return None
        window = frame.loc[(frame.index >= lo) & (frame.index < hi)]
        if len(window) < 2:
            return None
        return (float(window["close"].iloc[-1]) / float(window["close"].iloc[0]) - 1) * 100

    symbols = []
    for symbol, item in sorted(by_symbol.items(), key=lambda pair: -pair[1]["pnl"]):
        symbols.append({"symbol": symbol, "pnl": round(item["pnl"], 2), "trades": int(item["trades"]),
                        "return_pct": round(item["pnl"] / initial * 100, 3),
                        "share_of_pnl": round(item["pnl"] / total, 3) if total else None,
                        "buy_hold_pct": hold_return(symbol, start_ts, end_ts)})
    years, equity = [], initial
    # Every calendar year of the window, including years without closed trades.
    for year in range(start_ts.year, end_ts.year + 1):
        lo = max(start_ts, pd.Timestamp(year=year, month=1, day=1, tz="UTC"))
        hi = min(end_ts, pd.Timestamp(year=year + 1, month=1, day=1, tz="UTC"))
        strategy_pct = by_year[year]["pnl"] / equity * 100 if equity else None
        bench = hold_return(params["benchmark"], lo, hi)
        years.append({"year": year, "pnl": round(by_year[year]["pnl"], 2), "trades": int(by_year[year]["trades"]),
                      "return_pct": round(strategy_pct, 3) if strategy_pct is not None else None,
                      "benchmark_pct": round(bench, 3) if bench is not None else None,
                      "excess_pct": round(strategy_pct - bench, 3) if strategy_pct is not None and bench is not None else None,
                      "share_of_pnl": round(by_year[year]["pnl"] / total, 3) if total else None})
        equity += by_year[year]["pnl"]
    ranked = sorted((trade["pnl"] for trade in trades), reverse=True)
    top5 = sum(ranked[:5]) if ranked else 0.0
    ambiguous = [trade for trade in trades if trade.get("intrabar") == "ambiguous"]
    ambiguous_pnl = sum(trade["pnl"] for trade in ambiguous)
    scenarios = (result.metrics or {}).get("intrabar_scenarios")

    def concentrated(share: float | None) -> bool:
        return share is not None and total > 0 and share > 0.6

    top_symbol = symbols[0] if symbols else None
    top_year = max(years, key=lambda item: item["pnl"]) if years else None
    universe = params.get("symbols") or sorted({trade["symbol"] for trade in trades})
    single_detail = (f"{top_symbol['symbol']} 贡献 {top_symbol['share_of_pnl'] * 100:.0f}% 的盈亏"
                     if top_symbol and top_symbol["share_of_pnl"] is not None else "没有可比较的盈亏")
    if len(universe) == 1:
        single_detail = f"策略只交易 {universe[0]} 一只股票，收益必然全部来自它；需要换其他标的再验证"
    answers = {
        "single_symbol": {
            "answer": concentrated(top_symbol and top_symbol["share_of_pnl"]),
            "detail": single_detail,
        },
        "single_year": {
            "answer": concentrated(top_year and top_year["share_of_pnl"]),
            "detail": (f"{top_year['year']} 年贡献 {top_year['share_of_pnl'] * 100:.0f}% 的盈亏"
                       if top_year and top_year["share_of_pnl"] is not None else "没有可比较的盈亏"),
        },
        "ambiguous_trades": {
            "answer": bool(total > 0 and ambiguous and ambiguous_pnl / total > 0.3),
            "detail": (f"{len(ambiguous)} 笔成交顺序不明的交易合计 {ambiguous_pnl:,.2f} 美元"
                       + (f"；乐观情景收益 {scenarios['optimistic']['total_return_pct']}%，保守情景 "
                          f"{scenarios['conservative']['total_return_pct']}%" if scenarios else "")
                       if ambiguous else "没有成交顺序不明的交易"),
        },
    }
    return {"symbols": symbols, "years": years, "total_pnl": round(total, 2),
            "top5_trades_share": round(top5 / total, 3) if total > 0 else None,
            "ambiguous_trades": len(ambiguous), "answers": answers}
