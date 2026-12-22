"""Checklist 07: simultaneous entries compete for capital by an explicit, shared rule."""

import pandas as pd
from app.schemas import RuleDefinition
from app.services.backtest import run_backtest
from app.services.engine import TradingEngine


def bars(closes) -> pd.DataFrame:
    index = pd.date_range("2026-01-05 05:00", periods=len(closes), freq="D", tz="UTC")
    return pd.DataFrame(
        {"open": closes, "high": closes, "low": closes, "close": closes, "volume": 1e6}, index=index
    )


def rule(symbols, allocation, **position) -> RuleDefinition:
    return RuleDefinition.model_validate(
        {
            "name": "A",
            "symbols": symbols,
            "timeframe": "1Day",
            "warmup_bars": 30,
            "entry": {
                "children": [
                    {
                        "type": "condition",
                        "left": {"kind": "price", "field": "close"},
                        "operator": ">",
                        "right": {"kind": "number", "value": 100},
                    }
                ]
            },
            "exit": {"children": []},
            "position": {
                "mode": "percent_equity",
                "value": 10,
                "allocation": allocation,
                "score_lookback": 5,
                **position,
            },
            "risk": {"max_symbol_pct": 100, "max_positions": 1},
        }
    )


# Both trigger on the same bar; BBB rose more over the lookback.
FRAMES = {
    "AAA": bars([100] * 30 + [101, 101, 101]),
    "BBB": bars([100] * 25 + [95] * 5 + [104, 104, 104]),
}


def winner(definition: RuleDefinition) -> tuple[str, list[dict]]:
    result = run_backtest(definition, {s: FRAMES[s] for s in definition.symbols}, slippage_bps=0)
    filled = [item for item in result.decisions if item["status"] == "filled"]
    return filled[0]["symbol"], result.decisions


def test_list_order_takes_the_first_symbol_and_explains_the_loser() -> None:
    first, decisions = winner(rule(["AAA", "BBB"], "list_order"))
    assert first == "AAA"
    loser = next(
        item for item in decisions if item["symbol"] == "BBB" and item["status"] == "rejected"
    )
    assert loser["reason"] == "持仓数量已达到 1 只" and loser["priority_rank"] == 2
    swapped, _ = winner(rule(["BBB", "AAA"], "list_order"))
    assert swapped == "BBB"


def test_score_mode_is_independent_of_input_order() -> None:
    assert winner(rule(["AAA", "BBB"], "score"))[0] == "BBB"
    assert winner(rule(["BBB", "AAA"], "score"))[0] == "BBB"
    # The engine orders the same candidates identically.
    candidates = [(symbol, FRAMES[symbol].iloc[:31]) for symbol in ("AAA", "BBB")]
    ordered = TradingEngine._allocation_order(rule(["AAA", "BBB"], "score"), candidates)
    assert [item[0] for item in ordered] == ["BBB", "AAA"]
    listed = TradingEngine._allocation_order(rule(["AAA", "BBB"], "list_order"), candidates)
    assert [item[0] for item in listed] == ["AAA", "BBB"]


def test_budget_split_shares_cash_between_simultaneous_entries() -> None:
    definition = RuleDefinition.model_validate(
        {
            **rule(["AAA", "BBB"], "budget_split").model_dump(),
            "position": {"mode": "percent_equity", "value": 100, "allocation": "budget_split"},
            "risk": {"max_symbol_pct": 100, "max_positions": 5},
        }
    )
    result = run_backtest(definition, FRAMES, slippage_bps=0)
    filled = [item for item in result.decisions if item["status"] == "filled"]
    assert {item["symbol"] for item in filled} == {"AAA", "BBB"}
    assert all(abs(item["approved_notional"] - 50_000) < 200 for item in filled)
