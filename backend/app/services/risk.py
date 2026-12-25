from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.models import EngineState, RiskSettings

from .entry_decision import EntryBook, EntryLimits, check_entry_limits
from .instruments import OPTION_MULTIPLIER, is_option_symbol

ET = ZoneInfo("America/New_York")


def as_float(value: Any, default: float = 0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


@dataclass(slots=True)
class RiskDecision:
    allowed: bool
    reason: str = ""
    halt_engine: bool = False


class RiskManager:
    def check_session_limits(
        self, account: dict[str, Any], settings: RiskSettings, state: EngineState
    ) -> RiskDecision:
        equity = as_float(account.get("equity"))
        if not math.isfinite(equity) or equity <= 0 or account.get("trading_blocked"):
            return RiskDecision(False, "账户净值无效或账户禁止交易")
        self.update_equity_state(account=account, state=state)
        day_start = state.day_start_equity if state.day_start_equity is not None else equity
        daily_high = state.daily_high_equity if state.daily_high_equity is not None else equity
        loss = (1 - equity / day_start) * 100
        drawdown = (1 - equity / daily_high) * 100
        if loss + 1e-9 >= (settings.max_daily_loss_pct or 3.0):
            return RiskDecision(False, f"单日亏损达到 {loss:.2f}%", True)
        if drawdown + 1e-9 >= (settings.max_intraday_drawdown_pct or 5.0):
            return RiskDecision(False, f"日内回撤达到 {drawdown:.2f}%", True)
        return RiskDecision(True)

    def update_equity_state(
        self,
        *,
        account: dict[str, Any],
        state: EngineState,
        now: datetime | None = None,
    ) -> None:
        """Persist the session baseline independently from entry signals.

        Alpaca's ``last_equity`` is the previous regular-session close and is a
        safer day-start reference than whichever intraday value happens to be
        observed when the first strategy signal arrives.  The high-water mark
        is refreshed by the engine throughout the session, including while the
        user has new entries paused.
        """
        observed_at = now or datetime.now(UTC)
        if observed_at.tzinfo is None:
            observed_at = observed_at.replace(tzinfo=UTC)
        equity = as_float(account.get("equity"))
        if equity <= 0 or not math.isfinite(equity):
            return
        session_date = observed_at.astimezone(ET).date().isoformat()
        if state.session_date != session_date:
            previous_close = as_float(account.get("last_equity"))
            day_start = (
                previous_close if math.isfinite(previous_close) and previous_close > 0 else equity
            )
            state.session_date = session_date
            state.day_start_equity = day_start
            state.daily_high_equity = max(day_start, equity)
            return
        state.day_start_equity = state.day_start_equity or equity
        state.daily_high_equity = max(state.daily_high_equity or equity, equity)

    def check_entry(
        self,
        *,
        symbol: str,
        desired_notional: float,
        account: dict[str, Any],
        positions: list[dict[str, Any]],
        asset: dict[str, Any],
        clock: dict[str, Any],
        bar_timestamp: datetime,
        max_data_age_seconds: int,
        settings: RiskSettings,
        state: EngineState,
        strategy_max_symbol_pct: float,
        strategy_max_positions: int,
        open_orders: list[dict[str, Any]] | None = None,
        reference_price: float = 0,
        data_fresh: bool | None = None,
        managed_cash_qty: float = 0,
    ) -> RiskDecision:
        if not bool(clock.get("is_open")):
            return RiskDecision(False, "当前不在美股常规交易时段")
        if bool(account.get("trading_blocked")):
            return RiskDecision(False, "Alpaca 账户当前禁止交易")
        if not bool(asset.get("tradable")):
            return RiskDecision(False, f"{symbol} 当前不可交易")
        if str(asset.get("status", "active")).lower() not in {"active", "assetstatus.active"}:
            return RiskDecision(False, f"{symbol} 资产状态不是 active")

        now = datetime.now(UTC)
        timestamp = bar_timestamp
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=UTC)
        if data_fresh is False or (
            data_fresh is None and (now - timestamp).total_seconds() > max_data_age_seconds
        ):
            return RiskDecision(False, "行情数据已过期，拒绝下单")

        equity = as_float(account.get("equity"))
        buying_power = as_float(account.get("buying_power"))
        if not math.isfinite(equity) or equity <= 0:
            return RiskDecision(False, "账户净值无效")
        if not math.isfinite(buying_power) or buying_power <= 0:
            return RiskDecision(False, "可用购买力不足")
        if not math.isfinite(desired_notional) or desired_notional <= 0:
            return RiskDecision(False, "委托申请金额无效")

        session_risk = self.check_session_limits(account, settings, state)
        if not session_risk.allowed:
            return session_risk

        position_map = {str(position.get("symbol")): position for position in positions}
        current_symbol_value = abs(as_float(position_map.get(symbol, {}).get("market_value")))
        pending_by_symbol = self.pending_buy_exposure(open_orders or [], reference_price)
        sweep_symbol = (
            (getattr(settings, "cash_sweep_symbol", None) or "SGOV").upper()
            if getattr(settings, "cash_sweep_enabled", False)
            else None
        )

        values = {}
        for sym, row in position_map.items():
            value = abs(as_float(row.get("market_value"), math.nan))
            qty = as_float(row.get("qty"))
            if not math.isfinite(value) or not math.isfinite(qty):
                return RiskDecision(False, "持仓估值缺失，无法核实敞口")
            if sym == sweep_symbol and 0 < managed_cash_qty <= qty:
                value *= (qty - managed_cash_qty) / qty
            values[sym] = value
        if any(not math.isfinite(value) for value in pending_by_symbol.values()):
            return RiskDecision(False, "挂单估值缺失，无法核实敞口")

        book = EntryBook(
            equity=equity,
            buying_power=buying_power,
            symbol_value=current_symbol_value,
            pending_symbol_value=pending_by_symbol.get(symbol, 0.0),
            total_exposure=sum(values.values()),
            pending_total_exposure=sum(pending_by_symbol.values()),
            active_symbols=frozenset(
                {sym for sym, value in values.items() if value > 0}
                | {sym for sym, value in pending_by_symbol.items() if value > 0}
            ),
        )
        limits = self.entry_limits(settings, strategy_max_symbol_pct, strategy_max_positions)
        reason, _limit = check_entry_limits(
            symbol=symbol, notional=desired_notional, book=book, limits=limits
        )
        if reason:
            return RiskDecision(False, reason)
        return RiskDecision(True)

    @staticmethod
    def entry_limits(
        settings: RiskSettings, strategy_max_symbol_pct: float, strategy_max_positions: int
    ) -> EntryLimits:
        return EntryLimits(
            global_symbol_pct=settings.max_symbol_pct or 10.0,
            strategy_symbol_pct=strategy_max_symbol_pct,
            total_exposure_pct=settings.max_total_exposure_pct or 80.0,
            max_positions=min(settings.max_positions or 8, strategy_max_positions),
        )

    @staticmethod
    def pending_buy_exposure(
        orders: list[dict[str, Any]], reference_price: float
    ) -> dict[str, float]:
        exposure: dict[str, float] = {}
        for order in orders:
            side = str(order.get("side", "")).lower()
            status = str(order.get("status", "")).lower()
            client_order_id = str(order.get("client_order_id") or "")
            # Entries add exposure: long buys, plus QuantPilot short-sale entries.
            # Buys that cover a short (bracket legs, qp-c- exits) reduce it instead.
            short_entry = "sell" in side and (
                bool(order.get("_entry")) or client_order_id.startswith("qp-x-")
            )
            cover = "buy" in side and (
                client_order_id.startswith("qp-c-") or bool(order.get("parent_order_id"))
            )
            if ("buy" not in side and not short_entry) or cover:
                continue
            if not order.get("_cycle_entry") and status in {
                "filled",
                "canceled",
                "cancelled",
                "expired",
                "rejected",
            }:
                continue
            symbol = str(order.get("symbol", "")).upper()
            if not symbol:
                continue
            if "_reserved_notional" in order:
                value = as_float(order["_reserved_notional"], math.inf)
                exposure[symbol] = exposure.get(symbol, 0) + (value if value >= 0 else math.inf)
                continue
            notional = as_float(order.get("_estimated_notional") or order.get("notional"))
            total_qty = as_float(order.get("qty"))
            filled_qty = as_float(order.get("filled_qty"))
            if order.get("_cycle_entry"):
                filled_qty = 0.0
            if notional > 0 and total_qty > 0:
                notional *= max(0.0, total_qty - filled_qty) / total_qty
            if notional <= 0:
                qty = max(0.0, total_qty - filled_qty)
                price = (
                    as_float(order.get("limit_price"))
                    or as_float(order.get("stop_price"))
                    or reference_price
                )
                notional = qty * price * (OPTION_MULTIPLIER if is_option_symbol(symbol) else 1)
            if not math.isfinite(notional) or notional <= 0 and total_qty > filled_qty:
                notional = math.inf
            exposure[symbol] = exposure.get(symbol, 0.0) + max(0.0, notional)
        return exposure
