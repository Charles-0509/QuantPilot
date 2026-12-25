from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pandas as pd

from app.schemas import Condition, ConditionGroup, ConditionNode, Operand, RuleDefinition

from .indicators import ensure_frame, indicator_series_normalized


@dataclass(slots=True)
class RuleResult:
    matched: bool
    timestamp: pd.Timestamp | None
    labels: list[str]


def _normalize_node(node: ConditionNode | dict) -> ConditionNode:
    if isinstance(node, dict):
        if node.get("type") == "condition":
            return Condition.model_validate(node)
        return ConditionGroup.model_validate(node)
    return node


def _evaluate_condition(
    frame: pd.DataFrame,
    condition: Condition,
    cache: dict[Any, Any] | None = None,
) -> pd.Series:
    left = indicator_series_normalized(frame, condition.left, cache=cache)
    right = indicator_series_normalized(frame, condition.right, cache=cache)
    operator = condition.operator

    if operator == ">":
        result = left > right
    elif operator == ">=":
        result = left >= right
    elif operator == "<":
        result = left < right
    elif operator == "<=":
        result = left <= right
    elif operator == "==":
        result = left == right
    elif operator == "crosses_above":
        result = (left > right) & (left.shift(1) <= right.shift(1))
    elif operator == "crosses_below":
        result = (left < right) & (left.shift(1) >= right.shift(1))
    else:
        raise ValueError(f"不支持的比较运算: {operator}")
    return result.fillna(False)


def _evaluate_node(
    frame: pd.DataFrame,
    node: ConditionNode | dict,
    cache: dict[Any, Any],
    labels: list[str] | None = None,
) -> pd.Series:
    normalized_node = _normalize_node(node)
    if isinstance(normalized_node, Condition):
        result = _evaluate_condition(frame, normalized_node, cache)
        if labels is not None and not result.empty and bool(result.iloc[-1]):
            labels.append(normalized_node.label or _condition_text(normalized_node))
        return result

    if not normalized_node.children:
        result = pd.Series(False, index=frame.index, dtype=bool)
    else:
        children = [
            _evaluate_node(frame, child, cache, labels) for child in normalized_node.children
        ]
        result = children[0].copy()
        for child in children[1:]:
            result = result & child if normalized_node.op == "AND" else result | child
    if normalized_node.negate:
        result = ~result
    return result.fillna(False)


def evaluate_tree(
    frame: pd.DataFrame,
    node: ConditionNode | dict,
    *,
    normalized: bool = False,
    cache: dict[Any, Any] | None = None,
) -> pd.Series:
    normalized_frame = frame if normalized else ensure_frame(frame)
    indicator_cache: dict[Any, Any] = {} if cache is None else cache
    return _evaluate_node(normalized_frame, node, indicator_cache)


def evaluate_latest(frame: pd.DataFrame, node: ConditionNode | dict) -> RuleResult:
    normalized_frame = ensure_frame(frame)
    if normalized_frame.empty:
        return RuleResult(False, None, [])
    cache: dict[Any, Any] = {}
    labels: list[str] = []
    result = _evaluate_node(normalized_frame, node, cache, labels)
    return RuleResult(
        matched=bool(result.iloc[-1]),
        timestamp=normalized_frame.index[-1],
        labels=labels,
    )


def _operand_text(operand: Operand) -> str:
    if operand.kind == "number":
        return str(operand.value)
    if operand.kind == "price":
        return str(operand.field)
    return f"{operand.indicator}({','.join(f'{k}={v}' for k, v in operand.params.items())})"


def _condition_text(condition: Condition) -> str:
    return f"{_operand_text(condition.left)} {condition.operator} {_operand_text(condition.right)}"


def required_history(definition: RuleDefinition) -> int:
    """Calculate the minimum history needed by every rule operand."""

    def visit(node: Any) -> int:
        if getattr(node, "type", None) == "condition":
            required = max(
                operand_required_history(node.left),
                operand_required_history(node.right),
            )
            if node.operator in {"crosses_above", "crosses_below"}:
                required += 1
            return required
        return max((visit(child) for child in node.children), default=1)

    required = max(visit(definition.entry), visit(definition.exit))
    for guard in (definition.order.stop_loss, definition.order.take_profit):
        if guard is not None and guard.mode == "atr":
            required = max(required, guard.atr_period)
    return required


def operand_required_history(operand: Any) -> int:
    offset = max(0, int(operand.offset or 0))
    if operand.kind != "indicator":
        return 1 + offset
    params = operand.params or {}
    name = str(operand.indicator)

    def positive_int(key: str, default: int) -> int:
        try:
            return max(1, int(params.get(key, default)))
        except (TypeError, ValueError):
            return default

    if name in {"SMA", "EMA", "BOLLINGER", "ATR", "VOLUME_SMA", "DEVIATION"}:
        required = positive_int("period", 20 if name != "ATR" else 14)
    elif name == "RSI":
        required = positive_int("period", 14) + 1
    elif name == "MACD":
        slow = positive_int("slow", 26)
        signal = positive_int("signal", 9)
        required = slow + signal
    elif name == "ROC":
        required = positive_int("period", 12) + 1
    elif name in {"HIGHEST", "LOWEST"}:
        required = positive_int("period", 20)
        if bool(params.get("exclude_current", True)):
            required += 1
    else:
        required = 1
    return required + offset
