from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.models import EngineState, RiskSettings
from app.services.risk import RiskManager


def test_risk_rejects_position_above_symbol_limit() -> None:
    decision = RiskManager().check_entry(
        symbol="SPY",
        desired_notional=1500,
        account={"equity": "10000", "buying_power": "20000", "trading_blocked": False},
        positions=[],
        asset={"tradable": True, "status": "active"},
        clock={"is_open": True},
        bar_timestamp=datetime.now(timezone.utc),
        max_data_age_seconds=900,
        settings=RiskSettings(id=1),
        state=EngineState(id=1),
        strategy_max_symbol_pct=10,
        strategy_max_positions=8,
    )
    assert decision.allowed is False
    assert "单只股票" in decision.reason


def test_strategy_limit_is_stricter_than_global_limit_and_explained() -> None:
    decision = RiskManager().check_entry(
        symbol="SPY",
        desired_notional=12000,
        account={"equity": "100000", "buying_power": "200000", "trading_blocked": False},
        positions=[],
        asset={"tradable": True, "status": "active"},
        clock={"is_open": True},
        bar_timestamp=datetime.now(timezone.utc),
        max_data_age_seconds=900,
        settings=RiskSettings(id=1, max_symbol_pct=50),
        state=EngineState(id=1),
        strategy_max_symbol_pct=10,
        strategy_max_positions=8,
    )
    assert decision.allowed is False
    assert "全局 50.0%" in decision.reason
    assert "策略 10.0%" in decision.reason
    assert "本次 $12,000.00" in decision.reason


def test_open_buy_orders_are_included_in_projected_exposure() -> None:
    decision = RiskManager().check_entry(
        symbol="SPY",
        desired_notional=1500,
        account={"equity": "10000", "buying_power": "20000", "trading_blocked": False},
        positions=[],
        asset={"tradable": True, "status": "active"},
        clock={"is_open": True},
        bar_timestamp=datetime.now(timezone.utc),
        max_data_age_seconds=900,
        settings=RiskSettings(id=1, max_symbol_pct=30),
        state=EngineState(id=1),
        strategy_max_symbol_pct=30,
        strategy_max_positions=8,
        open_orders=[
            {
                "symbol": "SPY",
                "side": "buy",
                "status": "accepted",
                "qty": "4",
                "filled_qty": "0",
                "limit_price": "500",
            }
        ],
        reference_price=500,
    )
    assert decision.allowed is False
    assert "待成交 $2,000.00" in decision.reason

@pytest.mark.parametrize("managed,allowed", [(950, True), (0, False), (949, False)])
def test_risk_excludes_only_verified_cash_sweep_units_from_total_exposure_and_count(managed, allowed) -> None:
    settings = RiskSettings(
        id=1,
        max_symbol_pct=50,
        max_total_exposure_pct=80,
        max_positions=2,
        cash_sweep_enabled=True,
        cash_sweep_symbol="SGOV",
    )
    positions = [
        {"symbol": "SGOV", "market_value": "95000", "qty": "950"},
        {"symbol": "AAPL", "market_value": "10000", "qty": "50"},
    ]
    # Only the verified cash-management quantity is exempt from gross limits.
    # Total equity = 100k. AAPL = 10k. SPY desired = 15k. Total active exposure = 25k (25% < 80%).
    # Active positions = AAPL (1) + SPY (1) = 2 <= 2.
    decision = RiskManager().check_entry(
        symbol="SPY",
        desired_notional=15000,
        account={"equity": "100000", "buying_power": "200000", "trading_blocked": False},
        positions=positions,
        asset={"tradable": True, "status": "active"},
        clock={"is_open": True},
        bar_timestamp=datetime.now(timezone.utc),
        max_data_age_seconds=900,
        settings=settings,
        state=EngineState(id=1),
        strategy_max_symbol_pct=50,
        strategy_max_positions=5,
        managed_cash_qty=managed,
    )
    assert decision.allowed is allowed


def test_pending_option_limit_uses_contract_multiplier():
    order = dict(symbol="SPY270115C00600000", side="buy", qty=3, filled_qty=1, limit_price=5)
    assert RiskManager.pending_buy_exposure([order], 99) == {order["symbol"]: 1000}
