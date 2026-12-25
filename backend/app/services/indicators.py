from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from app.schemas import Operand


def ensure_frame(frame: pd.DataFrame) -> pd.DataFrame:
    required = {"open", "high", "low", "close", "volume"}
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"K线缺少字段: {', '.join(sorted(missing))}")
    result = frame.copy().sort_index()
    for column in required:
        result[column] = pd.to_numeric(result[column], errors="coerce")
    return result


def sma(series: pd.Series, period: int) -> pd.Series:
    return series.rolling(period, min_periods=period).mean()


def ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False, min_periods=period).mean()


def rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    result = 100 - (100 / (1 + rs))
    return result.where(avg_loss != 0, 100.0).where(avg_gain != 0, 0.0)


def true_range(frame: pd.DataFrame) -> pd.Series:
    previous_close = frame["close"].shift(1)
    return pd.concat(
        [
            frame["high"] - frame["low"],
            (frame["high"] - previous_close).abs(),
            (frame["low"] - previous_close).abs(),
        ],
        axis=1,
    ).max(axis=1)


def atr(frame: pd.DataFrame, period: int = 14) -> pd.Series:
    return true_range(frame).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()


def _operand_cache_key(operand: Operand, *, offset: int | None = None) -> tuple[Any, ...]:
    resolved_offset = int(operand.offset or 0) if offset is None else offset
    field = (operand.field or "value") if operand.kind == "indicator" else operand.field
    sorted_params = tuple(
        (key, (isinstance(val, bool), val)) for key, val in sorted((operand.params or {}).items())
    )
    return (
        operand.kind,
        field,
        operand.indicator,
        sorted_params,
        operand.value,
        resolved_offset,
    )


def _compute_indicator_series(
    frame: pd.DataFrame,
    operand: Operand,
    cache: dict[Any, Any] | None = None,
) -> pd.Series:
    if operand.kind == "number":
        if operand.value is None:
            raise ValueError("number operand requires a numeric value")
        return pd.Series(float(operand.value), index=frame.index, dtype=float)
    if operand.kind == "price":
        return frame[str(operand.field)]

    params: dict[str, Any] = dict(operand.params)
    name = str(operand.indicator)
    field = operand.field or "value"
    close = frame["close"]

    if name == "SMA":
        return sma(close, int(params.get("period", 20)))
    if name == "EMA":
        return ema(close, int(params.get("period", 20)))
    if name == "RSI":
        return rsi(close, int(params.get("period", 14)))
    if name == "MACD":
        fast_period = int(params.get("fast", 12))
        slow_period = int(params.get("slow", 26))
        signal_period = int(params.get("signal", 9))
        macd_key = ("macd_outputs", fast_period, slow_period, signal_period)
        outputs = cache.get(macd_key) if cache is not None else None
        if outputs is None:
            fast = ema(close, fast_period)
            slow = ema(close, slow_period)
            macd_line = fast - slow
            signal_line = ema(macd_line, signal_period)
            outputs = {
                "macd": macd_line,
                "signal": signal_line,
                "histogram": macd_line - signal_line,
                "value": macd_line,
            }
            if cache is not None:
                cache[macd_key] = outputs
        return outputs.get(field, outputs["macd"])
    if name == "BOLLINGER":
        period = int(params.get("period", 20))
        deviations = float(params.get("std", 2))
        bb_key = ("bollinger_outputs", period, deviations)
        outputs = cache.get(bb_key) if cache is not None else None
        if outputs is None:
            middle = sma(close, period)
            std = close.rolling(period, min_periods=period).std(ddof=0)
            outputs = {
                "upper": middle + deviations * std,
                "middle": middle,
                "lower": middle - deviations * std,
                "value": middle,
            }
            if cache is not None:
                cache[bb_key] = outputs
        return outputs.get(field, outputs["middle"])
    if name == "ATR":
        return atr(frame, int(params.get("period", 14)))
    if name == "ROC":
        period = int(params.get("period", 12))
        return close.pct_change(periods=period, fill_method=None) * 100
    if name == "HIGHEST":
        period = int(params.get("period", 20))
        source = close.shift(1) if bool(params.get("exclude_current", True)) else close
        return source.rolling(period, min_periods=period).max()
    if name == "LOWEST":
        period = int(params.get("period", 20))
        source = close.shift(1) if bool(params.get("exclude_current", True)) else close
        return source.rolling(period, min_periods=period).min()
    if name == "VOLUME_SMA":
        period = int(params.get("period", 20))
        multiplier = float(params.get("multiplier", 1.0))
        return sma(frame["volume"], period) * multiplier
    if name == "DEVIATION":
        period = int(params.get("period", 20))
        average = sma(close, period)
        return (close / average - 1) * 100
    raise ValueError(f"不支持的指标: {name}")


def indicator_series_normalized(
    frame: pd.DataFrame,
    operand: Operand,
    cache: dict[Any, Any] | None = None,
) -> pd.Series:
    offset = int(operand.offset or 0)
    if cache is not None:
        full_key = ("operand", *_operand_cache_key(operand, offset=offset))
        cached = cache.get(full_key)
        if cached is not None:
            return cached
        if offset:
            base_key = ("operand", *_operand_cache_key(operand, offset=0))
            base_cached = cache.get(base_key)
            if base_cached is not None:
                shifted = base_cached.shift(offset).astype(float)
                cache[full_key] = shifted
                return shifted

    base_series = _compute_indicator_series(frame, operand, cache=cache).astype(float)
    if cache is not None:
        base_key = ("operand", *_operand_cache_key(operand, offset=0))
        cache[base_key] = base_series

    if offset:
        series = base_series.shift(offset).astype(float)
        if cache is not None:
            full_key = ("operand", *_operand_cache_key(operand, offset=offset))
            cache[full_key] = series
        return series
    return base_series


def indicator_series(frame: pd.DataFrame, operand: Operand) -> pd.Series:
    return indicator_series_normalized(ensure_frame(frame), operand)


def latest_atr(frame: pd.DataFrame, period: int = 14) -> float | None:
    values = atr(ensure_frame(frame), period).dropna()
    if values.empty:
        return None
    return float(values.iloc[-1])
