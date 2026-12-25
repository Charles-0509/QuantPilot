from __future__ import annotations

import warnings

import app.services.indicators as indicators_module
import app.services.rules as rules_module
import numpy as np
import pandas as pd
import pytest
from app.schemas import Condition, ConditionGroup, Operand
from app.services.indicators import indicator_series
from app.services.rules import RuleResult, evaluate_latest, evaluate_tree


def frame(values: list[float]) -> pd.DataFrame:
    index = pd.date_range("2025-01-01", periods=len(values), freq="D", tz="UTC")
    close = pd.Series(values, index=index)
    return pd.DataFrame(
        {
            "open": close,
            "high": close + 1,
            "low": close - 1,
            "close": close,
            "volume": 1000,
        },
        index=index,
    )


def test_crosses_above_only_fires_on_cross() -> None:
    data = frame([8, 9, 10, 12, 13])
    rule = ConditionGroup.model_validate(
        {
            "type": "group",
            "op": "AND",
            "children": [
                {
                    "type": "condition",
                    "left": {"kind": "price", "field": "close"},
                    "operator": "crosses_above",
                    "right": {"kind": "number", "value": 10},
                }
            ],
        }
    )
    result = evaluate_tree(data, rule)
    assert result.tolist() == [False, False, False, True, False]


def test_highest_excludes_current_bar() -> None:
    data = frame([10, 11, 12, 50])
    operand = Operand.model_validate(
        {
            "kind": "indicator",
            "indicator": "HIGHEST",
            "field": "value",
            "params": {"period": 3, "exclude_current": True},
        }
    )
    result = indicator_series(data, operand)
    assert result.iloc[-1] == 12


def _nested_rule_dict() -> dict:
    return {
        "type": "group",
        "op": "AND",
        "children": [
            {
                "type": "condition",
                "left": {"kind": "indicator", "indicator": "EMA", "params": {"period": 5}},
                "operator": ">",
                "right": {"kind": "indicator", "indicator": "EMA", "params": {"period": 10}},
                "label": "ema_fast_gt_slow",
            },
            {
                "type": "group",
                "op": "OR",
                "children": [
                    {
                        "type": "condition",
                        "left": {"kind": "indicator", "indicator": "RSI", "params": {"period": 6}},
                        "operator": ">",
                        "right": {"kind": "number", "value": 50},
                        "label": "rsi_gt_50",
                    },
                    {
                        "type": "condition",
                        "left": {
                            "kind": "indicator",
                            "indicator": "MACD",
                            "field": "macd",
                            "params": {"fast": 5, "slow": 10, "signal": 4},
                        },
                        "operator": ">",
                        "right": {
                            "kind": "indicator",
                            "indicator": "MACD",
                            "field": "signal",
                            "params": {"fast": 5, "slow": 10, "signal": 4},
                        },
                        "label": "macd_gt_signal",
                    },
                ],
            },
            {
                "type": "condition",
                "left": {"kind": "price", "field": "close"},
                "operator": "<",
                "right": {
                    "kind": "indicator",
                    "indicator": "BOLLINGER",
                    "field": "upper",
                    "params": {"period": 10, "std": 2},
                },
                "label": "close_lt_bb_upper",
            },
        ],
    }


def test_evaluate_latest_and_tree_call_ensure_frame_once(monkeypatch: pytest.MonkeyPatch) -> None:
    data = frame([10 + i * 0.5 for i in range(40)])
    rule_dict = _nested_rule_dict()
    rule_model = ConditionGroup.model_validate(rule_dict)

    ensure_calls = 0
    original_ensure = indicators_module.ensure_frame

    def counted_ensure(df: pd.DataFrame) -> pd.DataFrame:
        nonlocal ensure_calls
        ensure_calls += 1
        return original_ensure(df)

    monkeypatch.setattr(indicators_module, "ensure_frame", counted_ensure)
    monkeypatch.setattr(rules_module, "ensure_frame", counted_ensure)

    evaluate_latest(data, rule_model)
    assert ensure_calls == 1

    ensure_calls = 0
    evaluate_tree(data, rule_model)
    assert ensure_calls == 1

    ensure_calls = 0
    evaluate_latest(data, rule_dict)
    assert ensure_calls == 1

    ensure_calls = 0
    evaluate_tree(data, rule_dict)
    assert ensure_calls == 1


