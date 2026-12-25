"""Portable experiment inputs, without credentials or account identifiers."""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import platform
from importlib.metadata import version
from pathlib import Path
from typing import Any

import pandas as pd

from app.schemas import BacktestRequest, RuleDefinition

from .backtest import (
    FILL_MODEL_VERSION,
    MAX_INTRABAR_RESOLUTIONS,
    PreparedMarketWindow,
    PreparedSignals,
    prepare_backtest_signals,
    prepare_market_window,
    run_backtest,
)
from .backtest_compare import compare_feeds
from .instruments import is_option_symbol
from .option_backtest import ReplayOptionHistory, run_option_backtest


def engine_identity() -> dict[str, Any]:
    root = Path(__file__).resolve().parents[1]
    files = [
        "schemas.py",
        "services/backtest.py",
        "services/backtest_compare.py",
        "services/research.py",
        "services/rules.py",
        "services/indicators.py",
        "services/sizing.py",
        "services/entry_decision.py",
        "services/execution_scope.py",
        "services/backtest_artifacts.py",
        "services/option_backtest.py",
        "services/instruments.py",
    ]
    digest = hashlib.sha256()
    for name in files:
        digest.update(name.encode())
        digest.update((root / name).read_bytes())
    return {
        "model": FILL_MODEL_VERSION,
        "source_sha256": digest.hexdigest(),
        "python": platform.python_version(),
        "packages": {name: version(name) for name in ("pandas", "numpy", "pydantic")},
    }


def frame_to_json(frame: pd.DataFrame) -> dict[str, Any]:
    return json.loads(frame.to_json(orient="split", date_format="iso", double_precision=15))


def frame_from_json(split: dict[str, Any]) -> pd.DataFrame:
    return pd.DataFrame(
        split["data"], columns=split["columns"], index=pd.to_datetime(split["index"], utc=True)
    )


