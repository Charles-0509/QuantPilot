"""Read-only extraction of frozen OHLCV bars from BacktestArtifact bundles."""

from __future__ import annotations

import gzip
import json
from typing import Any

from .instruments import is_option_symbol


def extract_artifact_bars(content: bytes, symbol: str) -> list[dict[str, Any]]:
    """Extract OHLCV bar dicts for ``symbol`` from a gzipped BacktestArtifact bundle.

    This reads only the frozen snapshot payload without mutating stored metrics,
    trades, or hashes and without modifying files tracked by ``engine_identity()``.
    """
    normalized = symbol.strip().upper()
    if not normalized or is_option_symbol(normalized):
        raise KeyError(normalized)

    try:
        bundle = json.loads(gzip.decompress(content))
    except (OSError, ValueError, TypeError) as exc:
        raise ValueError("实验快照格式无效") from exc

    data = bundle.get("data")
    if not isinstance(data, dict) or normalized not in data:
        raise KeyError(normalized)

    entry = data[normalized]
    if not isinstance(entry, dict) or not isinstance(entry.get("frame"), dict):
        raise ValueError("实验快照缺少行情数据")

    split = entry["frame"]
    columns = split.get("columns") or []
    index = split.get("index") or []
    rows = split.get("data") or []
    if not isinstance(columns, list) or not isinstance(index, list) or not isinstance(rows, list):
        raise ValueError("实验快照行情结构无效")

    col_idx = {str(name).lower(): pos for pos, name in enumerate(columns)}
    required = ("open", "high", "low", "close", "volume")
    if any(col not in col_idx for col in required):
        raise ValueError("实验快照缺少 OHLCV 字段")

    raw_attrs = entry.get("attrs")
    attrs = raw_attrs if isinstance(raw_attrs, dict) else {}
    raw_feed_by_symbol = bundle.get("feed_by_symbol")
    feed_by_symbol = raw_feed_by_symbol if isinstance(raw_feed_by_symbol, dict) else {}
    feed = str(
        attrs.get("data_feed") or feed_by_symbol.get(normalized) or bundle.get("data_feed") or ""
    )
    strategy_def = (
        bundle.get("strategy_definition")
        if isinstance(bundle.get("strategy_definition"), dict)
        else {}
    )
    timeframe = str(strategy_def.get("timeframe") or "")

    o_i = col_idx["open"]
    h_i = col_idx["high"]
    l_i = col_idx["low"]
    c_i = col_idx["close"]
    v_i = col_idx["volume"]

    bars: list[dict[str, Any]] = []
    for ts, row in zip(index, rows, strict=False):
        if ts is None or not isinstance(row, list):
            continue
        bars.append(
            {
                "timestamp": str(ts),
                "open": float(row[o_i]),
                "high": float(row[h_i]),
                "low": float(row[l_i]),
                "close": float(row[c_i]),
                "volume": float(row[v_i]),
                "feed": feed,
                "symbol": normalized,
                "timeframe": timeframe,
            }
        )
    return bars