def test_evaluate_latest_deduplicates_operands_and_multi_output_indicators(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = frame([100 + (i % 7) - 3 + i * 0.4 for i in range(60)])
    rule = ConditionGroup.model_validate(
        {
            "type": "group",
            "op": "AND",
            "children": [
                # Duplicate RSI(14) across two conditions and with offset=1
                {
                    "type": "condition",
                    "left": {"kind": "indicator", "indicator": "RSI", "params": {"period": 14}},
                    "operator": ">",
                    "right": {"kind": "number", "value": 40},
                    "label": "rsi_gt_40",
                },
                {
                    "type": "condition",
                    "left": {"kind": "indicator", "indicator": "RSI", "params": {"period": 14}},
                    "operator": ">=",
                    "right": {
                        "kind": "indicator",
                        "indicator": "RSI",
                        "params": {"period": 14},
                        "offset": 1,
                    },
                    "label": "rsi_rising",
                },
                # Shared MACD outputs: macd, signal, histogram
                {
                    "type": "condition",
                    "left": {
                        "kind": "indicator",
                        "indicator": "MACD",
                        "field": "macd",
                        "params": {"fast": 12, "slow": 26, "signal": 9},
                    },
                    "operator": ">",
                    "right": {
                        "kind": "indicator",
                        "indicator": "MACD",
                        "field": "signal",
                        "params": {"signal": 9, "slow": 26, "fast": 12},
                    },
                    "label": "macd_gt_signal",
                },
                {
                    "type": "condition",
                    "left": {
                        "kind": "indicator",
                        "indicator": "MACD",
                        "field": "histogram",
                        "params": {"fast": 12, "slow": 26, "signal": 9},
                    },
                    "operator": ">",
                    "right": {"kind": "number", "value": 0},
                    "label": "macd_hist_pos",
                },
                # Shared BOLLINGER outputs: upper, middle, lower
                {
                    "type": "condition",
                    "left": {
                        "kind": "indicator",
                        "indicator": "BOLLINGER",
                        "field": "upper",
                        "params": {"period": 20, "std": 2},
                    },
                    "operator": ">",
                    "right": {
                        "kind": "indicator",
                        "indicator": "BOLLINGER",
                        "field": "lower",
                        "params": {"std": 2, "period": 20},
                    },
                    "label": "bb_upper_gt_lower",
                },
                {
                    "type": "condition",
                    "left": {"kind": "price", "field": "close"},
                    "operator": ">=",
                    "right": {
                        "kind": "indicator",
                        "indicator": "BOLLINGER",
                        "field": "middle",
                        "params": {"period": 20, "std": 2},
                    },
                    "label": "close_ge_bb_mid",
                },
            ],
        }
    )

    counts = {"rsi": 0, "ema": 0, "sma": 0}
    orig_rsi = indicators_module.rsi
    orig_ema = indicators_module.ema
    orig_sma = indicators_module.sma

    def counted_rsi(series: pd.Series, period: int = 14) -> pd.Series:
        counts["rsi"] += 1
        return orig_rsi(series, period)

    def counted_ema(series: pd.Series, period: int) -> pd.Series:
        counts["ema"] += 1
        return orig_ema(series, period)

    def counted_sma(series: pd.Series, period: int) -> pd.Series:
        counts["sma"] += 1
        return orig_sma(series, period)

    monkeypatch.setattr(indicators_module, "rsi", counted_rsi)
    monkeypatch.setattr(indicators_module, "ema", counted_ema)
    monkeypatch.setattr(indicators_module, "sma", counted_sma)

    result = evaluate_latest(data, rule)
    assert result.timestamp == data.index[-1]
    # RSI(14) appears 3 times (twice offset=0, once offset=1) -> computed once
    assert counts["rsi"] == 1
    # MACD(12, 26, 9) appears 3 times (macd, signal, histogram) -> 3 EMAs total (fast, slow, signal)
    assert counts["ema"] == 3
    # BOLLINGER(20, 2) appears 3 times (upper, lower, middle) -> 1 SMA total
    assert counts["sma"] == 1


def test_dict_rule_validated_once_per_call(monkeypatch: pytest.MonkeyPatch) -> None:
    data = frame([10, 11, 12, 13, 14])
    rule_dict = {
        "type": "group",
        "op": "AND",
        "children": [
            {
                "type": "condition",
                "left": {"kind": "price", "field": "close"},
                "operator": ">",
                "right": {"kind": "number", "value": 10},
                "label": "gt_10",
            },
            {
                "type": "condition",
                "left": {"kind": "price", "field": "close"},
                "operator": "<",
                "right": {"kind": "number", "value": 20},
                "label": "lt_20",
            },
        ],
    }

    group_validations = 0
    orig_validate = ConditionGroup.model_validate

    def counted_validate(cls, *args, **kwargs):
        nonlocal group_validations
        group_validations += 1
        return orig_validate.__func__(cls, *args, **kwargs)

    monkeypatch.setattr(ConditionGroup, "model_validate", classmethod(counted_validate))

    res = evaluate_latest(data, rule_dict)
    assert res.matched is True
    assert res.labels == ["gt_10", "lt_20"]
    assert group_validations == 1


def test_evaluate_latest_equivalence_preorder_labels_negation_and_operators() -> None:
    # Last bar: close=9, prev close=11 -> crosses_below 10 is True, close > 10 is False
    data = frame([12, 11, 10, 11, 9])
    rule_dict = {
        "type": "group",
        "op": "AND",
        "negate": True,
        "children": [
            {
                "type": "condition",
                "left": {"kind": "price", "field": "close"},
                "operator": "<",
                "right": {"kind": "price", "field": "close", "offset": 1},
                "label": "leaf_1_falling",
            },
            {
                "type": "group",
                "op": "OR",
                "children": [
                    {
                        "type": "condition",
                        "left": {"kind": "price", "field": "close"},
                        "operator": ">",
                        "right": {"kind": "number", "value": 10},
                        "label": "leaf_2_false",
                    },
                    {
                        "type": "condition",
                        "left": {"kind": "price", "field": "close"},
                        "operator": "crosses_below",
                        "right": {"kind": "number", "value": 10},
                        "label": "leaf_3_cross_below",
                    },
                ],
            },
            {
                "type": "condition",
                "left": {"kind": "price", "field": "close"},
                "operator": "crosses_above",
                "right": {"kind": "number", "value": 10},
                "label": "leaf_4_cross_above_false",
            },
        ],
    }
    rule_model = ConditionGroup.model_validate(rule_dict)

    # Unnegated root: leaf_1 (True) AND (leaf_2 (False) OR leaf_3 (True)) AND leaf_4 (False) -> False
    # Negated root: ~False -> True
    # Pre-order labels of all leaves that are True on latest bar: leaf_1_falling, leaf_3_cross_below
    res_model = evaluate_latest(data, rule_model)
    res_dict = evaluate_latest(data, rule_dict)
    tree_series = evaluate_tree(data, rule_model)

    assert res_model == res_dict
    assert res_model.matched is True
    assert bool(tree_series.iloc[-1]) is True
    assert res_model.timestamp == data.index[-1]
    assert res_model.labels == ["leaf_1_falling", "leaf_3_cross_below"]

    # Also verify unmatched root (negate=False) still returns every matched leaf label in pre-order
    unnegated = rule_model.model_copy(update={"negate": False})
    res_unmatched = evaluate_latest(data, unnegated)
    assert res_unmatched.matched is False
    assert res_unmatched.labels == ["leaf_1_falling", "leaf_3_cross_below"]


def test_guardrails_empty_frame_immutability_errors_and_ephemeral_cache() -> None:
    # Empty frame returns RuleResult(False, None, [])
    empty_df = frame([])
    simple_rule = ConditionGroup.model_validate(
        {
            "type": "group",
            "op": "AND",
            "children": [
                {
                    "type": "condition",
                    "left": {"kind": "price", "field": "close"},
                    "operator": ">",
                    "right": {"kind": "number", "value": 10},
                    "label": "gt_10",
                }
            ],
        }
    )
    assert evaluate_latest(empty_df, simple_rule) == RuleResult(False, None, [])

    # Unsorted string-typed frame is normalized by direct indicator_series and never mutated in place
    raw_index = pd.to_datetime(["2025-01-03", "2025-01-01", "2025-01-02"], utc=True)
    raw = pd.DataFrame(
        {
            "open": ["30", "10", "20"],
            "high": ["31", "11", "21"],
            "low": ["29", "9", "19"],
            "close": ["30", "10", "20"],
            "volume": ["100", "100", "100"],
        },
        index=raw_index,
    )
    raw_snapshot = raw.copy(deep=True)
    close_series = indicator_series(raw, Operand(kind="price", field="close"))
    assert close_series.tolist() == [10.0, 20.0, 30.0]
    pd.testing.assert_frame_equal(raw, raw_snapshot)

    latest_res = evaluate_latest(raw, simple_rule)
    assert latest_res.matched is True
    assert latest_res.timestamp == pd.Timestamp("2025-01-03", tz="UTC")
    pd.testing.assert_frame_equal(raw, raw_snapshot)

    # Ephemeral cache does not leak across calls on different DataFrames
    res_low = evaluate_latest(frame([1, 2, 3]), simple_rule)
    res_high = evaluate_latest(frame([20, 21, 22]), simple_rule)
    assert res_low.matched is False
    assert res_low.labels == []
    assert res_high.matched is True
    assert res_high.labels == ["gt_10"]

    # Missing OHLCV column raises ValueError
    with pytest.raises(ValueError, match="K线缺少字段"):
        evaluate_latest(pd.DataFrame({"close": [1, 2]}), simple_rule)

    # Unsupported operator raises ValueError
    bad_condition = Condition.model_construct(
        type="condition",
        left=Operand(kind="price", field="close"),
        operator="!=",
        right=Operand(kind="number", value=10),
        label="",
    )
    with pytest.raises(ValueError, match="不支持的比较运算"):
        evaluate_tree(frame([10, 11]), bad_condition)

    # Unsupported indicator raises ValueError
    bad_operand = Operand.model_construct(
        kind="indicator",
        indicator="UNKNOWN",
        field="value",
        params={},
        value=None,
        offset=0,
    )
    with pytest.raises(ValueError, match="不支持的指标"):
        indicator_series(frame([10, 11]), bad_operand)


def test_roc_emits_no_future_warning_and_propagates_nan() -> None:
    operand = Operand.model_validate(
        {
            "kind": "indicator",
            "indicator": "ROC",
            "field": "value",
            "params": {"period": 1},
        }
    )
    finite_df = frame([100.0, 110.0, 121.0])
    nan_df = frame([100.0, np.nan, 110.0, 121.0])

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", FutureWarning)
        finite_roc = indicator_series(finite_df, operand)
        nan_roc = indicator_series(nan_df, operand)

    future_warnings = [w for w in caught if issubclass(w.category, FutureWarning)]
    assert not future_warnings
    assert pd.isna(finite_roc.iloc[0])
    assert finite_roc.iloc[1] == pytest.approx(10.0)
    assert finite_roc.iloc[2] == pytest.approx(10.0)
    # With fill_method=None, NaN is propagated rather than forward-filled to 0.0%.
    assert pd.isna(nan_roc.iloc[0])
    assert pd.isna(nan_roc.iloc[1])
    assert pd.isna(nan_roc.iloc[2])
    assert nan_roc.iloc[3] == pytest.approx(10.0)


def test_operand_indicator_field_normalization_and_validation() -> None:
    from pydantic import ValidationError

    # Legacy "value" or missing field normalizes to canonical default on multi-output indicators
    assert (
        Operand.model_validate(
            {"kind": "indicator", "indicator": "BOLLINGER", "field": "value"}
        ).field
        == "middle"
    )
    assert Operand.model_validate({"kind": "indicator", "indicator": "BOLLINGER"}).field == "middle"
    assert (
        Operand.model_validate(
            {"kind": "indicator", "indicator": "BOLLINGER", "field": "upper"}
        ).field
        == "upper"
    )

    assert (
        Operand.model_validate({"kind": "indicator", "indicator": "MACD", "field": "value"}).field
        == "macd"
    )
    assert Operand.model_validate({"kind": "indicator", "indicator": "MACD"}).field == "macd"
    assert (
        Operand.model_validate(
            {"kind": "indicator", "indicator": "MACD", "field": "histogram"}
        ).field
        == "histogram"
    )

    # Single-output indicators normalize missing field to "value"
    assert Operand.model_validate({"kind": "indicator", "indicator": "SMA"}).field == "value"
    assert (
        Operand.model_validate(
            {"kind": "indicator", "indicator": "HIGHEST", "field": "value"}
        ).field
        == "value"
    )

    # Unknown fields fail with a clear Chinese error message
    with pytest.raises(ValidationError, match="指标 BOLLINGER 不支持输出字段 'invalid'"):
        Operand.model_validate({"kind": "indicator", "indicator": "BOLLINGER", "field": "invalid"})

    with pytest.raises(ValidationError, match="指标 MACD 不支持输出字段 'upper'"):
        Operand.model_validate({"kind": "indicator", "indicator": "MACD", "field": "upper"})

    with pytest.raises(ValidationError, match="指标 SMA 不支持输出字段 'upper'"):
        Operand.model_validate({"kind": "indicator", "indicator": "SMA", "field": "upper"})