class FrameResolver:
    """Serve finer (1-minute) bars for one ambiguous bar from frozen frames."""

    def __init__(self, frames: dict[str, pd.DataFrame]):
        self.frames = frames

    def __call__(self, symbol: str, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame | None:
        frame = self.frames.get(symbol)
        if frame is None or frame.empty:
            return None
        window = frame.loc[(frame.index >= start) & (frame.index < end)]
        return window if not window.empty else None


def scenario_summary(metrics: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "final_equity",
        "total_return_pct",
        "max_drawdown_pct",
        "trade_count",
        "win_rate_pct",
        "sharpe",
    )
    return {key: metrics.get(key) for key in keys}


def run_stock_backtest(
    definition: RuleDefinition,
    frames: dict[str, pd.DataFrame],
    *,
    fetch_minutes=None,
    minute_frames: dict[str, pd.DataFrame] | None = None,
    prepared_window: PreparedMarketWindow | None = None,
    prepared_signals: PreparedSignals | None = None,
    **kwargs,
):
    """Run with intrabar handling; returns ``(result, minute_frames, fill_model)``.

    Bars whose high/low order decides an exit are first detected without
    finer data.  ``fetch_minutes(symbol, start, end)`` then loads 1-minute
    bars for those bars only (bounded); unresolved ones are reported under
    both a conservative and an optimistic assumption.
    """
    window = (
        prepared_window
        if prepared_window is not None
        else prepare_market_window(
            frames,
            start=kwargs.get("start"),
            benchmark=kwargs.get("benchmark"),
            initial_cash=kwargs.get("initial_cash", 100_000),
        )
    )
    signals = (
        prepared_signals
        if prepared_signals is not None
        else prepare_backtest_signals(definition, window)
    )
    minute_frames = dict(minute_frames or {})
    if fetch_minutes is not None and not minute_frames:
        probe = run_backtest(
            definition,
            frames,
            intrabar="conservative",
            prepared_window=window,
            prepared_signals=signals,
            **kwargs,
        )
        windows = probe.intrabar_windows[:MAX_INTRABAR_RESOLUTIONS]
        collected: dict[str, list[pd.DataFrame]] = {}
        for item in windows:
            try:
                fine = fetch_minutes(
                    item["symbol"], pd.Timestamp(item["start"]), pd.Timestamp(item["end"])
                )
            except Exception:
                fine = None
            main_feed = frames[item["symbol"]].attrs.get("data_feed")
            if (
                fine is not None
                and not fine.empty
                and (not main_feed or fine.attrs.get("data_feed") == main_feed)
            ):
                collected.setdefault(item["symbol"], []).append(fine)
        for symbol, parts in collected.items():
            merged = pd.concat(parts).sort_index()
            minute_frames[symbol] = merged[~merged.index.duplicated(keep="last")]
    resolver = FrameResolver(minute_frames) if minute_frames else None
    result = run_backtest(
        definition,
        frames,
        intrabar="conservative",
        intrabar_resolver=resolver,
        prepared_window=window,
        prepared_signals=signals,
        **kwargs,
    )
    ambiguous = int(result.metrics.get("intrabar_ambiguous") or 0)
    resolved = int(result.metrics.get("intrabar_resolved") or 0)
    fill_model = {
        "version": FILL_MODEL_VERSION,
        "intrabar_default": "conservative",
        "intrabar_resolution": "1Min" if minute_frames else "none",
        "slippage_bps": kwargs.get("slippage_bps", 5),
        "commission_per_order": kwargs.get("commission", 0),
        "fractionable": kwargs.get("fractionable", True),
        "ambiguous_bars": ambiguous,
        "resolved_bars": resolved,
    }
    if result.metrics and ambiguous > resolved:
        optimistic = run_backtest(
            definition,
            frames,
            intrabar="optimistic",
            intrabar_resolver=resolver,
            prepared_window=window,
            prepared_signals=signals,
            **kwargs,
        )
        result.metrics["intrabar_scenarios"] = {
            "conservative": scenario_summary(result.metrics),
            "optimistic": scenario_summary(optimistic.metrics),
        }
    return result, minute_frames, fill_model


def pack_experiment(
    definition,
    payload,
    frames,
    risk_settings,
    *,
    data_feed="iex",
    adjustment="all",
    option_chains=None,
    minute_frames=None,
    fill_model=None,
    feed_by_symbol=None,
    comparison=None,
):
    data = {}
    coverage = {}
    for symbol, frame in frames.items():
        data[symbol] = {
            "frame": json.loads(
                frame.to_json(orient="split", date_format="iso", double_precision=15)
            ),
            "attrs": frame.attrs,
        }
        coverage[symbol] = {
            "bars": len(frame),
            "start": frame.index[0].isoformat() if len(frame) else None,
            "end": frame.index[-1].isoformat() if len(frame) else None,
        }
    raw_data = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    metadata = {
        "engine": engine_identity(),
        "dataset_sha256": hashlib.sha256(raw_data).hexdigest(),
        **(
            {
                "option_chains_sha256": hashlib.sha256(
                    json.dumps(
                        option_chains, sort_keys=True, separators=(",", ":"), allow_nan=False
                    ).encode()
                ).hexdigest(),
                "option_contracts": sorted(symbol for symbol in frames if is_option_symbol(symbol)),
            }
            if option_chains is not None
            else {}
        ),
        "data_feed": data_feed,
        **({"feed_by_symbol": feed_by_symbol} if feed_by_symbol else {}),
        "adjustment": adjustment,
        "coverage": coverage,
        **({"comparison_sha256": hashlib.sha256(comparison).hexdigest()} if comparison else {}),
        **({"fill_model": fill_model} if fill_model else {}),
        **(
            {
                "intrabar_sha256": hashlib.sha256(
                    json.dumps(
                        {symbol: frame_to_json(frame) for symbol, frame in minute_frames.items()},
                        sort_keys=True,
                        separators=(",", ":"),
                        allow_nan=False,
                    ).encode()
                ).hexdigest()
            }
            if minute_frames
            else {}
        ),
    }
    bundle = {
        "format": 1,
        "strategy_definition": definition,
        "request": payload,
        "risk_settings": risk_settings,
        **metadata,
        "data": data,
        **({"comparison": base64.b64encode(comparison).decode("ascii")} if comparison else {}),
        **({"option_chains": option_chains} if option_chains is not None else {}),
        **(
            {"intrabar": {symbol: frame_to_json(frame) for symbol, frame in minute_frames.items()}}
            if minute_frames
            else {}
        ),
    }
    raw = json.dumps(bundle, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return gzip.compress(raw, mtime=0), metadata


def replay_experiment(content: bytes):
    bundle = json.loads(gzip.decompress(content))
    if bundle["engine"] != engine_identity():
        raise ValueError("回测引擎或依赖版本已变化，请使用快照记录的环境复现")
    raw_data = json.dumps(
        bundle["data"], sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()
    if hashlib.sha256(raw_data).hexdigest() != bundle["dataset_sha256"]:
        raise ValueError("回测数据校验失败")
    frames = {}
    for symbol, item in bundle["data"].items():
        split = item["frame"]
        frame = pd.DataFrame(
            split["data"], columns=split["columns"], index=pd.to_datetime(split["index"], utc=True)
        )
        frame.attrs = item["attrs"]
        frames[symbol] = frame
    definition = RuleDefinition.model_validate(bundle["strategy_definition"])
    payload = BacktestRequest.model_validate(bundle["request"])
    if definition.is_option:
        chains = bundle.get("option_chains") or {}
        digest = hashlib.sha256(
            json.dumps(chains, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        )
        if digest.hexdigest() != bundle.get("option_chains_sha256"):
            raise ValueError("回测期权合约快照校验失败")
        return run_option_backtest(
            definition,
            {s: frames[s] for s in definition.symbols},
            ReplayOptionHistory(chains, frames),
            initial_cash=payload.initial_cash,
            slippage_bps=payload.slippage_bps,
            commission=payload.commission,
            benchmark=frames[payload.benchmark].loc[
                frames[payload.benchmark].index >= payload.start
            ],
            start=payload.start,
            end=payload.end,
            risk_settings=bundle["risk_settings"],
        )
    if "intrabar" in bundle or "intrabar_sha256" in bundle:
        if not bundle.get("intrabar"):
            raise ValueError("回测分钟线快照校验失败")
        digest = hashlib.sha256(
            json.dumps(
                bundle["intrabar"], sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode()
        ).hexdigest()
        if digest != bundle.get("intrabar_sha256"):
            raise ValueError("回测分钟线快照校验失败")
    minute_frames = {
        symbol: frame_from_json(split) for symbol, split in (bundle.get("intrabar") or {}).items()
    }
    fill_model = bundle.get("fill_model") or {}
    result, _, _ = run_stock_backtest(
        definition,
        {s: frames[s] for s in definition.symbols},
        minute_frames=minute_frames,
        initial_cash=payload.initial_cash,
        slippage_bps=payload.slippage_bps,
        commission=payload.commission,
        benchmark=frames[payload.benchmark].loc[frames[payload.benchmark].index >= payload.start],
        start=payload.start,
        risk_settings=bundle["risk_settings"],
        fractionable=fill_model.get("fractionable", True),
    )
    if "comparison_sha256" in bundle or "comparison" in bundle:
        comparison = base64.b64decode(bundle.get("comparison", ""), validate=True)
        if hashlib.sha256(comparison).hexdigest() != bundle.get("comparison_sha256"):
            raise ValueError("回测对照快照校验失败")
        other = json.loads(gzip.decompress(comparison))
        alternative = BacktestRequest.model_validate(other["request"])
        expected = payload.model_copy(
            update={
                "data_feed": "iex" if payload.data_feed == "sip" else "sip",
                "compare_feed": False,
            }
        )
        if (
            other["strategy_definition"] != bundle["strategy_definition"]
            or alternative != expected
            or other.get("adjustment") != bundle.get("adjustment")
            or (other.get("fill_model") or {}).get("fractionable", True)
            != fill_model.get("fractionable", True)
            or other["risk_settings"] != bundle["risk_settings"]
            or "comparison" in other
        ):
            raise ValueError("对照参数不一致")
        other_result = replay_experiment(comparison)
        result.metrics["feed_comparison"] = compare_feeds(
            payload.data_feed,
            {symbol: bundle["feed_by_symbol"][symbol] for symbol in definition.symbols},
            result,
            other["request"]["data_feed"],
            {symbol: other["feed_by_symbol"][symbol] for symbol in definition.symbols},
            other_result,
        )
    return result
