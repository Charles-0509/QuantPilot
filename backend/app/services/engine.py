from __future__ import annotations

import asyncio
import hashlib
import math
import uuid
import logging
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, time as datetime_time, timedelta, timezone
from typing import Any, AsyncIterator
from zoneinfo import ZoneInfo

import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.config import Settings
from app.database import SessionLocal
from app.models import (
    EngineState,
    EventLog,
    ExecutionIncident,
    MarketBar,
    OrderRecord,
    RiskAction,
    RiskSettings,
    Signal,
    Strategy,
    StrategyPosition,
    WatchlistItem,
)
from app.schemas import RuleDefinition
from .broker_service import BrokerService

from .alpaca_service import (
    AlpacaAmbiguousOrderError,
    AlpacaTransientError,
)

from .indicators import latest_atr
from .instruments import (
    days_to_expiry,
    choose_contract,
    is_option_symbol,
    parse_option_symbol,
    round_option_price,
    underlying_of,
)
from .risk import RiskManager, as_float
from .rules import RuleResult, required_history, operand_required_history, evaluate_latest
from .sizing import normalize_entry_qty
from . import execution_scope
from .entry_decision import bars_since_entry, entry_eligibility, requested_entry_qty
from .backtest import signal_score
from .strategy_safety import (
    TERMINAL_ORDER_STATUSES,
    strategy_has_unresolved_execution,
    user_has_unresolved_execution,
)
from .websocket import websocket_manager

logger = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")


TIMEFRAME_SECONDS = {
    "5Min": 300,
    "15Min": 900,
    "30Min": 1800,
    "1Hour": 3600,
    "1Day": 86400,
}

EVALUATION_INTERVAL_SECONDS = 15
CLOSED_MARKET_INTERVAL_SECONDS = 60
RECONCILE_INTERVAL_SECONDS = 60
RISK_SNAPSHOT_INTERVAL_SECONDS = 60
CONNECTION_ERROR_LOG_INTERVAL_SECONDS = 300
INSUFFICIENT_DATA_LOG_INTERVAL_SECONDS = 300
PENDING_RECONCILIATION_TIMEOUT_SECONDS = 300
PENDING_RECONCILIATION_MIN_MISSES = 3
INVARIANT_SNAPSHOT_RETRY_DELAYS = (0.5, 1.0, 2.0)
BROKER_SHORT_REASON = "券商账户出现空头持仓"
OWNED_EXCEEDS_REASON = "策略归属数量超过 券商实际多头持仓"
RESERVED_EXCEEDS_REASON = "开放卖单数量超过 券商实际多头持仓"
INVARIANT_SNAPSHOT_ATTEMPTS = len(INVARIANT_SNAPSHOT_RETRY_DELAYS) + 1
ENTRY_FILL_LAG_WINDOW_SECONDS = 180
OWNERSHIP_LAG_ESCALATE_SECONDS = 600
OWNERSHIP_LAG_REASON = "券商持仓尚未反映已成交买单，暂停新订单等待对账"
HOLD_REASON_PREFIX = "执行安全核对中："
UNRESOLVED_ORDER_STATUSES = ("pending_submission", "pending_reconciliation")
# Signal actions. Long strategies keep the original buy/sell pair; short
# strategies sell to open ("short") and buy to cover ("cover").
ENTRY_ACTIONS = ("buy", "short")
SHORT_ACTIONS = ("short", "cover")
ORDER_SIDE_FOR_ACTION = {"buy": "buy", "sell": "sell", "short": "sell", "cover": "buy"}


class StrategyOrderCancellationError(RuntimeError):
    """At least one strategy-owned open order could not be cancelled safely."""

    def __init__(self, order_ids: list[str]):
        self.order_ids = order_ids
        super().__init__("策略自有未成交订单未能全部取消，已中止本次平仓")


class StrategyExecutionActiveError(RuntimeError):
    """A strategy cannot stop while it still owns execution state or positions."""

    def __init__(self):
        super().__init__("该策略仍有持仓、待对账信号或未结订单，暂不能停用")


class ConnectionReconfigurationBlockedError(RuntimeError):
    """Paper credentials cannot change while the old account owns execution state."""

    def __init__(self):
        super().__init__("仍有策略持仓、待对账信号或未结订单，暂不能更换券商、账户或连接配置")


class ExecutionQuarantineError(RuntimeError):
    """Automatic trading remains paused until long-only invariants are restored."""

    def __init__(self):
        super().__init__("仍有未解除的执行安全隔离，请先确认持仓和开放卖单")


class LongOnlyInvariantError(RuntimeError):
    def __init__(self, symbol: str, reason: str):
        self.symbol = symbol.upper()
        self.reason = reason
        super().__init__(reason)


@dataclass(slots=True)
class PreparedStrategy:
    strategy: Strategy
    definition: RuleDefinition


@dataclass(slots=True)
class EvaluationSnapshot:
    clock: dict[str, Any]
    account: dict[str, Any]
    positions: list[dict[str, Any]]
    position_map: dict[str, dict[str, Any]]
    open_orders: list[dict[str, Any]]
    bars_by_timeframe: dict[str, dict[str, pd.DataFrame]]


class TradingEngine:
    def __init__(self, settings: Settings, alpaca: BrokerService, user_id: int = 1):
        self.settings = settings
        self.alpaca = alpaca
        self.user_id = user_id
        self.risk = RiskManager()
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._order_submission_lock = asyncio.Lock()
        self._last_evaluated: dict[tuple[str, str], str] = {}
        self._last_reconcile = datetime.min.replace(tzinfo=timezone.utc)
        self._next_strategy_evaluation = datetime.min.replace(tzinfo=timezone.utc)
        self._stream_signature: tuple[str, ...] = ()
        self._connection_failure_active = False
        self._last_connection_error_log = datetime.min.replace(tzinfo=timezone.utc)
        self._last_insufficient_data_log: dict[tuple[str, str], datetime] = {}
        self._last_pending_wait_log = datetime.min.replace(tzinfo=timezone.utc)
        self._stream_limit_error_active = False
        self._abort_new_orders_for_cycle = False
        self._monotonic = time.monotonic
        self._stream_failure_count = 0
        self._next_stream_retry_monotonic = 0.0
        self._stream_recovery_pending = False
        self._last_risk_snapshot = datetime.min.replace(tzinfo=timezone.utc)
        self._evaluation_status: dict[tuple[str, str], dict[str, Any]] = {}
        self._last_evaluation_stall_log = datetime.min.replace(tzinfo=timezone.utc)
        self._protection_log_at: dict[tuple[str, str, str], datetime] = {}
        self.market_open_observed = False
        self._preopen_checked_for: str | None = None

    async def _preopen_check(self, prepared: list[PreparedStrategy], clock: dict[str, Any]) -> None:
        """Probe the broker and load strategy bars once, shortly before the open."""
        next_open = self._payload_datetime(clock.get("next_open"))
        now = datetime.now(timezone.utc)
        if (next_open is None or self._preopen_checked_for == next_open.isoformat()
                or not timedelta(0) < next_open - now <= timedelta(minutes=10)):
            return
        self._preopen_checked_for = next_open.isoformat()
        try:
            probe = getattr(self.alpaca, "probe_connection", None)
            if probe is not None:
                await asyncio.to_thread(probe)
            bars = await self._fetch_grouped_bars(prepared)
            missing = sorted({symbol for item in prepared for symbol in item.definition.symbols
                              if (bars.get(item.definition.timeframe) or {}).get(symbol) is None
                              or (bars.get(item.definition.timeframe) or {}).get(symbol).empty})
        except Exception as exc:
            self._preopen_checked_for = None
            await self.log("warning", "connection", f"开盘前预检失败，将在下一轮重试：{type(exc).__name__}")
            return
        if missing:
            await self.log("warning", "market_data", f"开盘前预检：缺少K线 {'、'.join(missing[:10])}")
        else:
            await self.log("info", "market_data", "开盘前预检通过：券商连接与策略K线可用")

    async def _warn_evaluation_stalls(self) -> None:
        health = self.evaluation_health(self.market_open_observed)
        now = datetime.now(timezone.utc)
        if health['stalled'] and now - self._last_evaluation_stall_log >= timedelta(minutes=30):
            self._last_evaluation_stall_log = now
            await self.log('warning', 'strategy', f"策略评估心跳滞后：{'、'.join(health['stalled'][:8])}",
                           {'stalled': health['stalled']})

    def _record_evaluation(self, strategy: Strategy, symbol: str, timeframe: str, outcome: str,
                           bar: Any = None, **extra: Any) -> None:
        self._evaluation_status[(strategy.id, symbol)] = {
            'strategy_id': strategy.id, 'strategy_name': strategy.name, 'symbol': symbol,
            'timeframe': timeframe, 'outcome': outcome,
            'bar_timestamp': bar.isoformat() if hasattr(bar, 'isoformat') else bar,
            'checked_at': datetime.now(timezone.utc).isoformat(), **extra,
        }

    def evaluation_health(self, market_open: bool, now: datetime | None = None) -> dict[str, Any]:
        """Per strategy/symbol heartbeat: distinguishes no trigger from stalled evaluation."""
        now = now or datetime.now(timezone.utc)
        # Bars only exist in the session: before the first bar of the day completes,
        # yesterday's last bar is the newest one possible, so age counts from the open.
        session_open = now.astimezone(ET).replace(hour=9, minute=30, second=0, microsecond=0).astimezone(timezone.utc)
        rows, stalled = [], []
        for row in sorted(self._evaluation_status.values(), key=lambda item: (item['strategy_name'], item['symbol'])):
            checked = self._payload_datetime(row['checked_at'])
            bar = self._payload_datetime(row.get('bar_timestamp'))
            if bar is not None and bar < session_open <= now:
                bar = session_open
            limit = TIMEFRAME_SECONDS.get(row['timeframe'], 900) * 2 + 300
            is_stalled = bool(market_open and row['timeframe'] != '1Day' and (
                checked is None or (now - checked).total_seconds() > EVALUATION_INTERVAL_SECONDS * 8
                or (bar is not None and (now - bar).total_seconds() > limit
                    and row['outcome'] not in {'insufficient_bars'})))
            rows.append({**row, 'stalled': is_stalled})
            if is_stalled:
                stalled.append(f"{row['strategy_name']}/{row['symbol']}")
        return {'checked_at': now.isoformat(), 'tracked': len(rows), 'stalled': stalled, 'rows': rows}

    @staticmethod
    def _risk_settings_snapshot(settings: RiskSettings) -> dict[str, Any]:
        return {
            "max_symbol_pct": settings.max_symbol_pct,
            "max_total_exposure_pct": settings.max_total_exposure_pct,
            "max_positions": settings.max_positions,
            "max_daily_loss_pct": settings.max_daily_loss_pct,
            "max_intraday_drawdown_pct": settings.max_intraday_drawdown_pct,
            "stale_data_seconds": settings.stale_data_seconds,
            "cash_sweep_enabled": bool(getattr(settings, "cash_sweep_enabled", False)),
            "cash_sweep_symbol": str(getattr(settings, "cash_sweep_symbol", "SGOV")),
            "cash_sweep_buffer_pct": float(getattr(settings, "cash_sweep_buffer_pct", 2.0)),
        }

    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run_loop(), name=f"trading-engine-{self.user_id}")

    async def shutdown(self) -> None:
        self._stop.set()
        await asyncio.to_thread(self.alpaca.stop_streams)
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    def reset_connection(self) -> None:
        """Forget stream/evaluation state after replacing Paper credentials."""
        self._stream_signature = ()
        self._last_evaluated.clear()
        self._last_reconcile = datetime.min.replace(tzinfo=timezone.utc)
        self._next_strategy_evaluation = datetime.min.replace(tzinfo=timezone.utc)
        self._connection_failure_active = False
        self._last_connection_error_log = datetime.min.replace(tzinfo=timezone.utc)
        self._last_insufficient_data_log.clear()
        self._last_pending_wait_log = datetime.min.replace(tzinfo=timezone.utc)
        self._stream_limit_error_active = False
        self._abort_new_orders_for_cycle = False
        self._stream_failure_count = 0
        self._next_stream_retry_monotonic = 0.0
        self._stream_recovery_pending = False
        self._last_risk_snapshot = datetime.min.replace(tzinfo=timezone.utc)

    async def _run_loop(self) -> None:
        await self.log("info", "engine", "交易引擎后台任务已启动")
        while not self._stop.is_set():
            try:
                await self._heartbeat()
                if self.alpaca.configured:
                    await self._sync_streams()
                    with SessionLocal() as db:
                        state = db.scalar(
                            select(EngineState).where(EngineState.user_id == self.user_id)
                        )
                        running = state is not None and state.status == "running"
                    now = datetime.now(timezone.utc)
                    evaluation_due = running and now >= self._next_strategy_evaluation
                    if evaluation_due:
                        await self.evaluate_active_strategies()
                        await self._warn_evaluation_stalls()
                    elif now - self._last_risk_snapshot >= timedelta(
                        seconds=RISK_SNAPSHOT_INTERVAL_SECONDS
                    ):
                        self._last_risk_snapshot = now
                        await self._refresh_risk_equity_snapshot()
                    if now - self._last_reconcile > timedelta(
                        seconds=RECONCILE_INTERVAL_SECONDS
                    ):
                        await self.reconcile_orders()
                        try:
                            await self.recheck_risk_actions()
                        except Exception as exc:  # pragma: no cover - safety boundary
                            logger.warning("Risk action recheck failed: %s", exc)
                        self._last_reconcile = datetime.now(timezone.utc)
                        with SessionLocal() as db:
                            current_risk = db.scalar(select(RiskSettings).where(RiskSettings.user_id == self.user_id))
                        if (running and current_risk and getattr(current_risk, "cash_sweep_enabled", False)
                                and self._accepting_new_orders(self._alpaca_connection_status())):
                            await self._execute_cash_sweep_investment(current_risk)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - safety boundary
                logger.exception("Trading engine loop error")
                await self.log("error", "engine", f"交易引擎循环异常: {exc}")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.settings.quote_interval_seconds)
            except asyncio.TimeoutError:
                pass

    async def _heartbeat(self) -> None:
        with SessionLocal() as db:
            state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
            if state:
                state.last_heartbeat = datetime.now(timezone.utc)
                db.commit()

    async def _refresh_risk_equity_snapshot(
        self, account: dict[str, Any] | None = None
    ) -> bool:
        """Refresh day-start equity and the intraday high independently of signals."""
        try:
            if account is None:
                clock = await asyncio.to_thread(self.alpaca.get_clock)
                if not bool(clock.get("is_open")):
                    return False
                account = await asyncio.to_thread(self.alpaca.get_account)
            with SessionLocal() as db:
                state = db.scalar(
                    select(EngineState).where(EngineState.user_id == self.user_id)
                )
                if state is None:
                    return False
                self.risk.update_equity_state(account=account, state=state)
                db.commit()
            self._last_risk_snapshot = datetime.now(timezone.utc)
            return True
        except Exception as exc:
            logger.info("Unable to refresh Alpaca risk equity snapshot: %s", type(exc).__name__)
            return False

    async def _sync_streams(self) -> None:
        with SessionLocal() as db:
            active = db.scalars(
                select(Strategy).where(
                    Strategy.enabled.is_(True), Strategy.owner_user_id == self.user_id
                )
            ).all()
            watchlist = db.scalars(
                select(WatchlistItem.symbol).where(WatchlistItem.user_id == self.user_id)
            ).all()
        symbols = sorted(
            set(watchlist).union(
                symbol
                for strategy in active
                for symbol in strategy.definition.get("symbols", [])
            )
        )
        if len(symbols) > 30:
            if self._stream_signature:
                await asyncio.to_thread(self.alpaca.stop_streams)
                self._stream_signature = ()
            self._reset_stream_backoff()
            if not self._stream_limit_error_active:
                self._stream_limit_error_active = True
                await self.log(
                    "error",
                    "market_data",
                    f"实时订阅股票共 {len(symbols)} 只，超过 IEX 免费上限 30；"
                    "为避免部分股票静默漏行情，数据流未启动",
                    {"symbol_count": len(symbols), "limit": 30},
                )
            return
        if self._stream_limit_error_active:
            self._stream_limit_error_active = False
            await self.log(
                "info",
                "market_data",
                "实时订阅股票数量已恢复到上限内，数据流将自动重启",
                {"symbol_count": len(symbols), "limit": 30},
            )
        signature = tuple(symbols)
        if signature != self._stream_signature:
            self._reset_stream_backoff()
            await self.alpaca.start_streams(
                symbols, self.handle_bar_update, self.handle_trade_update
            )
            self._stream_signature = signature
            self._stream_recovery_pending = False
            return
        if not signature:
            self._reset_stream_backoff()
            return
        if self.alpaca.streams_healthy():
            if self._stream_recovery_pending or self._stream_failure_count:
                await self.log(
                    "info",
                    "market_data",
                    "Alpaca 实时数据流已恢复",
                    {"symbols": len(signature)},
                )
            self._reset_stream_backoff()
            return

        now = self._monotonic()
        if now < self._next_stream_retry_monotonic:
            return
        self._stream_failure_count += 1
        delay = min(
            self.settings.alpaca_stream_retry_max_seconds,
            self.settings.alpaca_stream_retry_base_seconds
            * (2 ** min(self._stream_failure_count - 1, 10)),
        )
        self._next_stream_retry_monotonic = now + delay
        await self.log(
            "warning",
            "market_data",
            f"Alpaca 实时数据流已中断，{delay:.0f} 秒后继续自动重连",
            {
                "attempt": self._stream_failure_count,
                "retry_in_seconds": delay,
                "symbols": len(signature),
            },
        )
        try:
            await self.alpaca.start_streams(
                symbols, self.handle_bar_update, self.handle_trade_update
            )
        except Exception as exc:
            logger.info("Alpaca stream restart failed: %s", type(exc).__name__)
        self._stream_signature = signature
        self._stream_recovery_pending = True

    def _reset_stream_backoff(self) -> None:
        self._stream_failure_count = 0
        self._next_stream_retry_monotonic = 0.0
        self._stream_recovery_pending = False

    async def handle_bar_update(self, payload: dict[str, Any]) -> None:
        await websocket_manager.broadcast(self.user_id, "market_bar", payload)

    async def handle_trade_update(self, payload: dict[str, Any]) -> None:
        event = str(payload.get("event", "update"))
        order = payload.get("order") or {}
        order_id = str(order.get("id", ""))
        manual_sell_fill: tuple[str, str] | None = None
        with SessionLocal() as db:
            record = db.scalar(
                select(OrderRecord).where(
                    OrderRecord.id == order_id, OrderRecord.user_id == self.user_id
                )
            ) if order_id else None
            if order_id and (record is None or record.strategy_id is None):
                parent_id = str(order.get("parent_order_id") or "")
                parent = db.scalar(
                    select(OrderRecord).where(
                        OrderRecord.id == parent_id,
                        OrderRecord.user_id == self.user_id,
                    )
                ) if parent_id else None
                if parent is None:
                    parent = self._parent_record_for_leg(db, order)
                if parent is not None and parent.strategy_id and record is not None:
                    record.strategy_id = parent.strategy_id
                    record.signal_id = parent.signal_id
                    record.filled_qty = 0.0
                elif parent is not None and record is None:
                    record = OrderRecord(
                        user_id=self.user_id,
                        id=order_id,
                        client_order_id=str(
                            order.get("client_order_id") or f"leg-{order_id[:20]}"
                        ),
                        strategy_id=parent.strategy_id,
                        signal_id=parent.signal_id,
                        symbol=str(order.get("symbol") or parent.symbol),
                        side=self._order_side(order),
                        order_type=str(order.get("type") or "bracket_leg"),
                        qty=as_float(order.get("qty")) or None,
                        notional=None,
                        status=str(order.get("status", event)),
                        raw=payload,
                    )
                    db.add(record)
                    db.flush()
            if record is None and order_id:
                parent_id = str(order.get("parent_order_id") or "")
                client_order_id = str(order.get("client_order_id") or "")
                if not parent_id and not client_order_id.startswith("qp-"):
                    record = OrderRecord(
                        user_id=self.user_id,
                        id=order_id,
                        client_order_id=client_order_id or f"external-{order_id}",
                        strategy_id=None,
                        signal_id=None,
                        symbol=str(order.get("symbol") or "").upper(),
                        side=self._order_side(order),
                        order_type=str(order.get("type") or "external"),
                        qty=as_float(order.get("qty")) or None,
                        notional=None,
                        status=str(order.get("status", event)),
                        filled_qty=0.0,
                        raw=payload,
                    )
                    db.add(record)
                    db.flush()
            if record:
                previous_filled_qty = record.filled_qty
                record.status = str(order.get("status", event))
                filled = order.get("filled_avg_price")
                record.filled_avg_price = as_float(filled) if filled is not None else None
                record.raw = payload
                self._apply_fill_delta(db, record, order)
                self._register_order_legs(db, record, order)
                db.commit()
                is_sweep = bool(record.client_order_id and str(record.client_order_id).startswith("qp-sweep-"))
                if (
                    record.strategy_id is None
                    and not is_sweep
                    and record.side == "sell"
                    and record.filled_qty > previous_filled_qty
                    and str(order.get('order_class', '')).lower().split('.')[-1] not in {'bracket', 'oco', 'oto'}
                ):
                    manual_sell_fill = (record.symbol, record.id)
                if event in {"fill", "filled"} and record.side == "buy" and record.strategy_id:
                    source_signal = db.get(Signal, record.signal_id) if record.signal_id else None
                    trailing = (
                        (source_signal.payload or {}).get("trailing_stop")
                        if source_signal is not None
                        else None
                    )
                    if trailing:
                        existing_trailing = db.scalar(
                            select(OrderRecord.id).where(
                                OrderRecord.user_id == self.user_id,
                                OrderRecord.signal_id == record.signal_id,
                                OrderRecord.order_type == "trailing_stop",
                            )
                        )
                        if existing_trailing is None:
                            qty = as_float(order.get("filled_qty") or order.get("qty"))
                            if record.signal_id and qty > 0:
                                self._persist_trailing_intent(
                                    record.signal_id,
                                    record.strategy_id,
                                    record.symbol,
                                    qty,
                                    str(trailing.get("mode") or "percent"),
                                    as_float(trailing.get("value")),
                                )
                                await self._submit_pending_trailing_intent(
                                    record.signal_id, recover_existing=False
                                )
            elif (
                self._order_side(order) == "sell"
                and as_float(order.get("filled_qty")) > 0
                and not str(order.get("client_order_id") or "").startswith("qp-")
                and not order.get("parent_order_id")
            ):
                manual_sell_fill = (
                    str(order.get("symbol", "")).upper(),
                    order_id,
                )
        if manual_sell_fill and manual_sell_fill[0]:
            symbol, trigger_order_id = manual_sell_fill
            newly_active = self._activate_execution_incident(
                symbol,
                "检测到未由 QuantPilot 跟踪的卖出成交",
                trigger_order_id=trigger_order_id or None,
                details={"source": "trading_stream"},
            )
            if newly_active:
                await self.log(
                    "critical",
                    "risk",
                    f"{symbol} 检测到外部卖出，已暂停引擎并进入执行安全隔离",
                )
            await self._contain_active_execution_incidents()
        await websocket_manager.broadcast(self.user_id, "trade_update", payload)

    @staticmethod
    def _order_side(order: dict[str, Any]) -> str:
        value = str(order.get("side", "")).lower()
        return "sell" if "sell" in value else "buy"

    def _parent_record_for_leg(self, db, order):
        """Recover ownership from exact broker leg IDs, never from symbol alone."""
        order_id = str(order.get('id') or '')
        if not order_id:
            return None
        parents = db.scalars(select(OrderRecord).where(
            OrderRecord.user_id == self.user_id,
            OrderRecord.strategy_id.is_not(None),
            OrderRecord.symbol == str(order.get('symbol') or '').upper(),
        )).all()
        for parent in parents:
            raw = parent.raw or {}
            raw = raw.get('order') or raw
            if any(str(leg.get('id') or '') == order_id for leg in raw.get('legs') or []):
                return parent
        return None

    def _register_order_legs(self, db, parent, order):
        if not parent.strategy_id:
            return
        for leg in order.get('legs') or []:
            leg_id = str(leg.get('id') or '')
            if not leg_id or leg_id == parent.id:
                continue
            record = db.scalar(select(OrderRecord).where(OrderRecord.id == leg_id, OrderRecord.user_id == self.user_id))
            if record is None:
                record = OrderRecord(id=leg_id, user_id=self.user_id, strategy_id=parent.strategy_id,
                    signal_id=parent.signal_id, client_order_id=str(leg.get('client_order_id') or f'leg-{leg_id}'),
                    symbol=str(leg.get('symbol') or parent.symbol), side=self._order_side(leg),
                    order_type=str(leg.get('type') or 'bracket_leg'), qty=as_float(leg.get('qty')) or None,
                    status=self._order_status_str(leg), filled_qty=0,
                    raw={**leg, 'parent_order_id': parent.id})
                db.add(record)
                db.flush()
            elif record.strategy_id is None:
                # A leg update can arrive before the parent POST is persisted.
                # Exact nested broker IDs establish its owner when the parent arrives.
                record.strategy_id = parent.strategy_id
                record.signal_id = parent.signal_id
                record.filled_qty = 0.0
            if str(record.status).lower().split('.')[-1] not in TERMINAL_ORDER_STATUSES:
                record.status = self._order_status_str(leg)
                record.raw = {**leg, 'parent_order_id': parent.id}
            self._apply_fill_delta(db, record, leg)

    @staticmethod
    def _is_ambiguous_order_error(exc: Exception) -> bool:
        return isinstance(exc, AlpacaAmbiguousOrderError)

    def _apply_fill_delta(
        self, db, record: OrderRecord, order: dict[str, Any]
    ) -> None:
        new_filled_qty = as_float(order.get("filled_qty"))
        if new_filled_qty <= record.filled_qty:
            return
        first_fill = record.filled_qty <= 1e-12
        delta = new_filled_qty - record.filled_qty
        record.filled_qty = new_filled_qty
        if not record.strategy_id:
            return
        position = db.scalar(
            select(StrategyPosition).where(
                StrategyPosition.user_id == self.user_id,
                StrategyPosition.strategy_id == record.strategy_id,
                StrategyPosition.symbol == record.symbol,
            )
        )
        if position is None:
            position = StrategyPosition(
                user_id=self.user_id,
                strategy_id=record.strategy_id,
                symbol=record.symbol,
                qty=0,
            )
            db.add(position)
        previous_qty = position.qty or 0.0
        if self._record_is_short(db, record):
            # Short ledger rows are negative: sells open, buys cover (never past zero).
            if record.side == "sell":
                position.qty -= delta
            else:
                position.qty = min(0.0, position.qty + delta)
        elif record.side == "buy":
            position.qty += delta
        else:
            position.qty = max(0.0, position.qty - delta)
        signal = db.get(Signal, record.signal_id) if record.signal_id else None
        is_leg = bool((record.raw or {}).get("parent_order_id"))
        entry_side = "sell" if signal is not None and signal.action == "short" else "buy"
        if (first_fill and not is_leg and signal is not None and signal.action in ENTRY_ACTIONS
                and record.side == entry_side):
            # One filled entry order is one entry, however many partial fills it has.
            position.entry_count = 1 if abs(previous_qty) < 1e-9 else (position.entry_count or 0) + 1
            position.last_entry_bar = signal.bar_timestamp
        if abs(position.qty) < 1e-9:
            position.entry_count = 0

    @staticmethod
    def _record_is_short(db, record: OrderRecord) -> bool:
        if not record.signal_id:
            return False
        signal = db.get(Signal, record.signal_id)
        return signal is not None and signal.action in SHORT_ACTIONS

    def _owned_qty(self, strategy_id: str, symbol: str) -> float:
        with SessionLocal() as db:
            position = db.scalar(
                select(StrategyPosition).where(
                    StrategyPosition.user_id == self.user_id,
                    StrategyPosition.strategy_id == strategy_id,
                    StrategyPosition.symbol == symbol,
                )
            )
            return max(0.0, position.qty if position else 0.0)

    def _owned_short_qty(self, strategy_id: str, symbol: str) -> float:
        with SessionLocal() as db:
            position = db.scalar(
                select(StrategyPosition).where(
                    StrategyPosition.user_id == self.user_id,
                    StrategyPosition.strategy_id == strategy_id,
                    StrategyPosition.symbol == symbol,
                )
            )
            return max(0.0, -(position.qty if position else 0.0))

    def _owned_option_contracts(self, strategy_id: str, underlying: str) -> dict[str, float]:
        """Contracts this strategy holds for one underlying (ledger only)."""
        with SessionLocal() as db:
            rows = db.scalars(select(StrategyPosition).where(
                StrategyPosition.user_id == self.user_id,
                StrategyPosition.strategy_id == strategy_id,
                StrategyPosition.qty > 0,
            )).all()
        return {row.symbol.upper(): row.qty for row in rows
                if is_option_symbol(row.symbol) and underlying_of(row.symbol) == underlying.upper()}

    @staticmethod
    def _order_status_str(order: dict[str, Any]) -> str:
        raw = order.get("status")
        if hasattr(raw, "value"):
            raw = raw.value
        val = str(raw or "").lower()
        if "." in val:
            val = val.split(".")[-1]
        return val

    @classmethod
    def _order_is_terminal(cls, order: dict[str, Any]) -> bool:
        return cls._order_status_str(order) in TERMINAL_ORDER_STATUSES

    @staticmethod
    def _position_qty(positions: list[dict[str, Any]], symbol: str) -> float:
        normalized = symbol.upper()
        return as_float(
            next(
                (
                    position.get("qty")
                    for position in positions
                    if str(position.get("symbol", "")).upper() == normalized
                ),
                0,
            )
        )

    async def _fresh_positions(self) -> list[dict[str, Any]]:
        reader = getattr(self.alpaca, "get_positions_fresh", None)
        if reader is None:
            reader = self.alpaca.get_positions
        return await asyncio.to_thread(reader)

    async def _fresh_open_orders(self) -> list[dict[str, Any]]:
        reader = getattr(self.alpaca, "get_open_orders_fresh", None)
        if reader is not None:
            return self._flatten_orders(await asyncio.to_thread(reader))
        return self._flatten_orders(
            await asyncio.to_thread(self.alpaca.get_orders, "open")
        )

    @classmethod
    def _reserved_sell_qty(
        cls,
        orders: list[dict[str, Any]],
        symbol: str,
        *,
        exclude_client_order_id: str = "",
    ) -> float:
        groups: dict[str, float] = {}
        group_filled: dict[str, float] = defaultdict(float)
        group_size: dict[str, float] = {}
        normalized = symbol.upper()
        flattened = cls._flatten_orders(orders)
        by_id = {str(order.get('id')): order for order in flattened}
        for order in flattened:
            if cls._order_side(order) != "sell":
                continue
            if str(order.get("symbol", "")).upper() != normalized:
                continue
            parent_id = str(order.get("parent_order_id") or "")
            order_identity = str(
                order.get("id") or order.get("client_order_id") or id(order)
            )
            if (not parent_id and order.get('legs')
                and str(order.get('order_class', '')).lower().split('.')[-1] == 'oco'):
                # OCO's top-level take-profit is itself a sell, unlike bracket's
                # buy parent. It and the nested stop consume the same shares.
                parent_id = order_identity
            group = f"parent:{parent_id}" if parent_id else f"single:{order_identity}"
            if parent_id:
                # Sibling legs share one quantity: a fill on one leg shrinks what the
                # other can still sell, even while its own remaining is not yet updated.
                group_filled[group] += as_float(order.get("filled_qty"))
                group_size[group] = max(group_size.get(group, 0.0), as_float(order.get("qty")))
            if cls._order_is_terminal(order):
                continue
            parent = by_id.get(str(order.get('parent_order_id') or ''))
            if (cls._order_status_str(order) == 'held' and parent
                and cls._order_side(parent) == 'buy'
                and str(parent.get('order_class', '')).lower().split('.')[-1] in {'bracket', 'oto'}
                and not cls._order_is_terminal(parent)
                and as_float(parent.get('filled_qty')) < as_float(parent.get('qty'))):
                # Conditional exits cannot activate before the parent entry fills.
                # Unknown held orders are still reserved conservatively.
                continue
            if exclude_client_order_id and str(order.get("client_order_id") or "") == exclude_client_order_id:
                continue
            remaining = max(
                0.0,
                as_float(order.get("qty")) - as_float(order.get("filled_qty")),
            )
            if remaining <= 0:
                continue
            groups[group] = max(groups.get(group, 0.0), remaining)
        return sum(
            min(value, max(0.0, group_size[group] - group_filled[group])) if group in group_size else value
            for group, value in groups.items()
        )

    async def _verify_long_only_sell_capacity(
        self,
        symbol: str,
        intended_qty: float,
        client_order_id: str,
    ) -> None:
        started_at = datetime.now(timezone.utc).isoformat()
        try:
            positions = await self._fresh_positions()
            positions_at = datetime.now(timezone.utc).isoformat()
            open_orders = await self._fresh_open_orders()
        except Exception as exc:
            raise AlpacaTransientError(
                "无法取得最新持仓和开放订单，已阻止卖单提交"
            ) from exc
        actual_qty = self._position_qty(positions, symbol)
        reserved_qty = self._reserved_sell_qty(
            open_orders,
            symbol,
            exclude_client_order_id=client_order_id,
        )
        if actual_qty < -1e-6:
            reason = "券商账户已出现空头持仓，禁止继续卖出"
        elif intended_qty <= 0:
            reason = "待提交卖单数量无效"
        elif reserved_qty + intended_qty > max(actual_qty, 0.0) + 1e-6:
            reason = "卖单数量与其他开放卖单合计超过实际多头持仓"
        else:
            return
        self._activate_execution_incident(
            symbol,
            reason,
            details={
                **self._incident_snapshot_details(
                    symbol, positions, open_orders, snapshot_started_at=started_at,
                    positions_observed_at=positions_at,
                    orders_observed_at=datetime.now(timezone.utc).isoformat(),
                ),
                "source": "pre_submit_sell_capacity",
                "actual_qty": actual_qty,
                "reserved_sell_qty": reserved_qty,
                "intended_qty": intended_qty,
            },
        )
        raise LongOnlyInvariantError(symbol, reason)

    @classmethod
    def _reserved_cover_qty(
        cls,
        orders: list[dict[str, Any]],
        symbol: str,
        *,
        exclude_client_order_id: str = "",
    ) -> float:
        """Open buy quantity that would cover a short (mirror of _reserved_sell_qty)."""
        groups: dict[str, float] = {}
        normalized = symbol.upper()
        flattened = cls._flatten_orders(orders)
        by_id = {str(order.get('id')): order for order in flattened}
        for order in flattened:
            if cls._order_is_terminal(order) or cls._order_side(order) != "buy":
                continue
            if str(order.get("symbol", "")).upper() != normalized:
                continue
            parent = by_id.get(str(order.get('parent_order_id') or ''))
            if (cls._order_status_str(order) == 'held' and parent
                and cls._order_side(parent) == 'sell'
                and str(parent.get('order_class', '')).lower().split('.')[-1] in {'bracket', 'oto'}
                and not cls._order_is_terminal(parent)
                and as_float(parent.get('filled_qty')) < as_float(parent.get('qty'))):
                continue
            if exclude_client_order_id and str(order.get("client_order_id") or "") == exclude_client_order_id:
                continue
            remaining = max(0.0, as_float(order.get("qty")) - as_float(order.get("filled_qty")))
            if remaining <= 0:
                continue
            parent_id = str(order.get("parent_order_id") or "")
            identity = str(order.get("id") or order.get("client_order_id") or id(order))
            group = f"parent:{parent_id}" if parent_id else f"single:{identity}"
            groups[group] = max(groups.get(group, 0.0), remaining)
        return sum(groups.values())

    @classmethod
    def _short_entry_sell_qty(cls, orders: list[dict[str, Any]], symbol: str) -> float:
        """Remaining quantity of open QuantPilot short-sale entries."""
        total = 0.0
        for order in cls._flatten_orders(orders):
            if (str(order.get("symbol", "")).upper() == symbol.upper() and cls._order_side(order) == "sell"
                    and not cls._order_is_terminal(order) and not order.get("parent_order_id")
                    and (str(order.get("client_order_id") or "").startswith("qp-x-") or order.get("_entry"))):
                total += max(0.0, as_float(order.get("qty")) - as_float(order.get("filled_qty")))
        return total

    def _ledger_by_symbol(self, symbol: str | None = None) -> tuple[dict[str, float], dict[str, float]]:
        """(long, short) strategy-owned quantities by symbol; shorts are positive magnitudes."""
        with SessionLocal() as db:
            statement = select(StrategyPosition).where(
                StrategyPosition.user_id == self.user_id, StrategyPosition.qty != 0)
            if symbol is not None:
                statement = statement.where(StrategyPosition.symbol == symbol.upper())
            rows = db.scalars(statement).all()
        long_owned: dict[str, float] = defaultdict(float)
        short_owned: dict[str, float] = defaultdict(float)
        for row in rows:
            if row.qty > 0:
                long_owned[row.symbol.upper()] += row.qty
            else:
                short_owned[row.symbol.upper()] += -row.qty
        return long_owned, short_owned

    async def _fresh_capacity_snapshot(self, message: str):
        started_at = datetime.now(timezone.utc).isoformat()
        try:
            positions = await self._fresh_positions()
            positions_at = datetime.now(timezone.utc).isoformat()
            open_orders = await self._fresh_open_orders()
        except Exception as exc:
            raise AlpacaTransientError(message) from exc
        return positions, open_orders, {
            "snapshot_started_at": started_at, "positions_observed_at": positions_at,
            "orders_observed_at": datetime.now(timezone.utc).isoformat()}

    def _raise_short_incident(self, symbol, reason, positions, open_orders, times, source, **extra) -> None:
        self._activate_execution_incident(
            symbol, reason,
            details={**self._incident_snapshot_details(symbol, positions, open_orders, **times),
                     "source": source, **extra},
        )
        raise LongOnlyInvariantError(symbol, reason)

    async def _verify_short_entry_capacity(self, symbol: str, intended_qty: float, client_order_id: str) -> None:
        """Right before a short sale: the account short must be fully owned by strategies, never mixed with a long."""
        positions, open_orders, times = await self._fresh_capacity_snapshot("无法取得最新持仓和开放订单，已阻止做空卖单提交")
        actual = self._position_qty(positions, symbol)
        long_owned, short_owned = self._ledger_by_symbol(symbol)
        if intended_qty <= 0 or intended_qty != math.floor(intended_qty):
            raise LongOnlyInvariantError(symbol, "做空数量必须是正整数股")
        if actual > 1e-6 or long_owned.get(symbol.upper(), 0.0) > 1e-6:
            # A long holding is not a breach; selling into it would close it instead of opening a short.
            raise LongOnlyInvariantError(symbol, "该标的存在多头持仓，已取消做空卖单")
        if -actual > short_owned.get(symbol.upper(), 0.0) + 1e-6:
            self._raise_short_incident(symbol, "券商空头数量超过策略归属，禁止继续做空", positions, open_orders, times,
                                       "pre_submit_short_capacity", actual_qty=actual,
                                       owned_short_qty=short_owned.get(symbol.upper(), 0.0), intended_qty=intended_qty)

    async def _verify_cover_capacity(self, symbol: str, intended_qty: float, client_order_id: str) -> None:
        """Right before buy-to-cover: never buy more than the actual short (no flip to long)."""
        positions, open_orders, times = await self._fresh_capacity_snapshot("无法取得最新持仓和开放订单，已阻止平空买单提交")
        actual = self._position_qty(positions, symbol)
        reserved = self._reserved_cover_qty(open_orders, symbol, exclude_client_order_id=client_order_id)
        if actual > 1e-6:
            reason = "做空标的出现券商多头持仓，禁止继续买入"
        elif intended_qty <= 0:
            reason = "待提交平空买单数量无效"
        elif reserved + intended_qty > max(-actual, 0.0) + 1e-6:
            reason = "平空买单与其他开放买单合计超过实际空头"
        else:
            return
        self._raise_short_incident(symbol, reason, positions, open_orders, times, "pre_submit_cover_capacity",
                                   actual_qty=actual, reserved_cover_qty=reserved, intended_qty=intended_qty)

    def _active_incident_symbols(self) -> list[str]:
        with SessionLocal() as db:
            return list(
                db.scalars(
                    select(ExecutionIncident.symbol).where(
                        ExecutionIncident.user_id == self.user_id,
                        ExecutionIncident.status == "active",
                    )
                ).all()
            )

    def _activate_execution_incident(
        self,
        symbol: str,
        reason: str,
        *,
        trigger_order_id: str | None = None,
        details: dict[str, Any] | None = None,
        destructive: bool = True,
    ) -> bool:
        normalized = symbol.upper()
        now = datetime.now(timezone.utc)
        details = {**(details or {}), 'triggered_at': now.isoformat()}
        with SessionLocal() as db:
            owned_rows = db.scalars(select(StrategyPosition).where(
                StrategyPosition.user_id == self.user_id,
                StrategyPosition.symbol == normalized,
                StrategyPosition.qty != 0,
            )).all()
            details['owned_qty'] = sum(row.qty for row in owned_rows)
            details['owned_breakdown'] = {row.strategy_id: row.qty for row in owned_rows}
            details['destructive'] = destructive
            incident = db.scalar(
                select(ExecutionIncident).where(
                    ExecutionIncident.user_id == self.user_id,
                    ExecutionIncident.symbol == normalized,
                )
            )
            newly_active = incident is None or incident.status != "active"
            if incident is None:
                incident = ExecutionIncident(
                    user_id=self.user_id,
                    symbol=normalized,
                    status="active",
                    reason=reason,
                    trigger_order_id=trigger_order_id,
                    details=details or {},
                )
                db.add(incident)
            else:
                incident.status = "active"
                incident.reason = reason
                incident.trigger_order_id = trigger_order_id or incident.trigger_order_id
                incident.details = details
                incident.resolved_at = None
                incident.updated_at = now
            # Ownership stays intact: containment reduces it only to a broker
            # quantity confirmed by two independent position reads.
            state = db.scalar(
                select(EngineState).where(EngineState.user_id == self.user_id)
            )
            if state is not None:
                state.status = "paused"
                state.reason = (f"执行安全隔离：{normalized} {reason}" if destructive
                                else f"{HOLD_REASON_PREFIX}{normalized} {reason}")
            if details.get('snapshot_completed_at'):
                db.add(EventLog(user_id=self.user_id, level='critical', category='risk',
                                message=f'{normalized} 执行安全隔离快照：{reason}', details=details))
            db.commit()
        self._abort_new_orders_for_cycle = True
        return newly_active

    def _quantpilot_order_identity(
        self, symbol: str
    ) -> tuple[set[str], set[str]]:
        with SessionLocal() as db:
            records = db.scalars(
                select(OrderRecord).where(
                    OrderRecord.user_id == self.user_id,
                    OrderRecord.symbol == symbol.upper(),
                    OrderRecord.strategy_id.is_not(None),
                )
            ).all()
        return (
            {str(record.id) for record in records},
            {str(record.client_order_id) for record in records},
        )

    def _is_quantpilot_order(
        self,
        order: dict[str, Any],
        local_order_ids: set[str],
        local_client_ids: set[str],
    ) -> bool:
        order_id = str(order.get("id") or "")
        parent_id = str(order.get("parent_order_id") or "")
        client_order_id = str(order.get("client_order_id") or "")
        return bool(
            client_order_id.startswith("qp-")
            or order_id in local_order_ids
            or parent_id in local_order_ids
            or client_order_id in local_client_ids
        )

    def _audit_long_only_invariants(
        self,
        positions: list[dict[str, Any]],
        open_orders: list[dict[str, Any]],
    ) -> dict[str, str]:
        """Broker positions and open orders must match strategy ownership.

        Long symbols keep the original long-only rules. A symbol is short-managed
        while a strategy owns a short in it or has an open short-sale entry; then
        the broker short must equal the owned short exactly and never mix with a long.
        """
        owned_by_symbol, short_by_symbol = self._ledger_by_symbol()
        symbols = set(owned_by_symbol) | set(short_by_symbol)
        symbols.update(str(position.get("symbol", "")).upper() for position in positions)
        symbols.update(str(order.get("symbol", "")).upper() for order in open_orders)
        violations: dict[str, str] = {}
        for symbol in sorted(symbol for symbol in symbols if symbol):
            actual_qty = self._position_qty(positions, symbol)
            owned_qty = owned_by_symbol.get(symbol, 0.0)
            short_owned = short_by_symbol.get(symbol, 0.0)
            if short_owned > 1e-6 or self._short_entry_sell_qty(open_orders, symbol) > 1e-6:
                reason = self._short_violation(symbol, actual_qty, owned_qty, short_owned, open_orders)
                if reason:
                    violations[symbol] = reason
                continue
            reserved_sell_qty = self._reserved_sell_qty(open_orders, symbol)
            if actual_qty < -1e-6:
                violations[symbol] = BROKER_SHORT_REASON
            elif owned_qty > max(actual_qty, 0.0) + 1e-6:
                violations[symbol] = OWNED_EXCEEDS_REASON
            elif reserved_sell_qty > max(actual_qty, 0.0) + 1e-6:
                violations[symbol] = RESERVED_EXCEEDS_REASON
        return violations

    def _short_violation(self, symbol: str, actual_qty: float, long_owned: float, short_owned: float,
                         open_orders: list[dict[str, Any]]) -> str:
        short_actual = max(0.0, -actual_qty)
        other_sells = self._reserved_sell_qty(open_orders, symbol) - self._short_entry_sell_qty(open_orders, symbol)
        if long_owned > 1e-6:
            return "同一标的同时存在策略多头和空头归属"
        if actual_qty > 1e-6:
            return "做空标的出现券商多头持仓"
        if short_actual > short_owned + 1e-6:
            return "券商空头数量超过策略归属空头"
        if short_owned > short_actual + 1e-6:
            return "策略归属空头超过券商实际空头"
        if self._reserved_cover_qty(open_orders, symbol) > short_actual + 1e-6:
            return "开放买入平仓单数量超过券商实际空头"
        if other_sells > 1e-6:
            return "做空标的存在非策略开放卖单"
        return ""

    def _sync_audit_fills(self, orders: list[dict[str, Any]]) -> dict[str, str]:
        # The all-orders response can precede executions seen by the fresh reads.
        external_fills: dict[str, str] = {}
        with SessionLocal() as db:
            for order in self._flatten_orders(orders):
                record = db.scalar(select(OrderRecord).where(
                    OrderRecord.user_id == self.user_id,
                    OrderRecord.id == str(order.get('id') or ''),
                ))
                if record is not None:
                    if (not record.strategy_id and record.side == 'sell'
                        and not str(record.client_order_id).startswith('qp-sweep-')
                        and as_float(order.get('filled_qty')) > record.filled_qty
                        and str(order.get('order_class', '')).lower().split('.')[-1] not in {'bracket', 'oco', 'oto'}):
                        external_fills[record.symbol] = record.id
                    self._apply_fill_delta(db, record, order)
                    if not self._order_is_terminal({'status': record.status}):
                        record.status = self._order_status_str(order)
                        record.raw = order
            db.commit()
        return external_fills

    def _possible_exit_snapshot_race(
        self, symbol: str, positions: list[dict[str, Any]], orders: list[dict[str, Any]]
    ) -> bool:
        """Only a previously covered, tracked executing exit may justify a re-read."""
        actual = self._position_qty(positions, symbol)
        _long, short_owned = self._ledger_by_symbol(symbol)
        if short_owned.get(symbol, 0.0) > 1e-6:
            return self._possible_cover_snapshot_race(symbol, actual, short_owned[symbol], orders)
        if actual < -1e-6:
            return False
        sells = [order for order in self._flatten_orders(orders)
                 if str(order.get('symbol', '')).upper() == symbol
                 and self._order_side(order) == 'sell'
                 and not self._order_is_terminal(order)]
        if not sells or not any(as_float(order.get('filled_qty')) > 0
                                or str(order.get('type', '')).lower() == 'market' for order in sells):
            return False
        with SessionLocal() as db:
            owned = sum(db.scalars(select(StrategyPosition.qty).where(
                StrategyPosition.user_id == self.user_id,
                StrategyPosition.symbol == symbol,
                StrategyPosition.qty > 0,
            )).all())
            for order in sells:
                record = db.scalar(select(OrderRecord).where(
                    OrderRecord.user_id == self.user_id,
                    OrderRecord.id == str(order.get('id') or ''),
                ))
                if (record is None or not record.strategy_id or record.qty is None
                    or as_float(order.get('qty')) > record.qty + 1e-6):
                    return False
        reserved = self._reserved_sell_qty(sells, symbol)
        # Reconstruct remaining ownership after observed fills. Never grant a
        # grace period to an order that exceeds that ledger, or to a short.
        return actual < owned and owned - actual <= reserved + 1e-6 and reserved <= owned + 1e-6

    def _possible_cover_snapshot_race(self, symbol: str, actual: float, short_owned: float,
                                      orders: list[dict[str, Any]]) -> bool:
        """A tracked buy-to-cover executing between the position and order reads."""
        if actual > 1e-6:
            return False
        covers = [order for order in self._flatten_orders(orders)
                  if str(order.get('symbol', '')).upper() == symbol and self._order_side(order) == 'buy'
                  and not self._order_is_terminal(order)]
        if not covers or not any(as_float(order.get('filled_qty')) > 0
                                 or str(order.get('type', '')).lower() == 'market' for order in covers):
            return False
        with SessionLocal() as db:
            for order in covers:
                record = db.scalar(select(OrderRecord).where(
                    OrderRecord.user_id == self.user_id, OrderRecord.id == str(order.get('id') or '')))
                if (record is None or not record.strategy_id or record.qty is None
                        or as_float(order.get('qty')) > record.qty + 1e-6):
                    return False
        reserved = self._reserved_cover_qty(covers, symbol)
        short_actual = -actual
        return short_actual < short_owned and short_owned - short_actual <= reserved + 1e-6 and reserved <= short_owned + 1e-6

    def _recent_owned_fill_qty(self, symbol: str, orders: list[dict[str, Any]], side: str) -> float:
        now = datetime.now(timezone.utc)
        total = 0.0
        with SessionLocal() as db:
            for order in self._flatten_orders(orders):
                if (str(order.get('symbol', '')).upper() != symbol or self._order_side(order) != side
                        or as_float(order.get('filled_qty')) <= 0):
                    continue
                seen = self._payload_datetime(order.get('filled_at') or order.get('updated_at'))
                if seen is None or (now - seen).total_seconds() > ENTRY_FILL_LAG_WINDOW_SECONDS:
                    continue
                record = db.scalar(select(OrderRecord).where(
                    OrderRecord.user_id == self.user_id, OrderRecord.id == str(order.get('id') or '')))
                if record is not None and record.strategy_id:
                    total += as_float(order.get('filled_qty'))
        return total

    def _recent_owned_buy_fill_qty(self, symbol: str, orders: list[dict[str, Any]]) -> float:
        now = datetime.now(timezone.utc)
        total = 0.0
        with SessionLocal() as db:
            for order in self._flatten_orders(orders):
                if (str(order.get('symbol', '')).upper() != symbol or self._order_side(order) != 'buy'
                        or as_float(order.get('filled_qty')) <= 0):
                    continue
                seen = self._payload_datetime(order.get('filled_at') or order.get('updated_at'))
                if seen is None or (now - seen).total_seconds() > ENTRY_FILL_LAG_WINDOW_SECONDS:
                    continue
                record = db.scalar(select(OrderRecord).where(
                    OrderRecord.user_id == self.user_id,
                    OrderRecord.id == str(order.get('id') or ''),
                ))
                if record is not None and record.strategy_id:
                    total += as_float(order.get('filled_qty'))
        return total

    def _possible_entry_snapshot_race(
        self, symbol: str, positions: list[dict[str, Any]], open_orders: list[dict[str, Any]],
        observed_orders: list[dict[str, Any]],
    ) -> bool:
        """A just-filled tracked buy can reach the ledger before the position endpoint."""
        actual = self._position_qty(positions, symbol)
        _long, short_owned = self._ledger_by_symbol(symbol)
        if short_owned.get(symbol, 0.0) > 1e-6:
            # Same lag for a just-filled short sale: the owned short leads the position endpoint.
            gap = short_owned[symbol] - max(0.0, -actual)
            return (actual <= 1e-6 and gap > 1e-6
                    and gap <= self._recent_owned_fill_qty(symbol, observed_orders, 'sell') + 1e-6)
        if actual < -1e-6 or self._reserved_sell_qty(open_orders, symbol) > max(actual, 0.0) + 1e-6:
            return False
        with SessionLocal() as db:
            owned = sum(db.scalars(select(StrategyPosition.qty).where(
                StrategyPosition.user_id == self.user_id,
                StrategyPosition.symbol == symbol,
                StrategyPosition.qty > 0,
            )).all())
        gap = owned - actual
        return gap > 1e-6 and gap <= self._recent_owned_buy_fill_qty(symbol, observed_orders) + 1e-6

    def _incident_snapshot_details(
        self, symbol: str, positions: list[dict[str, Any]], orders: list[dict[str, Any]],
        **observation_times: Any,
    ) -> dict[str, Any]:
        return {
            **observation_times,
            'snapshot_completed_at': datetime.now(timezone.utc).isoformat(),
            'actual_qty': self._position_qty(positions, symbol),
            'reserved_sell_qty': self._reserved_sell_qty(orders, symbol),
            'open_orders': [
                {**{key: order.get(key) for key in (
                    'id', 'parent_order_id', 'side', 'status', 'qty', 'filled_qty', 'order_class',
                    'submitted_at', 'updated_at', 'filled_at', 'canceled_at')},
                 'remaining_qty': max(0.0, as_float(order.get('qty')) - as_float(order.get('filled_qty')))}
                for order in self._flatten_orders(orders)
                if str(order.get('symbol', '')).upper() == symbol
                and self._order_side(order) == 'sell' and not self._order_is_terminal(order)
            ],
        }

    async def _audit_reconciliation_snapshot(
        self, recent_orders: list[dict[str, Any]], all_orders_observed_at: str
    ) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
        history: dict[str, list[dict[str, Any]]] = defaultdict(list)
        persistent: dict[str, str] | None = None
        for attempt in range(INVARIANT_SNAPSHOT_ATTEMPTS):
            started_at = datetime.now(timezone.utc).isoformat()
            if attempt:
                # Also recover an exit that became terminal between the initial
                # all-orders read and the position read (it is no longer open).
                recent_orders = self._flatten_orders(await asyncio.to_thread(self.alpaca.get_orders, 'all'))
                all_orders_observed_at = datetime.now(timezone.utc).isoformat()
            open_orders = await self._fresh_open_orders()
            orders_at = datetime.now(timezone.utc).isoformat()
            positions = await self._fresh_positions()
            positions_at = datetime.now(timezone.utc).isoformat()
            observed_orders = self._flatten_orders(open_orders + recent_orders)
            observed_by_id = {str(order.get('id') or ''): order for order in observed_orders}
            # Restrict reservations to the open inventory, but retain a newer
            # cumulative fill/terminal status from the other broker observation.
            open_orders = [observed_by_id.get(str(order.get('id') or ''), order)
                           for order in open_orders]
            external_fills = self._sync_audit_fills(observed_orders)
            violations = self._audit_long_only_invariants(positions, open_orders)
            violations.update({symbol: 'REST 对账检测到未由 QuantPilot 跟踪的卖出增量'
                               for symbol in external_fills})
            details = {}
            entry_lag = {symbol for symbol in violations if symbol not in external_fills
                         and self._possible_entry_snapshot_race(symbol, positions, open_orders, observed_orders)}
            for symbol in violations:
                snapshot = self._incident_snapshot_details(
                    symbol, positions, open_orders, snapshot_started_at=started_at,
                    orders_observed_at=orders_at, positions_observed_at=positions_at,
                    all_orders_observed_at=all_orders_observed_at,
                )
                history[symbol].append(snapshot)
                details[symbol] = {**snapshot, 'snapshot_attempts': attempt + 1,
                                   'snapshot_history': history[symbol]}
                if symbol in external_fills:
                    details[symbol]['external_order_id'] = external_fills[symbol]
                if symbol in entry_lag:
                    details[symbol]['kind'] = 'entry_fill_lag'
            # Only broker evidence acts on one read: an untracked sell fill or a
            # short in a long-only symbol. Anything else can be two REST reads
            # racing a fill, or one incomplete read, so it must persist on every
            # re-read and survive the single-symbol position check.
            hard = {symbol: reason for symbol, reason in violations.items()
                    if symbol in external_fills or reason == BROKER_SHORT_REASON}
            if hard:
                for symbol in hard:
                    details[symbol].pop('kind', None)
                return hard, details
            persistent = dict(violations) if persistent is None else {
                symbol: reason for symbol, reason in violations.items() if symbol in persistent}
            if not persistent:
                return {}, details
            if attempt == INVARIANT_SNAPSHOT_ATTEMPTS - 1:
                return await self._confirm_with_symbol_positions(persistent, details), details
            # Caller holds the submission lock: no new orders during ambiguity.
            await asyncio.sleep(INVARIANT_SNAPSHOT_RETRY_DELAYS[attempt])
        raise AssertionError('unreachable')

    async def _confirm_with_symbol_positions(
        self, violations: dict[str, str], details: dict[str, dict[str, Any]]
    ) -> dict[str, str]:
        """Re-check each quantity violation against the single-symbol position endpoint."""
        reader = getattr(self.alpaca, 'get_position_qty', None)
        if reader is None:
            return violations
        owned_by_symbol, _short = self._ledger_by_symbol()
        confirmed: dict[str, str] = {}
        for symbol, reason in violations.items():
            try:
                symbol_qty = await asyncio.to_thread(reader, symbol)
            except Exception:
                confirmed[symbol] = reason
                continue
            details[symbol]['symbol_endpoint_qty'] = symbol_qty
            required = (owned_by_symbol.get(symbol, 0.0) if reason == OWNED_EXCEEDS_REASON
                        else as_float(details[symbol].get('reserved_sell_qty'))
                        if reason == RESERVED_EXCEEDS_REASON else None)
            if required is not None and symbol_qty >= required - 1e-6:
                await self.log('warning', 'risk',
                               f'{symbol} 持仓列表读数与单标的持仓不一致（列表 {details[symbol].get("actual_qty")}，'
                               f'单标的 {symbol_qty}），判定为读取异常，未隔离', details[symbol])
                continue
            confirmed[symbol] = reason
        return confirmed

    def _hold_incidents(self) -> list[ExecutionIncident]:
        with SessionLocal() as db:
            return [row for row in db.scalars(select(ExecutionIncident).where(
                ExecutionIncident.user_id == self.user_id,
                ExecutionIncident.status == 'active',
            )).all() if (row.details or {}).get('destructive') is False]

    async def _resolve_ownership_lag_holds(self) -> None:
        """Auto-confirm non-destructive holds from fresh broker data, or escalate."""
        holds = self._hold_incidents()
        if not holds:
            return
        positions = await self._fresh_positions()
        open_orders = await self._fresh_open_orders()
        confirm_positions = await self._fresh_positions()
        violations = self._audit_long_only_invariants(positions, open_orders)
        confirm = self._audit_long_only_invariants(confirm_positions, open_orders)
        now = datetime.now(timezone.utc)
        recovered, escalated = [], []
        with SessionLocal() as db:
            for held in holds:
                incident = db.get(ExecutionIncident, held.id)
                details = dict(incident.details or {})
                created = self._payload_datetime(details.get('triggered_at')) or now
                if incident.symbol not in violations and incident.symbol not in confirm:
                    incident.status = 'contained'
                    incident.resolved_at = now
                    incident.details = {**details, 'resolution': 'auto_recovered_consistent',
                                        'recovered_at': now.isoformat(),
                                        'recovery_actual_qty': self._position_qty(confirm_positions, incident.symbol)}
                    recovered.append(incident.symbol)
                elif (now - created).total_seconds() >= OWNERSHIP_LAG_ESCALATE_SECONDS:
                    incident.reason = f"{OWNERSHIP_LAG_REASON}超过{OWNERSHIP_LAG_ESCALATE_SECONDS // 60}分钟，转为安全隔离"
                    incident.details = {**details, 'destructive': True, 'escalated_at': now.isoformat(),
                                        'snapshot_completed_at': None}
                    db.query(StrategyPosition).filter(
                        StrategyPosition.user_id == self.user_id,
                        StrategyPosition.symbol == incident.symbol,
                    ).update({StrategyPosition.qty: 0.0})
                    escalated.append(incident.symbol)
            state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
            remaining = db.scalar(select(ExecutionIncident.id).where(
                ExecutionIncident.user_id == self.user_id, ExecutionIncident.status == 'active'))
            resumed = bool(recovered and remaining is None and state is not None and state.status == 'paused'
                           and str(state.reason or '').startswith(HOLD_REASON_PREFIX))
            if resumed:
                state.status = 'running'
                state.reason = '执行安全核对通过：券商持仓已与策略归属一致，自动恢复'
            elif escalated and state is not None:
                state.reason = f"执行安全隔离：{'、'.join(escalated)} 持仓长时间与策略归属不一致"
            db.commit()
        for symbol in recovered:
            await self.log('warning', 'risk', f'{symbol} 成交后持仓已追平，执行安全核对自动通过')
        if resumed:
            await self.log('info', 'engine', '交易引擎已自动恢复：执行安全核对通过')
            await websocket_manager.broadcast(self.user_id, 'engine', {'status': 'running'})
        for symbol in escalated:
            await self.log('critical', 'risk', f'{symbol} 持仓长时间未追平，已转为安全隔离，需人工确认')

    async def _contain_active_execution_incidents(self) -> bool:
        held = {row.symbol for row in self._hold_incidents()}
        symbols = [symbol for symbol in self._active_incident_symbols() if symbol not in held]
        if not symbols or not self.alpaca.configured:
            return not self._active_incident_symbols()
        contained: list[str] = []
        async with self._order_submission_lock:
            started_at = datetime.now(timezone.utc).isoformat()
            try:
                open_orders = await self._fresh_open_orders()
                orders_at = datetime.now(timezone.utc).isoformat()
                positions = await self._fresh_positions()
                positions_at = datetime.now(timezone.utc).isoformat()
                snapshot_error = None
            except Exception as exc:
                snapshot_error = type(exc).__name__
            # External fills pause immediately, then capture the pre-cancel
            # broker observations. Keep the trigger pair for invariant incidents.
            with SessionLocal() as db:
                for symbol in symbols:
                    incident = db.scalar(select(ExecutionIncident).where(
                        ExecutionIncident.user_id == self.user_id,
                        ExecutionIncident.symbol == symbol,
                    ))
                    if incident is None or (incident.details or {}).get('snapshot_completed_at'):
                        continue
                    snapshot = ({'snapshot_started_at': started_at,
                                 'snapshot_error': snapshot_error,
                                 'snapshot_completed_at': datetime.now(timezone.utc).isoformat(),
                                 'actual_qty': None, 'open_orders': None}
                                if snapshot_error else self._incident_snapshot_details(
                                    symbol, positions, open_orders, snapshot_started_at=started_at,
                                    orders_observed_at=orders_at, positions_observed_at=positions_at))
                    incident.details = {**(incident.details or {}), **snapshot}
                    db.add(EventLog(user_id=self.user_id, level='critical', category='risk',
                                    message=f'{symbol} 执行安全隔离快照：{incident.reason}', details=incident.details))
                db.commit()
            if snapshot_error:
                return False
            for symbol in symbols:
                local_order_ids, local_client_ids = self._quantpilot_order_identity(
                    symbol
                )
                for order in open_orders:
                    if str(order.get("symbol", "")).upper() != symbol:
                        continue
                    if not self._is_quantpilot_order(
                        order, local_order_ids, local_client_ids
                    ):
                        continue
                    order_id = str(order.get("id") or "")
                    if not order_id or self._order_is_terminal(order):
                        continue
                    try:
                        await asyncio.to_thread(self.alpaca.cancel_order, order_id)
                    except Exception:
                        # A fresh snapshot below resolves response-loss ambiguity.
                        pass
            try:
                fresh_open_orders = await self._fresh_open_orders()
                fresh_positions = await self._fresh_positions()
            except Exception:
                return False
            adjustments = await self._reconcile_excess_ownership(symbols, fresh_positions)
            with SessionLocal() as db:
                for symbol in symbols:
                    open_sell_qty = self._reserved_sell_qty(
                        fresh_open_orders, symbol
                    )
                    actual_qty = self._position_qty(fresh_positions, symbol)
                    local_order_ids, local_client_ids = (
                        self._quantpilot_order_identity(symbol)
                    )
                    qp_open = any(
                        str(order.get("symbol", "")).upper() == symbol
                        and not self._order_is_terminal(order)
                        and self._is_quantpilot_order(
                            order, local_order_ids, local_client_ids
                        )
                        for order in fresh_open_orders
                    )
                    incident = db.scalar(
                        select(ExecutionIncident).where(
                            ExecutionIncident.user_id == self.user_id,
                            ExecutionIncident.symbol == symbol,
                        )
                    )
                    if (
                        incident is not None
                        and actual_qty >= -1e-6
                        and open_sell_qty <= 1e-6
                        and not qp_open
                    ):
                        incident.status = "contained"
                        incident.resolved_at = datetime.now(timezone.utc)
                        incident.details = {
                            **(incident.details or {}),
                            "resolution": "fresh_snapshot_safe",
                            **({"ledger_adjustment": adjustments[symbol]} if symbol in adjustments else {}),
                        }
                        contained.append(symbol)
                db.commit()
        for symbol in contained:
            await self.log(
                "warning",
                "risk",
                f"{symbol} 执行安全隔离已解除，可由用户确认后重新启动引擎",
            )
        return not self._active_incident_symbols()

    async def repair_missing_protection(self) -> list[dict[str, Any]]:
        """Re-arm a GTC stop/take OCO for long strategy positions that lost both legs.

        Covers positions whose DAY bracket legs expired at the close or were
        cancelled. Only runs while the engine is running and the market is open,
        never adds to existing partial protection, and never sells more than the
        broker position minus other open sells. Returns what was done or skipped.
        """
        if not hasattr(self.alpaca, "submit_protection_order") or not self.alpaca.configured:
            return []
        with SessionLocal() as db:
            state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
            if state is None or state.status != "running" or self._active_incident_symbols():
                return []
            rows = db.scalars(select(StrategyPosition).where(
                StrategyPosition.user_id == self.user_id, StrategyPosition.qty > 0)).all()
            owned = [(row.strategy_id, row.symbol.upper(), float(row.qty)) for row in rows
                     if not is_option_symbol(row.symbol)]
            strategies = {item.id: item for item in db.scalars(select(Strategy).where(
                Strategy.owner_user_id == self.user_id)).all()}
        candidates = []
        for strategy_id, symbol, qty in owned:
            strategy = strategies.get(strategy_id)
            try:
                definition = RuleDefinition.model_validate(strategy.definition) if strategy else None
            except Exception:
                definition = None
            if (definition is None or definition.is_short or definition.is_option
                    or definition.order.stop_loss is None or definition.order.take_profit is None):
                continue
            candidates.append((strategy_id, symbol, qty, definition))
        if not candidates:
            return []
        clock = await asyncio.to_thread(self.alpaca.get_clock)
        if not clock.get("is_open") or not self._accepting_new_orders(self._alpaca_connection_status()):
            return []
        results: list[dict[str, Any]] = []
        async with self._order_submission_lock:
            roles, owners, _configured = self._known_order_roles()
            open_orders = await self._with_held_sibling_legs(await self._fresh_open_orders())
            positions = await self._fresh_positions()
            for strategy_id, symbol, qty, definition in candidates:
                outcome = await self._repair_one_protection(
                    strategy_id, symbol, qty, definition, open_orders, positions, roles, owners)
                if outcome:
                    results.append(outcome)
        for outcome in results:
            level = "info" if outcome["status"] == "submitted" else "warning"
            key = (outcome["strategy_id"], outcome["symbol"], outcome["status"])
            now = datetime.now(timezone.utc)
            if outcome["status"] != "submitted" and now - self._protection_log_at.get(key, datetime.min.replace(
                    tzinfo=timezone.utc)) < timedelta(minutes=30):
                continue
            self._protection_log_at[key] = now
            await self.log(level, "risk", outcome["message"], outcome)
        return results

    async def _repair_one_protection(self, strategy_id, symbol, qty, definition, open_orders, positions,
                                     roles, owners) -> dict[str, Any] | None:
        base = {"strategy_id": strategy_id, "symbol": symbol, "qty": qty}
        live = [order for order in open_orders if execution_scope.is_open(order)
                and str(order.get("symbol") or "").upper() == symbol]
        mine = [order for order in live
                if owners.get(str(order.get("id") or "")) == strategy_id
                or owners.get(str(order.get("parent_order_id") or "")) == strategy_id]
        if any(execution_scope.order_role(order, roles) != execution_scope.ROLE_PROTECTIVE for order in mine):
            return None  # an entry or exit of this strategy is still working
        if mine:
            return None  # some protection exists; never stack a second OCO on it
        if self._has_pending_reconciliation(strategy_id, symbol):
            return None
        with SessionLocal() as db:
            entries = db.scalars(select(OrderRecord).where(
                OrderRecord.user_id == self.user_id, OrderRecord.strategy_id == strategy_id,
                OrderRecord.symbol == symbol, OrderRecord.side == "buy", OrderRecord.filled_qty > 0,
            ).order_by(OrderRecord.submitted_at.desc())).all()
            entry = next((row for row in entries if not (row.raw or {}).get("parent_order_id")
                          and as_float(row.filled_avg_price) > 0), None)
            generation = len(db.scalars(select(OrderRecord.id).where(
                OrderRecord.user_id == self.user_id, OrderRecord.strategy_id == strategy_id,
                OrderRecord.symbol == symbol, OrderRecord.client_order_id.like("qp-p-%"))).all())
        if entry is None:
            return {**base, "status": "skipped", "message": f"{symbol} 持仓缺少止损保护，但找不到开仓成交价，未补挂"}
        reference = as_float(entry.filled_avg_price)
        atr_values = {}
        for name, guard in (("stop", definition.order.stop_loss), ("take", definition.order.take_profit)):
            if guard.mode == "atr":
                frame = (await asyncio.to_thread(self.alpaca.recent_bars, [symbol], definition.timeframe,
                                                 max(60, guard.atr_period * 3))).get(symbol)
                atr_values[name] = latest_atr(frame, guard.atr_period) if frame is not None and not frame.empty else None
        stop = self._guard_price(reference, definition.order.stop_loss, atr_values.get("stop"), False)
        take = self._guard_price(reference, definition.order.take_profit, atr_values.get("take"), True)
        if stop is None or take is None:
            return {**base, "status": "skipped", "message": f"{symbol} 保护价所需 ATR 数据不足，暂未补挂"}
        quotes = await asyncio.to_thread(self.alpaca.get_latest_quotes, [symbol])
        bid = as_float((quotes.get(symbol) or {}).get("bid_price"))
        if bid <= 0 or bid <= stop:
            return {**base, "status": "skipped", "stop_price": stop, "bid": bid,
                    "message": f"{symbol} 现价 {bid:g} 已不高于止损价 {stop:g}，未补挂保护单，等待策略离场或人工处理"}
        actual = self._position_qty(positions, symbol)
        reserved = self._reserved_sell_qty(open_orders, symbol)
        if reserved + qty > max(actual, 0.0) + 1e-6:
            return {**base, "status": "skipped", "broker_qty": actual, "reserved_sell_qty": reserved,
                    "message": f"{symbol} 券商持仓不足以挂保护单（持仓 {actual:g}，已挂卖单 {reserved:g}），未补挂"}
        digest = hashlib.sha256(f"{self.user_id}:{strategy_id}:{symbol}:{entry.id}:{generation}".encode()).hexdigest()[:40]
        client_order_id = f"qp-p-{digest}"
        order = await asyncio.to_thread(self.alpaca.get_order_by_client_id, client_order_id)
        if order is None:
            order = await asyncio.to_thread(
                self.alpaca.submit_protection_order, symbol, qty, stop, take, client_order_id)
        with SessionLocal() as db:
            record = db.get(OrderRecord, str(order.get("id")))
            if record is None:
                record = OrderRecord(id=str(order.get("id")), user_id=self.user_id, client_order_id=client_order_id,
                                     strategy_id=strategy_id, signal_id=entry.signal_id, symbol=symbol, side="sell",
                                     order_type=str(order.get("type") or "limit"), qty=qty,
                                     status=self._order_status_str(order), filled_qty=0.0, raw=order)
                db.add(record)
                db.flush()
            self._register_order_legs(db, record, order)
            db.commit()
        return {**base, "status": "submitted", "stop_price": stop, "take_price": take, "order_id": str(order.get("id")),
                "message": f"{symbol} 持仓止损止盈已失效，已补挂 GTC 保护单 {qty:g} 股（止损 {stop:g} / 止盈 {take:g}）"}

    async def _reconcile_excess_ownership(
        self, symbols: list[str], positions: list[dict[str, Any]]
    ) -> dict[str, dict[str, Any]]:
        """Reduce long ownership to the broker quantity, only when two reads agree.

        The newest ownership rows are reduced first. Nothing changes when the
        single-symbol endpoint disagrees with the position list.
        """
        reader = getattr(self.alpaca, 'get_position_qty', None)
        adjustments: dict[str, dict[str, Any]] = {}
        for symbol in symbols:
            listed = max(0.0, self._position_qty(positions, symbol))
            with SessionLocal() as db:
                rows = db.scalars(select(StrategyPosition).where(
                    StrategyPosition.user_id == self.user_id,
                    StrategyPosition.symbol == symbol,
                    StrategyPosition.qty > 0,
                ).order_by(StrategyPosition.updated_at.desc())).all()
                owned = sum(row.qty for row in rows)
                if owned <= listed + 1e-6:
                    continue
                if reader is not None:
                    try:
                        confirmed = max(0.0, await asyncio.to_thread(reader, symbol))
                    except Exception:
                        continue
                    if abs(confirmed - listed) > 1e-6:
                        continue
                excess = owned - listed
                before = {row.strategy_id: row.qty for row in rows}
                for row in rows:
                    cut = min(row.qty, excess)
                    row.qty -= cut
                    excess -= cut
                    if row.qty <= 1e-9:
                        row.qty = 0.0
                        row.entry_count = 0
                    if excess <= 1e-9:
                        break
                after = {row.strategy_id: row.qty for row in rows}
                db.commit()
            adjustments[symbol] = {"broker_qty": listed, "owned_before": before, "owned_after": after}
            await self.log('warning', 'risk', f'{symbol} 策略归属已按两次确认的券商持仓 {listed:g} 股下调',
                           adjustments[symbol])
        return adjustments

    async def _cancel_strategy_symbol_orders(
        self,
        strategy_id: str,
        symbol: str,
        open_orders: list[dict[str, Any]] | None = None,
    ) -> None:
        with SessionLocal() as db:
            own_order_ids = set(
                db.scalars(
                    select(OrderRecord.id).where(
                        OrderRecord.user_id == self.user_id,
                        OrderRecord.strategy_id == strategy_id,
                        OrderRecord.symbol == symbol,
                    )
                ).all()
            )
        current = await self._fresh_open_orders()
        if open_orders is None:
            open_orders = current
        else:
            open_orders[:] = current
        for _attempt in range(2):
            targets = [order for order in current
                       if not self._order_is_terminal(order) and
                       (str(order.get('id') or '') in own_order_ids or
                        str(order.get('parent_order_id') or '') in own_order_ids)]
            if not targets:
                return
            for order in targets:
                order_id = str(order.get('id') or '')
                try:
                    await asyncio.to_thread(self.alpaca.cancel_order, order_id)
                except Exception as exc:
                    logger.warning("Unable to cancel strategy order %s: %s", order_id, exc)
            # A lost cancel response is not a failed cancellation; an ACK is
            # not proof of completion either. Only retry broker-open orders.
            current = await self._fresh_open_orders()
            open_orders[:] = current
        still_open = [str(order.get('id') or '') for order in current
                      if not self._order_is_terminal(order) and
                      (str(order.get('id') or '') in own_order_ids or
                       str(order.get('parent_order_id') or '') in own_order_ids)]
        if still_open:
            raise StrategyOrderCancellationError(still_open)

    async def evaluate_active_strategies(self, *, force: bool = False) -> None:
        now = datetime.now(timezone.utc)
        if not force and now < self._next_strategy_evaluation:
            return
        # Reserve the next slot before performing network I/O. A slow cycle must
        # never cause another evaluation to overlap or immediately repeat.
        self._next_strategy_evaluation = now + timedelta(
            seconds=EVALUATION_INTERVAL_SECONDS
        )
        with SessionLocal() as db:
            strategies = db.scalars(
                select(Strategy).where(Strategy.enabled.is_(True), Strategy.is_template.is_(False))
                .where(Strategy.owner_user_id == self.user_id)
                .order_by(Strategy.created_at, Strategy.id)
            ).all()
        prepared = self._prepare_strategies(strategies)
        if not prepared:
            await self._resume_pending_submissions_cycle(now)
            return
        await self._evaluate_prepared_strategies(prepared, now)

    async def evaluate_strategy(self, strategy_id: str) -> None:
        """Evaluate one strategy using the same snapshot path as the batch engine."""
        with SessionLocal() as db:
            strategy = db.scalar(
                select(Strategy).where(
                    Strategy.id == strategy_id, Strategy.owner_user_id == self.user_id
                )
            )
            if strategy is None or not strategy.enabled:
                return
        prepared = self._prepare_strategies([strategy])
        if prepared:
            await self._evaluate_prepared_strategies(
                prepared, datetime.now(timezone.utc)
            )

    def _prepare_strategies(self, strategies: list[Strategy]) -> list[PreparedStrategy]:
        prepared: list[PreparedStrategy] = []
        for strategy in strategies:
            try:
                definition = RuleDefinition.model_validate(strategy.definition)
            except Exception as exc:
                logger.warning("Invalid strategy %s skipped: %s", strategy.id, exc)
                continue
            prepared.append(PreparedStrategy(strategy=strategy, definition=definition))
        return prepared

    def _pending_submission_ids(self) -> list[str]:
        now = datetime.now(timezone.utc)
        with SessionLocal() as db:
            signals = db.scalars(
                select(Signal)
                .where(
                    Signal.user_id == self.user_id,
                    Signal.status == "pending_submission",
                )
                .order_by(Signal.created_at, Signal.id)
            ).all()
        result: list[str] = []
        for signal in signals:
            next_attempt_at = self._payload_datetime(
                (signal.payload or {}).get("next_attempt_at")
            )
            if next_attempt_at is None or next_attempt_at <= now:
                result.append(signal.id)
        return result

    @staticmethod
    def _payload_datetime(value: Any) -> datetime | None:
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    async def _log_pending_connection_wait(self, count: int, state: str) -> None:
        now = datetime.now(timezone.utc)
        if now - self._last_pending_wait_log < timedelta(
            seconds=CONNECTION_ERROR_LOG_INTERVAL_SECONDS
        ):
            return
        self._last_pending_wait_log = now
        await self.log(
            "warning",
            "order",
            f"{count} 个待提交订单意图正在等待 Alpaca 连接恢复",
            {"pending_count": count, "connection_state": state},
        )

    async def _resume_pending_submissions_cycle(
        self, cycle_started_at: datetime
    ) -> None:
        """Drain persisted order intents even if their strategy is now unavailable.

        This path performs no Alpaca request when the outbox is empty.  A paused
        engine never reaches it because the run loop only evaluates while running.
        """
        if not self._pending_submission_ids():
            return
        try:
            clock = await asyncio.to_thread(self.alpaca.get_clock)
            self.market_open_observed = bool(clock.get("is_open"))
            if not bool(clock.get("is_open")):
                self._next_strategy_evaluation = cycle_started_at + timedelta(
                    seconds=CLOSED_MARKET_INTERVAL_SECONDS
                )
                if self._snapshot_connection_ready(
                    self._alpaca_connection_status()
                ):
                    await self._record_connection_recovery()
                return
            account = await asyncio.to_thread(self.alpaca.get_account)
            await self._refresh_risk_equity_snapshot(account)
            positions = await asyncio.to_thread(self.alpaca.get_positions)
            raw_open_orders = await asyncio.to_thread(self.alpaca.get_orders, "open")
            open_orders = self._enrich_open_orders(raw_open_orders)
            connection = self._alpaca_connection_status()
            if not self._snapshot_connection_ready(connection):
                raise RuntimeError(
                    str(connection.get("message") or "Alpaca 连接尚未完全恢复")
                )
            await self._resume_pending_submissions(
                open_orders,
                account=account,
                positions=positions,
                clock=clock,
            )
        except Exception as exc:
            await self._record_connection_failure(exc)
            return
        await self._record_connection_recovery()

    async def _evaluate_prepared_strategies(
        self, prepared: list[PreparedStrategy], cycle_started_at: datetime
    ) -> None:
        self._abort_new_orders_for_cycle = False
        try:
            clock = await asyncio.to_thread(self.alpaca.get_clock)
            self.market_open_observed = bool(clock.get("is_open"))
            if not bool(clock.get("is_open")):
                self._next_strategy_evaluation = cycle_started_at + timedelta(
                    seconds=CLOSED_MARKET_INTERVAL_SECONDS
                )
                await self._preopen_check(prepared, clock)
                if self._snapshot_connection_ready(
                    self._alpaca_connection_status()
                ):
                    await self._record_connection_recovery()
                return

            now_et = datetime.now(ET)
            eligible = [
                item
                for item in prepared
                if now_et.weekday() in item.definition.schedule.weekdays
            ]
            # Expiry and premium exits run on every trading day, whatever the entry schedule.
            option_items = [item for item in prepared if item.definition.is_option]
            if not eligible and not option_items:
                await self._record_connection_recovery()
                return

            # Trading calls share one requests.Session/lock.  Run them in order so
            # the first exhausted retry budget aborts the cycle immediately instead
            # of letting two queued calls extend the outage window.
            account = await asyncio.to_thread(self.alpaca.get_account)
            await self._refresh_risk_equity_snapshot(account)
            positions = await asyncio.to_thread(self.alpaca.get_positions)
            raw_open_orders = await asyncio.to_thread(self.alpaca.get_orders, "open")
            open_orders = self._enrich_open_orders(raw_open_orders)
            bars_by_timeframe = await self._fetch_grouped_bars(eligible)
            connection = self._alpaca_connection_status()
            if not self._snapshot_connection_ready(connection):
                raise RuntimeError(
                    str(connection.get("message") or "Alpaca 连接尚未完全恢复")
                )
            await self._resume_pending_submissions(
                open_orders,
                account=account,
                positions=positions,
                clock=clock,
                reference_bars=self._latest_reference_bars(
                    bars_by_timeframe, now_et
                ),
            )
            if not self._accepting_new_orders(self._alpaca_connection_status()):
                raise RuntimeError("Alpaca 下单通道尚未恢复，本轮不生成新信号")
        except Exception as exc:
            await self._record_connection_failure(exc)
            return

        await self._record_connection_recovery()
        snapshot = EvaluationSnapshot(
            clock=clock,
            account=account,
            positions=positions,
            position_map={
                str(position.get("symbol", "")).upper(): position
                for position in positions
            },
            open_orders=open_orders,
            bars_by_timeframe=bars_by_timeframe,
        )
        for item in eligible:
            try:
                await self._evaluate_prepared_strategy(item, snapshot, now_et)
            except Exception as exc:
                await self.log(
                    "error",
                    "strategy",
                    f"策略 {item.strategy.name} 执行失败: {exc}",
                )
        if option_items and not self._abort_new_orders_for_cycle:
            try:
                await self._manage_option_positions(option_items, snapshot)
            except Exception as exc:
                await self.log("error", "strategy", f"期权持仓管理失败: {exc}")

    def _alpaca_connection_status(self) -> dict[str, Any]:
        status = getattr(self.alpaca, "connection_status", None)
        if status is None:
            return {"state": "connected", "connected": True}
        return dict(status())

    @staticmethod
    def _snapshot_connection_ready(connection: dict[str, Any]) -> bool:
        state = str(connection.get("state") or "unknown")
        if state == "connected":
            return True
        if state != "degraded":
            return False
        failures = (connection.get("health") or {}).get("failed_operations") or []
        critical = {
            ("trading", "clock"),
            ("trading", "account"),
            ("trading", "positions"),
            ("trading", "orders:open"),
            ("trading", "calendar"),
            ("data", "stock_bars"),
        }
        return not any(
            (str(item.get("channel")), str(item.get("operation"))) in critical
            for item in failures
        )

    @classmethod
    def _accepting_new_orders(cls, connection: dict[str, Any]) -> bool:
        if not cls._snapshot_connection_ready(connection):
            return False
        failures = (connection.get("health") or {}).get("failed_operations") or []
        return not any(
            str(item.get("channel")) == "trading"
            and str(item.get("operation")) == "submit_order"
            for item in failures
        )

    @staticmethod
    def _reconciliation_connection_ready(connection: dict[str, Any]) -> bool:
        if not bool(connection.get("configured", True)):
            return False
        trading = (connection.get("health") or {}).get("trading") or {}
        if trading:
            return str(trading.get("state") or "closed") != "open"
        return str(connection.get("state") or "unknown") != "circuit_open"

    async def _fetch_grouped_bars(
        self, prepared: list[PreparedStrategy]
    ) -> dict[str, dict[str, pd.DataFrame]]:
        symbols_by_timeframe: dict[str, set[str]] = defaultdict(set)
        bars_by_timeframe: dict[str, int] = {}
        for item in prepared:
            timeframe = item.definition.timeframe
            symbols_by_timeframe[timeframe].update(item.definition.symbols)
            bars_by_timeframe[timeframe] = max(
                bars_by_timeframe.get(timeframe, 0),
                max(
                    item.definition.warmup_bars,
                    self._definition_required_bars(item.definition),
                )
                + 20,
            )

        result: dict[str, dict[str, pd.DataFrame]] = {}
        for timeframe in sorted(symbols_by_timeframe):
            result[timeframe] = await asyncio.to_thread(
                self.alpaca.recent_bars,
                sorted(symbols_by_timeframe[timeframe]),
                timeframe,
                bars_by_timeframe[timeframe],
            )
        return result

    @staticmethod
    def _latest_reference_bars(
        bars_by_timeframe: dict[str, dict[str, pd.DataFrame]],
        now_et: datetime,
    ) -> dict[tuple[str, str], tuple[datetime, float, pd.DataFrame]]:
        latest: dict[tuple[str, str], tuple[datetime, float, pd.DataFrame]] = {}
        for timeframe, frames in bars_by_timeframe.items():
            for symbol, frame in frames.items():
                if frame is None or frame.empty or "close" not in frame:
                    continue
                completed = TradingEngine._completed_bars(frame, timeframe, now_et)
                if completed.empty:
                    continue
                timestamp = pd.Timestamp(completed.index[-1]).to_pydatetime()
                if timestamp.tzinfo is None:
                    timestamp = timestamp.replace(tzinfo=timezone.utc)
                latest[(timeframe, symbol.upper())] = (
                    timestamp.astimezone(timezone.utc),
                    float(completed.iloc[-1]["close"]),
                    completed,
                )
        return latest

    async def _evaluate_prepared_strategy(
        self,
        item: PreparedStrategy,
        snapshot: EvaluationSnapshot,
        now_et: datetime,
    ) -> None:
        strategy = item.strategy
        definition = item.definition
        bars_by_symbol = snapshot.bars_by_timeframe.get(definition.timeframe, {})
        candidates: list[tuple] = []
        for symbol in definition.symbols:
            if self._abort_new_orders_for_cycle or not self._accepting_new_orders(
                self._alpaca_connection_status()
            ):
                return
            frame = bars_by_symbol.get(symbol)
            required_bars = max(
                3,
                definition.warmup_bars,
                self._definition_required_bars(definition),
            )
            if frame is None or frame.empty:
                await self._log_insufficient_bars(
                    strategy, symbol, definition.timeframe, 0, required_bars
                )
                continue
            frame = self._completed_bars(frame, definition.timeframe, now_et)
            if frame.empty:
                await self._log_insufficient_bars(
                    strategy, symbol, definition.timeframe, 0, required_bars
                )
                continue
            if len(frame) < required_bars:
                await self._log_insufficient_bars(
                    strategy, symbol, definition.timeframe, len(frame), required_bars
                )
                self._record_evaluation(strategy, symbol, definition.timeframe, 'insufficient_bars',
                                        frame.index[-1], available_bars=len(frame), required_bars=required_bars)
                # Do not consume this bar.  A later REST refill can provide the
                # missing history and safely evaluate the same completed bar.
                continue
            self._last_insufficient_data_log.pop((strategy.id, symbol), None)
            latest_timestamp = frame.index[-1]
            latest_key = latest_timestamp.isoformat()
            key = (strategy.id, symbol)
            if self._last_evaluated.get(key) == latest_key:
                if key in self._evaluation_status:
                    self._evaluation_status[key]['checked_at'] = datetime.now(timezone.utc).isoformat()
                continue
            if self._has_pending_reconciliation(strategy.id, symbol):
                self._record_evaluation(strategy, symbol, definition.timeframe, 'waiting_reconciliation', latest_timestamp)
                # The previous submit may already exist remotely. Leave this bar
                # unconsumed and wait for reconciliation instead of risking a duplicate.
                continue

            outcome = 'no_trigger'
            try:
                self.cache_bars(symbol, definition.timeframe, frame.tail(5))
                entry = evaluate_latest(frame, definition.entry)
                exit_ = evaluate_latest(frame, definition.exit)
                account_position_qty = as_float(
                    snapshot.position_map.get(symbol, {}).get("qty")
                )
                if definition.is_short or definition.is_option:
                    outcome, has_position = await self._evaluate_derived_strategy(
                        strategy, definition, symbol, frame, entry, exit_, snapshot, account_position_qty)
                    if outcome == "entry_candidate":
                        candidates.append((symbol, frame, entry, exit_, has_position, key, latest_key,
                                           latest_timestamp))
                        continue
                    self._last_evaluated[key] = latest_key
                    self._record_evaluation(strategy, symbol, definition.timeframe, outcome, latest_timestamp,
                                            entry_matched=bool(entry.matched), exit_matched=bool(exit_.matched),
                                            has_position=has_position)
                    continue
                owned_qty = min(
                    self._owned_qty(strategy.id, symbol), account_position_qty
                )
                has_position = owned_qty > 0

                validation = definition.paper_validation
                if validation:
                    expired = datetime.now(timezone.utc) >= validation.expires_at
                    if has_position and expired:
                        exit_ = RuleResult(True, frame.index[-1], ['Paper验证截止，仅卖出测试策略归属仓位'])
                    elif not has_position and self._validation_entry_reason(strategy.id, definition):
                        try:
                            await self.disable_strategy(strategy.id)
                            await self.log('info', 'validation', f'{strategy.name} 已达到验证上限/截止时间，自动停用')
                        except StrategyExecutionActiveError:
                            pass
                        continue

                if has_position and exit_.matched:
                    outcome = 'exit_signal'
                    await self._create_exit_signal(
                        strategy,
                        definition,
                        symbol,
                        frame,
                        exit_,
                        owned_qty,
                        snapshot.open_orders,
                        snapshot.positions,
                    )
                else:
                    blocked = (self._entry_block(strategy.id, symbol, definition, frame, has_position)
                               if entry.matched else '')
                    if entry.matched and not blocked:
                        # Created after every symbol was evaluated, in allocation order.
                        candidates.append((symbol, frame, entry, exit_, has_position, key, latest_key,
                                           latest_timestamp))
                        continue
                    elif entry.matched:
                        outcome = blocked
            except Exception as exc:
                self._record_evaluation(strategy, symbol, definition.timeframe, 'error', latest_timestamp,
                                        error=str(exc)[:300])
                await self.log(
                    "error",
                    "strategy",
                    f"{strategy.name}/{symbol} 处理失败: {exc}",
                )
                continue

            # Only consume the bar after all local evaluation and order handling
            # completed. Snapshot/data failures therefore leave it retryable.
            self._last_evaluated[key] = latest_key
            self._record_evaluation(strategy, symbol, definition.timeframe, outcome, latest_timestamp,
                                    entry_matched=bool(entry.matched), exit_matched=bool(exit_.matched),
                                    has_position=has_position)
        await self._create_allocated_entries(item, snapshot, candidates)

    @staticmethod
    def _allocation_order(definition: RuleDefinition, candidates: list[tuple]) -> list[tuple]:
        """Same ordering as the backtester: list order, or score (rate of change) then symbol."""
        if definition.position.allocation != "score":
            return list(candidates)
        lookback = definition.position.score_lookback
        return sorted(candidates, key=lambda c: (-signal_score(c[1], len(c[1]) - 1, lookback), c[0]))

    async def _create_allocated_entries(self, item: PreparedStrategy, snapshot: "EvaluationSnapshot",
                                        candidates: list[tuple]) -> None:
        strategy, definition = item.strategy, item.definition
        if not candidates:
            return
        ordered = self._allocation_order(definition, candidates)
        budget_cap = None
        if definition.position.allocation == "budget_split":
            budget_cap = max(0.0, as_float(snapshot.account.get("buying_power"))) / len(ordered)
        for rank, (symbol, frame, entry, exit_, has_position, key, latest_key, latest_timestamp) in enumerate(ordered, 1):
            if self._abort_new_orders_for_cycle or not self._accepting_new_orders(self._alpaca_connection_status()):
                return  # unconsumed: the same bars are evaluated again next cycle
            try:
                await self._create_entry_signal(
                    strategy, definition, symbol, frame, entry, snapshot.account, snapshot.positions,
                    snapshot.open_orders, snapshot.clock, budget_cap=budget_cap)
            except Exception as exc:
                self._record_evaluation(strategy, symbol, definition.timeframe, 'error', latest_timestamp,
                                        error=str(exc)[:300])
                await self.log("error", "strategy", f"{strategy.name}/{symbol} 处理失败: {exc}")
                continue
            self._last_evaluated[key] = latest_key
            self._record_evaluation(strategy, symbol, definition.timeframe, 'entry_signal', latest_timestamp,
                                    entry_matched=True, exit_matched=bool(exit_.matched),
                                    has_position=has_position, priority_rank=rank)

    def _supports(self, definition: RuleDefinition) -> str:
        """Empty when the current broker can execute this strategy kind, else the reason."""
        if definition.is_short and not getattr(self.alpaca, "supports_short", False):
            return "当前券商接入不支持做空"
        if definition.is_option and not getattr(self.alpaca, "supports_options", False):
            return "当前券商接入不支持期权"
        return ""

    async def _evaluate_derived_strategy(
        self, strategy: Strategy, definition: RuleDefinition, symbol: str, frame: pd.DataFrame,
        entry: RuleResult, exit_: RuleResult, snapshot: "EvaluationSnapshot", account_position_qty: float,
    ) -> tuple[str, bool]:
        """Short-stock and long-option strategies; long stocks keep the original path."""
        unsupported = self._supports(definition)
        if unsupported:
            await self._log_throttled(strategy, symbol, f"{strategy.name}: {unsupported}，未生成订单")
            return "unsupported", False
        validation = definition.paper_validation
        expired = bool(validation and datetime.now(timezone.utc) >= validation.expires_at)
        if expired:
            exit_ = RuleResult(True, frame.index[-1], ['Paper验证截止，仅平掉测试策略归属仓位'])
        if definition.is_short:
            owned = min(self._owned_short_qty(strategy.id, symbol), max(0.0, -account_position_qty))
            has_position = owned > 0
            if has_position and exit_.matched:
                await self._create_exit_signal(strategy, definition, symbol, frame, exit_, owned,
                                               snapshot.open_orders, snapshot.positions, action="cover")
                return "exit_signal", True
        else:
            contracts = {
                contract: min(qty, as_float(snapshot.position_map.get(contract, {}).get("qty")))
                for contract, qty in self._owned_option_contracts(strategy.id, symbol).items()
            }
            contracts = {contract: qty for contract, qty in contracts.items() if qty > 0}
            has_position = bool(contracts)
            if has_position and exit_.matched:
                for contract, qty in sorted(contracts.items()):
                    await self._create_exit_signal(strategy, definition, contract, frame, exit_, qty,
                                                   snapshot.open_orders, snapshot.positions)
                return "exit_signal", True
        if validation and not has_position and self._validation_entry_reason(strategy.id, definition):
            try:
                await self.disable_strategy(strategy.id)
                await self.log('info', 'validation', f'{strategy.name} 已达到验证上限/截止时间，自动停用')
            except StrategyExecutionActiveError:
                pass
            return "validation_finished", False
        blocked = self._entry_block(strategy.id, symbol, definition, frame, has_position) if entry.matched else ''
        if entry.matched and not blocked:
            if definition.is_short:
                return "entry_candidate", has_position
            else:
                await self._create_option_entry_signal(strategy, definition, symbol, frame, entry, snapshot)
            return "entry_signal", has_position
        return (blocked if entry.matched else "no_trigger"), has_position

    async def _log_throttled(self, strategy: Strategy, symbol: str, message: str) -> None:
        key = (strategy.id, f"notice:{symbol}")
        now = datetime.now(timezone.utc)
        last = self._last_insufficient_data_log.get(key)
        if last is not None and (now - last).total_seconds() < INSUFFICIENT_DATA_LOG_INTERVAL_SECONDS:
            return
        self._last_insufficient_data_log[key] = now
        await self.log("warning", "strategy", message)

    async def _log_insufficient_bars(
        self,
        strategy: Strategy,
        symbol: str,
        timeframe: str,
        available: int,
        required: int,
    ) -> None:
        key = (strategy.id, symbol)
        now = datetime.now(timezone.utc)
        last_logged = self._last_insufficient_data_log.get(key)
        if (
            last_logged is not None
            and now - last_logged
            < timedelta(seconds=INSUFFICIENT_DATA_LOG_INTERVAL_SECONDS)
        ):
            return
        self._last_insufficient_data_log[key] = now
        await self.log(
            "warning",
            "market_data",
            f"{strategy.name}/{symbol} 历史K线不足，暂不评估："
            f"{available}/{required} 根 {timeframe} 已完成K线",
            {
                "strategy_id": strategy.id,
                "symbol": symbol,
                "timeframe": timeframe,
                "available_bars": available,
                "required_bars": required,
            },
        )

    @staticmethod
    def _completed_bars(
        frame: pd.DataFrame, timeframe: str, now_et: datetime
    ) -> pd.DataFrame:
        """Return only bars whose full interval has elapsed.

        Alpaca timestamps intraday bars at their start.  Evaluating the latest
        15-minute bar at 10:07, for example, leaks eight minutes of future data.
        Daily bars instead complete at the regular New York session close.
        """
        if frame.empty:
            return frame
        index = pd.DatetimeIndex(frame.index)
        if index.tz is None:
            index = index.tz_localize(timezone.utc)
        session_closes = frame.attrs.get("session_closes", {})

        def session_close(session_date) -> datetime:
            raw = session_closes.get(session_date.isoformat())
            if raw:
                parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    return parsed.replace(tzinfo=ET)
                return parsed.astimezone(ET)
            return datetime.combine(
                session_date, datetime_time(16, 0), tzinfo=ET
            )

        if timeframe == "1Day":
            local_index = index.tz_convert(ET)
            mask = [
                now_et >= session_close(timestamp.date())
                for timestamp in local_index
            ]
        elif timeframe == "1Hour":
            local_index = index.tz_convert(ET)
            now_utc = pd.Timestamp(now_et).tz_convert(timezone.utc)
            mask = [
                pd.Timestamp(
                    min(
                        timestamp.to_pydatetime() + timedelta(hours=1),
                        session_close(timestamp.date()),
                    )
                ).tz_convert(timezone.utc)
                <= now_utc
                for timestamp in local_index
            ]
        else:
            seconds = TIMEFRAME_SECONDS[timeframe]
            now_utc = pd.Timestamp(now_et).tz_convert(timezone.utc)
            mask = index + pd.to_timedelta(seconds, unit="s") <= now_utc
        return frame.loc[mask]

    @classmethod
    def _definition_required_bars(cls, definition: RuleDefinition) -> int:
        return required_history(definition)

    @staticmethod
    def _operand_required_bars(operand: Any) -> int:
        return operand_required_history(operand)

    async def _record_connection_failure(self, exc: Exception) -> None:
        now = datetime.now(timezone.utc)
        should_log = (
            not self._connection_failure_active
            or now - self._last_connection_error_log
            >= timedelta(seconds=CONNECTION_ERROR_LOG_INTERVAL_SECONDS)
        )
        self._connection_failure_active = True
        if not should_log:
            return
        self._last_connection_error_log = now
        await self.log(
            "error",
            "connection",
            f"Alpaca 连接异常，本轮全部策略已安全跳过: {exc}",
            {"error_type": type(exc).__name__},
        )

    async def _record_connection_recovery(self) -> None:
        if not self._connection_failure_active:
            return
        self._connection_failure_active = False
        await self.log("info", "connection", "Alpaca 连接已恢复，策略评估自动继续")

    def _enrich_open_orders(self, orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
        order_ids = [str(order.get("id", "")) for order in orders if order.get("id")]
        enriched = [dict(order) for order in orders]
        with SessionLocal() as db:
            records = (
                db.scalars(
                    select(OrderRecord).where(
                        OrderRecord.user_id == self.user_id,
                        OrderRecord.id.in_(order_ids),
                    )
                ).all()
                if order_ids
                else []
            )
            pending_signals = db.scalars(
                select(Signal).where(
                    Signal.user_id == self.user_id,
                    Signal.status.in_(UNRESOLVED_ORDER_STATUSES),
                )
            ).all()
        notional_by_id = {
            record.id: record.notional for record in records if record.notional
        }
        for order in enriched:
            order["_estimated_notional"] = notional_by_id.get(
                str(order.get("id", ""))
            )

        existing_client_ids = {
            str(order.get("client_order_id", ""))
            for order in enriched
            if order.get("client_order_id")
        }
        for signal in pending_signals:
            payload = signal.payload or {}
            client_order_id = str(payload.get("client_order_id") or "")
            if (
                signal.action not in ENTRY_ACTIONS
                or not client_order_id
                or client_order_id in existing_client_ids
            ):
                continue
            enriched.append(
                {
                    "id": f"pending:{signal.id}",
                    "client_order_id": client_order_id,
                    "symbol": signal.symbol,
                    "side": ORDER_SIDE_FOR_ACTION[signal.action],
                    **({"_entry": True} if signal.action == "short" else {}),
                    "qty": payload.get("qty"),
                    "status": signal.status,
                    "_estimated_notional": payload.get("notional"),
                }
            )
        return enriched

    def _has_pending_reconciliation(self, strategy_id: str, symbol: str) -> bool:
        """Return whether any unresolved order intent blocks another signal.

        Option intents are stored under the contract symbol and block their underlying.
        """
        with SessionLocal() as db:
            symbols = db.scalars(
                select(Signal.symbol).where(
                    Signal.user_id == self.user_id,
                    Signal.strategy_id == strategy_id,
                    Signal.status.in_(UNRESOLVED_ORDER_STATUSES),
                )
            ).all()
        target = symbol.upper()
        return any(str(item).upper() == target
                   or (is_option_symbol(item) and underlying_of(item) == target) for item in symbols)

    def _entry_state(self, strategy_id: str, symbol: str, definition: RuleDefinition) -> tuple[int, datetime | None]:
        """Entries in the open position and the signal bar of the latest filled entry.

        Options are tracked per contract; the underlying aggregates its contracts.
        """
        with SessionLocal() as db:
            rows = db.scalars(select(StrategyPosition).where(
                StrategyPosition.user_id == self.user_id,
                StrategyPosition.strategy_id == strategy_id,
            )).all()
        target = symbol.upper()
        if definition.is_option:
            rows = [row for row in rows if is_option_symbol(row.symbol) and underlying_of(row.symbol) == target]
        else:
            rows = [row for row in rows if row.symbol.upper() == target]
        entries = sum(int(row.entry_count or 0) for row in rows if abs(row.qty or 0) > 1e-9)
        anchors = [row.last_entry_bar for row in rows if row.last_entry_bar is not None]
        anchor = max(anchors) if anchors else None
        if anchor is not None and anchor.tzinfo is None:
            anchor = anchor.replace(tzinfo=timezone.utc)
        return entries, anchor

    def _entry_block(self, strategy_id: str, symbol: str, definition: RuleDefinition,
                     frame: pd.DataFrame, has_position: bool) -> str:
        """Shared pyramiding, max_additions and bar-counted cooldown rule (see entry_decision)."""
        entries, anchor = self._entry_state(strategy_id, symbol, definition)
        if has_position and entries <= 0:
            entries = 1
        return entry_eligibility(definition, has_position=has_position, entries=entries,
                                 bars_since=bars_since_entry(frame.index, anchor))

    @staticmethod
    def _entry_time_in_force(payload: dict[str, Any]) -> str:
        """Bracket legs inherit the entry's TIF; DAY legs expire at the close.

        A market entry fills at once, so GTC only keeps its stop/take legs alive
        overnight, matching the backtest where protection persists until exit.
        """
        if (str(payload.get("order_type") or "market") == "market"
                and payload.get("stop_price") is not None and payload.get("take_price") is not None):
            return "gtc"
        return str(payload.get("time_in_force") or "day")

    def _fractionable(self, asset: dict[str, Any]) -> bool:
        """Fractional quantities need both the asset and the broker connection to allow them."""
        return bool(asset.get('fractionable', True)) and bool(getattr(self.alpaca, 'supports_fractional', True))

    def _validation_entry_reason(self, strategy_id, definition, *, signal_id=None, qty=None, notional=None):
        validation = definition.paper_validation
        if validation is None:
            return ''
        if not getattr(self.alpaca, 'paper', True):
            return 'Paper验证规则不能在真实账户执行'
        if datetime.now(timezone.utc) >= validation.expires_at:
            return 'Paper验证已到截止时间'
        with SessionLocal() as db:
            statement = select(Signal.id).where(Signal.user_id == self.user_id,
                Signal.strategy_id == strategy_id, Signal.action.in_(ENTRY_ACTIONS))
            if signal_id:
                statement = statement.where(Signal.id != signal_id)
            attempts = len(db.scalars(statement).all())
        if attempts >= validation.max_entries:
            return 'Paper验证已达到最大买入次数'
        if qty is not None and qty > validation.max_quantity + 1e-9:
            return 'Paper验证超过单次股数/张数上限'
        if notional is not None and notional > validation.max_notional + 0.01:
            return 'Paper验证超过单次金额上限'
        return ''

    async def _create_entry_signal(
        self,
        strategy: Strategy,
        definition: RuleDefinition,
        symbol: str,
        frame: pd.DataFrame,
        result,
        account: dict[str, Any],
        positions: list[dict[str, Any]],
        open_orders: list[dict[str, Any]],
        clock: dict[str, Any],
        budget_cap: float | None = None,
    ) -> None:
        if definition.order.trailing_stop and not getattr(self.alpaca, 'supports_trailing_stop', True):
            await self.log('warning', 'risk', f'{strategy.name}: 当前券商接入不支持移动止损，未创建买单')
            return
        short = definition.is_short
        price = float(frame.iloc[-1]["close"])
        equity = as_float(account.get("equity"))
        config = definition.position
        atr_value = latest_atr(frame, definition.order.stop_loss.atr_period if definition.order.stop_loss else 14)
        stop_price = self._guard_price(price, definition.order.stop_loss, atr_value, False, short=short)
        take_atr = latest_atr(frame, definition.order.take_profit.atr_period) if definition.order.take_profit else None
        take_price = self._guard_price(price, definition.order.take_profit, take_atr, True, short=short)
        # Same sizing rule as the backtester (entry_decision.requested_entry_qty).
        qty = requested_entry_qty(definition, equity, price, stop_price)
        if budget_cap is not None and price > 0:
            qty = min(qty, max(0.0, budget_cap) / price)
        requested_qty = qty
        if qty <= 0:
            await self.log("warning", "risk", f"{symbol} 无法计算风险仓位" if config.mode == "risk_based"
                           else f"{symbol} 仓位数量无效")
            return

        try:
            asset = await asyncio.to_thread(self.alpaca.get_asset, symbol)
        except Exception:
            # Tradability is mandatory for every entry. Stop fan-out for this
            # cycle, but allow the next cycle to make one controlled retry.
            self._abort_new_orders_for_cycle = True
            raise
        if short:
            blocked = self._short_entry_block_reason(account, asset, positions, symbol)
            if blocked:
                await self.log('warning', 'risk', f'{strategy.name}/{symbol}: {blocked}')
                return
        qty = normalize_entry_qty(qty, definition, fractionable=self._fractionable(asset) and not short)
        desired_notional = qty * price
        decision_audit = {"requested_qty": requested_qty, "requested_notional": requested_qty * price,
                          "approved_qty": qty, "approved_notional": desired_notional, "price": price,
                          "equity": equity, "buying_power": as_float(account.get("buying_power")),
                          **({"budget_cap": budget_cap} if budget_cap is not None else {})}
        validation_reason = self._validation_entry_reason(strategy.id, definition, qty=qty, notional=desired_notional)
        if validation_reason:
            await self.log('warning', 'validation', f'{strategy.name}/{symbol}: {validation_reason}')
            return
        if qty <= 0:
            await self.log('warning', 'risk', f'{strategy.name}/{symbol}: 预算不足以购买符合保护单要求的整股')
            return
        with SessionLocal() as db:
            risk_settings = db.scalar(
                select(RiskSettings).where(RiskSettings.user_id == self.user_id)
            )
            state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
            max_age = max(risk_settings.stale_data_seconds, TIMEFRAME_SECONDS[definition.timeframe] * 3)
            bar_timestamp = frame.index[-1].to_pydatetime()
            if bar_timestamp.tzinfo is None:
                bar_timestamp = bar_timestamp.replace(tzinfo=timezone.utc)
            # Same rule as order revalidation and backtests: the previous
            # session's final completed bar is actionable at the next open.
            data_fresh = self._entry_intent_is_fresh(
                bar_timestamp, bar_timestamp, definition.timeframe, datetime.now(timezone.utc),
                max_age, self._frame_session_close(frame, bar_timestamp))
            decision = self.risk.check_entry(
                symbol=symbol,
                desired_notional=desired_notional,
                account=account,
                positions=positions,
                asset=asset,
                clock=clock,
                bar_timestamp=bar_timestamp,
                max_data_age_seconds=max_age,
                data_fresh=data_fresh,
                settings=risk_settings,
                state=state,
                strategy_max_symbol_pct=definition.risk.max_symbol_pct,
                strategy_max_positions=definition.risk.max_positions,
                open_orders=open_orders,
                reference_price=price,
            )
            db.commit()
        if not decision.allowed:
            await self.log("warning", "risk", f"{strategy.name}/{symbol}: {decision.reason}",
                           {"decision": {**decision_audit, "allowed": False, "reason": decision.reason,
                                         "approved_qty": 0, "approved_notional": 0},
                            "strategy_id": strategy.id, "symbol": symbol,
                            "bar_timestamp": frame.index[-1].isoformat()})
            if decision.halt_engine:
                await self.halt_new_risk(decision.reason, kind="circuit_breaker")
            return

        timestamp = frame.index[-1].to_pydatetime()
        action = "short" if short else "buy"
        client_id = self._client_order_id(strategy.id, symbol, timestamp, action)
        offset = definition.order.limit_offset_bps / 10_000
        limit_price = price * (1 + offset) if short else price * (1 - offset)
        signal = await self._persist_order_intent(
            strategy,
            symbol,
            timestamp,
            action,
            price,
            "；".join(result.labels) or ("做空条件成立" if short else "入场条件成立"),
            {
                "intent_version": 1,
                "strategy_version": strategy.version,
                "client_order_id": client_id,
                "side": "sell" if short else "buy",
                **({"direction": "short",
                    # Borrow and margin facts seen when the short was decided (audit trail).
                    "borrow": {"shortable": asset.get("shortable"), "easy_to_borrow": asset.get("easy_to_borrow"),
                               "marginable": asset.get("marginable"), "locate_fee": 0.0,
                               "account_multiplier": account.get("multiplier"),
                               "shorting_enabled": account.get("shorting_enabled")}} if short else {}),
                "qty": qty,
                "notional": desired_notional,
                "original_qty": qty,
                "original_notional": desired_notional,
                "decision": {**decision_audit, "allowed": True, "reason": ""},
                "order_type": definition.order.type,
                "time_in_force": definition.order.time_in_force,
                "limit_price": limit_price,
                "stop_price": stop_price,
                "take_price": take_price,
                "timeframe": definition.timeframe,
                "trailing_stop": (
                    definition.order.trailing_stop.model_dump()
                    if definition.order.trailing_stop is not None
                    else None
                ),
            },
        )
        if signal is None:
            return
        await self._submit_pending_signal(
            signal.id,
            open_orders,
            account=account,
            positions=positions,
            clock=clock,
            reference_bars={
                (definition.timeframe, symbol.upper()): (timestamp, price, frame)
            },
            recover_existing=False,
        )

    async def _create_exit_signal(
        self,
        strategy,
        definition,
        symbol,
        frame,
        result,
        owned_qty: float,
        open_orders: list[dict[str, Any]],
        positions: list[dict[str, Any]],
        *,
        action: str = "sell",
        timestamp: datetime | None = None,
        price: float | None = None,
    ) -> None:
        price = float(frame.iloc[-1]["close"]) if price is None else price
        timestamp = frame.index[-1].to_pydatetime() if timestamp is None else timestamp
        client_id = self._client_order_id(strategy.id, symbol, timestamp, action)
        extra: dict[str, Any] = {}
        if is_option_symbol(symbol):
            extra = {"instrument": "option", "underlying": underlying_of(symbol)}
        signal = await self._persist_order_intent(
            strategy,
            symbol,
            timestamp,
            action,
            price,
            "；".join(result.labels) or ("平空条件成立" if action == "cover" else "离场条件成立"),
            {
                **extra,
                "intent_version": 1,
                "strategy_version": strategy.version,
                "client_order_id": client_id,
                "side": ORDER_SIDE_FOR_ACTION[action],
                "qty": owned_qty,
                "notional": None,
                "order_type": "market",
                "time_in_force": "day",
                "cancel_strategy_orders": True,
                "timeframe": definition.timeframe,
            },
        )
        if signal is None:
            return
        await self._submit_pending_signal(
            signal.id,
            open_orders,
            positions=positions,
            recover_existing=False,
        )

    def _client_order_id(
        self,
        strategy_id: str,
        symbol: str,
        timestamp: datetime,
        action: str,
    ) -> str:
        material = (
            f"{self.user_id}:{strategy_id}:{symbol.upper()}:"
            f"{timestamp.isoformat()}:{action}"
        ).encode("utf-8")
        digest = hashlib.sha256(material).hexdigest()[:40]
        side = {"trail": "t", "sell": "s", "short": "x", "cover": "c"}.get(action, "b")
        return f"qp-{side}-{digest}"

    async def _persist_order_intent(
        self,
        strategy: Strategy,
        symbol: str,
        timestamp: datetime,
        action: str,
        price: float,
        reason: str,
        payload: dict[str, Any],
    ) -> Signal | None:
        """Atomically persist the signal and the complete replayable order intent.

        `pending_submission` is the durable outbox state.  If the process dies at
        any point after this commit, the same client order id and parameters are
        replayed.  Alpaca's client-order-id uniqueness turns that replay into a
        lookup of the already accepted order instead of a duplicate trade.
        """
        async with self._order_submission_lock:
            with SessionLocal() as db:
                state = db.scalar(
                    select(EngineState).where(EngineState.user_id == self.user_id)
                )
                current_strategy = db.scalar(
                    select(Strategy).where(
                        Strategy.id == strategy.id,
                        Strategy.owner_user_id == self.user_id,
                    )
                )
                if (
                    state is None
                    or state.status != "running"
                    or current_strategy is None
                    or not current_strategy.enabled
                    or current_strategy.version != strategy.version
                ):
                    return None
            return self._persist_order_intent_record(
                strategy,
                symbol,
                timestamp,
                action,
                price,
                reason,
                payload,
            )

    def _persist_order_intent_record(
        self,
        strategy: Strategy,
        symbol: str,
        timestamp: datetime,
        action: str,
        price: float,
        reason: str,
        payload: dict[str, Any],
    ) -> Signal | None:
        unique_key = (
            f"{self.user_id}:{strategy.id}:{symbol.upper()}:"
            f"{timestamp.isoformat()}:{action}"
        )
        with SessionLocal() as db:
            signal = Signal(
                user_id=self.user_id,
                unique_key=unique_key,
                strategy_id=strategy.id,
                symbol=symbol,
                bar_timestamp=timestamp,
                action=action,
                price=price,
                reason=reason,
                status="pending_submission",
                payload=payload,
            )
            db.add(signal)
            try:
                db.commit()
                db.refresh(signal)
                return signal
            except IntegrityError:
                db.rollback()
                existing = db.scalar(
                    select(Signal).where(Signal.unique_key == unique_key)
                )
                if existing is None:
                    return None
                if existing.status == "created":
                    # Upgrade a legacy signal left by a crash between the old
                    # signal insert and submit path when the same bar is retried.
                    existing.status = "pending_submission"
                    existing.payload = payload
                    db.commit()
                    db.refresh(existing)
                    return existing
                if existing.status == "pending_submission":
                    return existing
                return None

    async def _resume_pending_submissions(
        self,
        open_orders: list[dict[str, Any]],
        *,
        account: dict[str, Any] | None = None,
        positions: list[dict[str, Any]] | None = None,
        clock: dict[str, Any] | None = None,
        reference_bars: dict[
            tuple[str, str], tuple[datetime, float, pd.DataFrame]
        ] | None = None,
    ) -> None:
        signal_ids = self._pending_submission_ids()
        if not signal_ids:
            return
        connection = self._alpaca_connection_status()
        state = str(connection.get("state") or "unknown")
        if not self._snapshot_connection_ready(connection):
            await self._log_pending_connection_wait(len(signal_ids), state)
            return
        for signal_id in signal_ids:
            should_continue = await self._submit_pending_signal(
                signal_id,
                open_orders,
                account=account,
                positions=positions,
                clock=clock,
                reference_bars=reference_bars,
            )
            if not should_continue:
                break

    @staticmethod
    def _remove_pending_reservation(
        open_orders: list[dict[str, Any]], signal_id: str
    ) -> None:
        open_orders[:] = [
            order
            for order in open_orders
            if str(order.get("id", "")) != f"pending:{signal_id}"
        ]

    def _reserve_pending_buy(
        self,
        open_orders: list[dict[str, Any]],
        signal: Signal,
        status: str,
    ) -> None:
        self._remove_pending_reservation(open_orders, signal.id)
        payload = signal.payload or {}
        if signal.action not in ENTRY_ACTIONS:
            return
        open_orders.append(
            {
                "id": f"pending:{signal.id}",
                "client_order_id": payload.get("client_order_id"),
                "symbol": signal.symbol,
                "side": ORDER_SIDE_FOR_ACTION[signal.action],
                **({"_entry": True} if signal.action == "short" else {}),
                "qty": payload.get("qty"),
                "status": status,
                "_estimated_notional": payload.get("notional"),
            }
        )

    def _update_signal_state(
        self,
        signal_id: str,
        status: str,
        *,
        error: Exception | None = None,
        extra: dict[str, Any] | None = None,
    ) -> Signal | None:
        with SessionLocal() as db:
            signal = db.get(Signal, signal_id)
            if signal is None:
                return None
            payload = dict(signal.payload or {})
            if error is not None:
                payload["error"] = str(error)
                now = datetime.now(timezone.utc)
                payload["last_attempt_at"] = now.isoformat()
                attempts = int(payload.get("attempts") or 0) + 1
                payload["attempts"] = attempts
                if status in UNRESOLVED_ORDER_STATUSES:
                    delay = min(300, 15 * (2 ** min(attempts - 1, 4)))
                    payload["next_attempt_at"] = (
                        now + timedelta(seconds=delay)
                    ).isoformat()
            if status not in UNRESOLVED_ORDER_STATUSES:
                payload.pop("next_attempt_at", None)
            if extra:
                payload.update(extra)
            signal.status = status
            signal.payload = payload
            db.commit()
            db.refresh(signal)
            return signal

    def _save_submitted_order(
        self, signal_id: str, order: dict[str, Any]
    ) -> Signal:
        with SessionLocal() as db:
            signal = db.get(Signal, signal_id)
            if signal is None:
                raise RuntimeError("订单对应的策略信号不存在")
            payload = dict(signal.payload or {})
            client_order_id = str(
                order.get("client_order_id") or payload.get("client_order_id") or ""
            )
            order_id = str(order.get("id") or "")
            if not client_order_id or not order_id:
                raise RuntimeError("Alpaca 返回的订单标识不完整")
            record = db.scalar(
                select(OrderRecord).where(
                    OrderRecord.user_id == self.user_id,
                    (
                        (OrderRecord.id == order_id)
                        | (OrderRecord.client_order_id == client_order_id)
                    ),
                )
            )
            if record is None:
                record = OrderRecord(
                    user_id=self.user_id,
                    id=order_id,
                    client_order_id=client_order_id,
                    strategy_id=signal.strategy_id,
                    signal_id=signal.id,
                    symbol=signal.symbol,
                    side=ORDER_SIDE_FOR_ACTION.get(signal.action, signal.action),
                    order_type=str(order.get("type") or payload.get("order_type") or "market"),
                    qty=as_float(order.get("qty") or payload.get("qty")) or None,
                    notional=(
                        as_float(payload.get("notional")) or None
                        if signal.action in ENTRY_ACTIONS
                        else None
                    ),
                    status=str(order.get("status", "accepted")),
                    filled_qty=0.0,
                    raw=order,
                )
                db.add(record)
                db.flush()
            else:
                record.status = str(order.get("status", record.status))
                record.raw = order
            record.filled_avg_price = as_float(order.get("filled_avg_price")) or None
            self._apply_fill_delta(db, record, order)
            self._register_order_legs(db, record, order)
            remote_status = str(order.get("status", "accepted")).lower()
            signal.status = (
                "rejected" if remote_status in {"rejected", "expired"} else "submitted"
            )
            signal_payload = {
                **payload,
                "submitted_order_id": order_id,
                "submitted_at": datetime.now(timezone.utc).isoformat(),
            }
            signal_payload.pop("next_attempt_at", None)
            # A retried submit that finally succeeded is not an error; keep the earlier reason as history.
            if signal_payload.get("error"):
                signal_payload["last_retry_error"] = signal_payload.pop("error")
            signal.payload = signal_payload
            db.commit()
            db.refresh(signal)
            return signal

    def _persist_trailing_intent(
        self,
        signal_id: str,
        strategy_id: str,
        symbol: str,
        qty: float,
        mode: str,
        value: float,
    ) -> None:
        with SessionLocal() as db:
            signal = db.get(Signal, signal_id)
            if signal is None:
                return
            payload = dict(signal.payload or {})
            existing = payload.get("trailing_stop_intent") or {}
            if existing.get("status") in {
                "pending_submission",
                "pending_reconciliation",
                "submitted",
            }:
                return
            client_order_id = self._client_order_id(
                strategy_id,
                symbol,
                signal.bar_timestamp,
                "trail",
            )
            payload["trailing_stop_intent"] = {
                "status": "pending_submission",
                "client_order_id": client_order_id,
                "symbol": symbol,
                "qty": qty,
                "mode": mode,
                "value": value,
                "attempts": 0,
            }
            signal.payload = payload
            db.commit()

    def _pending_trailing_signal_ids(self) -> list[str]:
        now = datetime.now(timezone.utc)
        with SessionLocal() as db:
            signals = db.scalars(
                select(Signal).where(Signal.user_id == self.user_id)
            ).all()
        result: list[str] = []
        for signal in signals:
            intent = (signal.payload or {}).get("trailing_stop_intent") or {}
            if intent.get("status") not in {
                "pending_submission",
                "pending_reconciliation",
            }:
                continue
            next_attempt_at = self._payload_datetime(intent.get("next_attempt_at"))
            if next_attempt_at is None or next_attempt_at <= now:
                result.append(signal.id)
        return result

    def _update_trailing_intent(
        self,
        signal_id: str,
        status: str,
        *,
        error: Exception | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        with SessionLocal() as db:
            signal = db.get(Signal, signal_id)
            if signal is None:
                return None
            payload = dict(signal.payload or {})
            intent = dict(payload.get("trailing_stop_intent") or {})
            if not intent:
                return None
            intent["status"] = status
            if error is not None:
                now = datetime.now(timezone.utc)
                attempts = int(intent.get("attempts") or 0) + 1
                intent.update(
                    {
                        "error": str(error),
                        "attempts": attempts,
                        "last_attempt_at": now.isoformat(),
                        "next_attempt_at": (
                            now
                            + timedelta(
                                seconds=min(
                                    300, 15 * (2 ** min(attempts - 1, 4))
                                )
                            )
                        ).isoformat(),
                    }
                )
            if status not in {"pending_submission", "pending_reconciliation"}:
                intent.pop("next_attempt_at", None)
            if extra:
                intent.update(extra)
            payload["trailing_stop_intent"] = intent
            signal.payload = payload
            db.commit()
            return intent

    def _save_trailing_order(
        self, signal_id: str, order: dict[str, Any]
    ) -> None:
        with SessionLocal() as db:
            signal = db.get(Signal, signal_id)
            if signal is None:
                raise RuntimeError("移动止损对应的策略信号不存在")
            payload = dict(signal.payload or {})
            intent = dict(payload.get("trailing_stop_intent") or {})
            client_order_id = str(
                order.get("client_order_id") or intent.get("client_order_id") or ""
            )
            order_id = str(order.get("id") or "")
            if not client_order_id or not order_id:
                raise RuntimeError("Alpaca 返回的移动止损订单标识不完整")
            record = db.scalar(
                select(OrderRecord).where(
                    OrderRecord.user_id == self.user_id,
                    (
                        (OrderRecord.id == order_id)
                        | (OrderRecord.client_order_id == client_order_id)
                    ),
                )
            )
            if record is None:
                record = OrderRecord(
                    user_id=self.user_id,
                    id=order_id,
                    client_order_id=client_order_id,
                    strategy_id=signal.strategy_id,
                    signal_id=signal.id,
                    symbol=signal.symbol,
                    side="sell",
                    order_type="trailing_stop",
                    qty=as_float(order.get("qty") or intent.get("qty")) or None,
                    notional=None,
                    status=str(order.get("status", "accepted")),
                    filled_qty=0.0,
                    raw=order,
                )
                db.add(record)
                db.flush()
            else:
                record.status = str(order.get("status", record.status))
                record.raw = order
            record.filled_avg_price = as_float(order.get("filled_avg_price")) or None
            self._apply_fill_delta(db, record, order)
            intent.update(
                {
                    "status": "submitted",
                    "order_id": order_id,
                    "submitted_at": datetime.now(timezone.utc).isoformat(),
                }
            )
            intent.pop("next_attempt_at", None)
            payload["trailing_stop_intent"] = intent
            signal.payload = payload
            db.commit()

    async def _submit_pending_trailing_intent(
        self, signal_id: str, *, recover_existing: bool = True
    ) -> bool:
        with SessionLocal() as db:
            signal = db.get(Signal, signal_id)
            if signal is None:
                return True
            intent = dict(
                (signal.payload or {}).get("trailing_stop_intent") or {}
            )
        if intent.get("status") not in {
            "pending_submission",
            "pending_reconciliation",
        }:
            return True
        client_order_id = str(intent.get("client_order_id") or "")
        if not client_order_id:
            self._update_trailing_intent(
                signal_id,
                "rejected",
                error=RuntimeError("移动止损意图缺少客户端订单号"),
            )
            return True

        if recover_existing:
            try:
                existing = await asyncio.to_thread(
                    self.alpaca.get_order_by_client_id, client_order_id
                )
            except Exception as exc:
                self._update_trailing_intent(
                    signal_id, intent["status"], error=exc
                )
                return False
            if existing is not None:
                self._save_trailing_order(signal_id, existing)
                return True

        with SessionLocal() as db:
            state = db.scalar(
                select(EngineState).where(EngineState.user_id == self.user_id)
            )
        if state is None or state.status != "running":
            # Pausing the engine must be a hard no-new-POST boundary. We still
            # perform the lookup above so an order accepted before the pause is
            # never lost locally.
            return False

        owned_qty = self._owned_qty(signal.strategy_id, signal.symbol)
        qty = min(as_float(intent.get("qty")), owned_qty)
        if qty <= 0:
            self._update_trailing_intent(
                signal_id,
                "cancelled",
                extra={"resolution": "no_strategy_owned_position"},
            )
            return True
        try:
            async with self._order_submission_lock:
                with SessionLocal() as db:
                    current_state = db.scalar(
                        select(EngineState).where(
                            EngineState.user_id == self.user_id
                        )
                    )
                if current_state is None or current_state.status != "running":
                    return False
                await self._verify_long_only_sell_capacity(
                    signal.symbol,
                    qty,
                    client_order_id,
                )
                order = await asyncio.to_thread(
                    self.alpaca.submit_trailing_stop,
                    signal.symbol,
                    qty,
                    str(intent.get("mode") or "percent"),
                    as_float(intent.get("value")),
                    client_order_id,
                )
        except LongOnlyInvariantError as exc:
            self._update_trailing_intent(
                signal_id,
                "cancelled",
                extra={"resolution": "long_only_quarantine", "error": str(exc)},
            )
            await self.log("critical", "risk", f"{signal.symbol}: {exc}")
            return False
        except AlpacaAmbiguousOrderError as exc:
            self._update_trailing_intent(
                signal_id, "pending_reconciliation", error=exc
            )
            return False
        except AlpacaTransientError as exc:
            self._update_trailing_intent(
                signal_id, "pending_submission", error=exc
            )
            return False
        except Exception as exc:
            self._update_trailing_intent(signal_id, "rejected", error=exc)
            await self.log(
                "error", "order", f"{signal.symbol} 创建移动止损失败: {exc}"
            )
            return True
        self._save_trailing_order(signal_id, order)
        return True

    async def _resume_pending_trailing_intents(self) -> None:
        signal_ids = self._pending_trailing_signal_ids()
        if not signal_ids:
            return
        if not self._reconciliation_connection_ready(
            self._alpaca_connection_status()
        ):
            await self._log_pending_connection_wait(
                len(signal_ids),
                str(self._alpaca_connection_status().get("state") or "unknown"),
            )
            return
        for signal_id in signal_ids:
            if not await self._submit_pending_trailing_intent(signal_id):
                break

    async def _ensure_trailing_intents_for_filled_entries(self) -> None:
        with SessionLocal() as db:
            records = db.scalars(
                select(OrderRecord).where(
                    OrderRecord.user_id == self.user_id,
                    OrderRecord.side == "buy",
                    OrderRecord.filled_qty > 0,
                    OrderRecord.strategy_id.is_not(None),
                    OrderRecord.signal_id.is_not(None),
                )
            ).all()
        for record in records:
            status = str(record.status or "").lower()
            requested_qty = as_float(record.qty)
            fill_is_complete = (
                requested_qty > 0 and record.filled_qty + 1e-9 >= requested_qty
            )
            entry_is_terminal = status in {
                "filled",
                "canceled",
                "cancelled",
                "expired",
                "rejected",
            }
            if not fill_is_complete and not entry_is_terminal:
                # A still-open partial entry can receive more fills. Creating a
                # one-shot trailing stop now would leave the later fill delta
                # unprotected because Alpaca fixes the stop quantity at submit.
                continue
            with SessionLocal() as db:
                existing = db.scalar(
                    select(OrderRecord.id).where(
                        OrderRecord.user_id == self.user_id,
                        OrderRecord.signal_id == record.signal_id,
                        OrderRecord.order_type == "trailing_stop",
                    )
                )
                signal = db.get(Signal, record.signal_id)
            if existing is not None or signal is None:
                continue
            trailing = (signal.payload or {}).get("trailing_stop")
            if trailing is None:
                continue
            self._persist_trailing_intent(
                str(record.signal_id),
                str(record.strategy_id),
                record.symbol,
                record.filled_qty,
                str(trailing.get("mode") or "percent"),
                as_float(trailing.get("value")),
            )
        await self._resume_pending_trailing_intents()

    async def _revalidate_pending_entry(
        self,
        signal: Signal,
        strategy: Strategy,
        payload: dict[str, Any],
        open_orders: list[dict[str, Any]],
        account: dict[str, Any] | None,
        positions: list[dict[str, Any]] | None,
        clock: dict[str, Any] | None,
        reference_bars: dict[
            tuple[str, str], tuple[datetime, float, pd.DataFrame]
        ] | None,
    ) -> tuple[str, str, bool, dict[str, Any]]:
        if account is None or positions is None or clock is None:
            return "wait", "缺少最新账户风险快照，订单意图继续等待", False, {}
        if not bool(clock.get("is_open")):
            return "wait", "当前不在美股常规交易时段", False, {}
        try:
            definition = RuleDefinition.model_validate(strategy.definition)
        except Exception:
            return "reject", "策略定义已失效", False, {}
        intent_strategy_version = payload.get("strategy_version")
        if (
            intent_strategy_version is not None
            and int(intent_strategy_version) != strategy.version
        ):
            return "reject", "策略版本已变化，旧入场意图已安全取消", False, {}

        bar_timestamp = signal.bar_timestamp
        if bar_timestamp.tzinfo is None:
            bar_timestamp = bar_timestamp.replace(tzinfo=timezone.utc)
        else:
            bar_timestamp = bar_timestamp.astimezone(timezone.utc)
        now = datetime.now(timezone.utc)

        with SessionLocal() as db:
            risk_settings = db.scalar(
                select(RiskSettings).where(RiskSettings.user_id == self.user_id)
            )
            state = db.scalar(
                select(EngineState).where(EngineState.user_id == self.user_id)
            )
            if risk_settings is None or state is None:
                return "reject", "风险设置或引擎状态不存在", False, {}
            timeframe = str(payload.get("timeframe") or definition.timeframe)
            max_age = max(
                risk_settings.stale_data_seconds,
                TIMEFRAME_SECONDS[timeframe] * 3,
            )
            latest_reference = (reference_bars or {}).get(
                (timeframe, signal.symbol.upper())
            )
            if latest_reference is None:
                return "wait", "缺少最新已完成K线，无法确认信号有效期", False, {}
            latest_bar_timestamp = latest_reference[0]
            latest_frame = latest_reference[2]
            if latest_bar_timestamp.tzinfo is None:
                latest_bar_timestamp = latest_bar_timestamp.replace(
                    tzinfo=timezone.utc
                )
            if not self._entry_intent_is_fresh(
                bar_timestamp,
                latest_bar_timestamp.astimezone(timezone.utc),
                timeframe,
                now,
                max_age,
                self._frame_session_close(latest_frame, bar_timestamp),
            ):
                return "reject", "入场信号对应K线或交易时段已过期", False, {}

        try:
            quotes = await asyncio.to_thread(
                self.alpaca.get_latest_quotes, [signal.symbol]
            )
        except Exception:
            self._abort_new_orders_for_cycle = True
            return "wait", "最新报价暂不可用，订单意图继续等待", False, {}
        quote = quotes.get(signal.symbol) or quotes.get(signal.symbol.upper()) or {}
        quote_timestamp = self._payload_datetime(
            quote.get("timestamp") or quote.get("t")
        )
        if quote_timestamp is None:
            return "wait", "最新报价缺少时间戳，订单意图继续等待", False, {}
        quote_checked_at = datetime.now(timezone.utc)
        if (
            (quote_checked_at - quote_timestamp).total_seconds() < -2
            or (quote_checked_at - quote_timestamp).total_seconds()
            > risk_settings.stale_data_seconds
        ):
            return "wait", "最新报价已过期，订单意图继续等待", False, {}

        short = signal.action == "short"
        if short and not definition.is_short:
            return "reject", "策略已不再是做空策略，旧做空意图已取消", False, {}
        if not short and definition.is_short:
            return "reject", "策略已改为做空，旧买入意图已取消", False, {}
        order_type = str(payload.get("order_type") or "market")
        if order_type == "limit":
            reference_price = as_float(payload.get("limit_price"))
        elif short:
            # A short sale fills at the bid.
            reference_price = as_float(quote.get("bid_price") or quote.get("bp"))
            if reference_price <= 0:
                return "wait", "最新买价无效，做空意图继续等待", False, {}
        else:
            reference_price = as_float(
                quote.get("ask_price") or quote.get("ap")
            )
            if reference_price <= 0:
                return "wait", "最新卖价无效，订单意图继续等待", False, {}

        stop_guard = definition.order.stop_loss
        take_guard = definition.order.take_profit
        stop_atr = (
            latest_atr(latest_frame, stop_guard.atr_period)
            if stop_guard is not None and stop_guard.mode == "atr"
            else None
        )
        take_atr = (
            latest_atr(latest_frame, take_guard.atr_period)
            if take_guard is not None and take_guard.mode == "atr"
            else None
        )
        stop_price = self._guard_price(
            reference_price, stop_guard, stop_atr, False, short=short
        )
        take_price = self._guard_price(
            reference_price, take_guard, take_atr, True, short=short
        )
        if (stop_guard is not None and stop_price is None) or (
            take_guard is not None and take_price is None
        ):
            return "wait", "保护价所需ATR数据不足，订单意图继续等待", False, {}

        equity = as_float(account.get("equity"))
        config = definition.position
        qty = requested_entry_qty(definition, equity, reference_price, stop_price)
        if config.mode == "risk_based" and qty <= 0:
            return "reject", "开盘价变化后无法安全计算风险仓位", False, {}
        original_qty = as_float(payload.get("original_qty") or payload.get("qty"))
        original_notional = as_float(
            payload.get("original_notional") or payload.get("notional")
        )
        if original_qty > 0:
            qty = min(qty, original_qty)
        # A fixed-quantity instruction caps shares, not the old quote's estimated
        # notional. Recheck the new notional against risk limits below instead of
        # turning a one-share protected entry into zero shares after a price tick.
        if original_notional > 0 and config.mode != 'fixed_qty':
            qty = min(qty, original_notional / reference_price)
        desired_notional = qty * reference_price
        if qty <= 0 or desired_notional <= 0:
            return "reject", "待提交订单仓位无效", False, {}

        try:
            asset = await asyncio.to_thread(self.alpaca.get_asset, signal.symbol)
        except Exception:
            self._abort_new_orders_for_cycle = True
            return "wait", "证券可交易状态暂不可用，订单意图继续等待", False, {}
        if short:
            blocked = self._short_entry_block_reason(account, asset, positions, signal.symbol)
            if blocked:
                return "reject", blocked, False, {}
        elif self._position_qty(positions, signal.symbol) < -1e-6:
            return "reject", "该标的存在空头持仓，不能同时买入做多", False, {}
        qty = normalize_entry_qty(qty, definition, fractionable=self._fractionable(asset) and not short)
        desired_notional = qty * reference_price
        if qty <= 0:
            return 'reject', '预算不足以做空符合保护单要求的整股' if short else '预算不足以购买符合保护单要求的整股', False, {}
        validation_reason = self._validation_entry_reason(strategy.id, definition, signal_id=signal.id,
            qty=qty, notional=desired_notional)
        if validation_reason:
            return 'reject', validation_reason, False, {}
        own_client_id = str(payload.get("client_order_id") or "")
        risk_open_orders = [
            order
            for order in open_orders
            if str(order.get("client_order_id") or "") != own_client_id
            and str(order.get("id") or "") != f"pending:{signal.id}"
        ]
        with SessionLocal() as db:
            risk_settings = db.scalar(
                select(RiskSettings).where(RiskSettings.user_id == self.user_id)
            )
            state = db.scalar(
                select(EngineState).where(EngineState.user_id == self.user_id)
            )
            decision = self.risk.check_entry(
                symbol=signal.symbol,
                desired_notional=desired_notional,
                account=account,
                positions=positions,
                asset=asset,
                clock=clock,
                # The rule signal remains tied to its completed bar for audit;
                # execution freshness is proven by the timestamped live quote.
                bar_timestamp=quote_timestamp,
                max_data_age_seconds=max_age,
                settings=risk_settings,
                state=state,
                strategy_max_symbol_pct=definition.risk.max_symbol_pct,
                strategy_max_positions=definition.risk.max_positions,
                open_orders=risk_open_orders,
                reference_price=reference_price,
            )
            db.commit()
        return (
            "allow" if decision.allowed else "reject",
            decision.reason,
            decision.halt_engine,
            {
                "qty": qty,
                "notional": desired_notional,
                "risk_reference_price": reference_price,
                "stop_price": stop_price,
                "take_price": take_price,
                "risk_settings_snapshot": self._risk_settings_snapshot(
                    risk_settings
                ),
            },
        )

    # ----- options ------------------------------------------------------
    @staticmethod
    def _option_quote(quotes: dict[str, Any], symbol: str) -> tuple[float, float, datetime | None]:
        quote = quotes.get(symbol) or quotes.get(symbol.upper()) or {}
        bid = as_float(quote.get("bid_price") or quote.get("bp"))
        ask = as_float(quote.get("ask_price") or quote.get("ap"))
        return bid, ask, TradingEngine._payload_datetime(quote.get("timestamp") or quote.get("t"))

    @staticmethod
    def _option_contracts_for_budget(definition: RuleDefinition, equity: float, premium: float) -> int:
        cost = premium * 100
        if cost <= 0:
            return 0
        config = definition.position
        if config.mode == "fixed_qty":
            return int(math.floor(config.value))
        budget = config.value if config.mode == "fixed_notional" else equity * config.value / 100
        return int(math.floor(budget / cost + 1e-9))

    async def _create_option_entry_signal(
        self, strategy: Strategy, definition: RuleDefinition, underlying: str, frame: pd.DataFrame,
        result: RuleResult, snapshot: "EvaluationSnapshot",
    ) -> None:
        """Choose one listed contract for the underlying signal and persist a buy-to-open intent."""
        config = definition.option
        price = float(frame.iloc[-1]["close"])
        today = datetime.now(ET).date()
        strike_room = max(0.25, config.strike_offset_pct / 100 + 0.15)
        try:
            contracts = await asyncio.to_thread(
                self.alpaca.get_option_contracts, underlying, right=config.right,
                expiration_gte=today + timedelta(days=config.min_dte),
                expiration_lte=today + timedelta(days=config.max_dte),
                strike_gte=price * (1 - strike_room), strike_lte=price * (1 + strike_room))
        except Exception:
            self._abort_new_orders_for_cycle = True
            raise
        contract = choose_contract(contracts, price, config, today)
        if contract is None:
            await self.log("warning", "strategy",
                           f"{strategy.name}/{underlying}: 没有符合到期日和行权价条件的{'看涨' if config.right == 'call' else '看跌'}期权合约")
            return
        symbol = str(contract["symbol"]).upper()
        try:
            quotes = await asyncio.to_thread(self.alpaca.get_option_quotes, [symbol])
        except Exception:
            self._abort_new_orders_for_cycle = True
            raise
        bid, ask, _quote_time = self._option_quote(quotes, symbol)
        if ask <= 0:
            await self.log("warning", "strategy", f"{strategy.name}/{symbol}: 期权暂无有效卖价，未创建买单")
            return
        qty = self._option_contracts_for_budget(definition, as_float(snapshot.account.get("equity")), ask)
        if qty < 1:
            await self.log("warning", "risk", f"{strategy.name}/{symbol}: 预算不足以买入 1 张期权（每张约 ${ask * 100:,.2f}）")
            return
        validation_reason = self._validation_entry_reason(strategy.id, definition, qty=qty, notional=qty * ask * 100)
        if validation_reason:
            await self.log('warning', 'validation', f'{strategy.name}/{symbol}: {validation_reason}')
            return
        timestamp = frame.index[-1].to_pydatetime()
        client_id = self._client_order_id(strategy.id, symbol, timestamp, "buy")
        notional = qty * ask * 100
        signal = await self._persist_order_intent(
            strategy, symbol, timestamp, "buy", ask,
            "；".join(result.labels) or "入场条件成立",
            {
                "intent_version": 1,
                "strategy_version": strategy.version,
                "client_order_id": client_id,
                "side": "buy",
                "instrument": "option",
                "underlying": underlying.upper(),
                "underlying_price": price,
                "contract": {key: contract.get(key) for key in (
                    "symbol", "expiration_date", "strike_price", "type", "open_interest", "status", "tradable")},
                "qty": qty,
                "notional": notional,
                "original_qty": qty,
                "original_notional": notional,
                "order_type": definition.order.type,
                "time_in_force": "day",
                "limit_price": round_option_price(ask * (1 + definition.order.limit_offset_bps / 10_000), "buy"),
                "stop_price": None,
                "take_price": None,
                "timeframe": definition.timeframe,
                "trailing_stop": None,
            },
        )
        if signal is None:
            return
        await self._submit_pending_signal(
            signal.id, snapshot.open_orders, account=snapshot.account, positions=snapshot.positions,
            clock=snapshot.clock,
            reference_bars={(definition.timeframe, underlying.upper()): (timestamp, price, frame)},
            recover_existing=False,
        )

    async def _revalidate_option_entry(
        self, signal: Signal, strategy: Strategy, payload: dict[str, Any], open_orders: list[dict[str, Any]],
        account: dict[str, Any] | None, positions: list[dict[str, Any]] | None, clock: dict[str, Any] | None,
        reference_bars: dict[tuple[str, str], tuple[datetime, float, pd.DataFrame]] | None,
    ) -> tuple[str, str, bool, dict[str, Any]]:
        """Option counterpart of _revalidate_pending_entry: fresh signal, live quote, budget and risk."""
        if account is None or positions is None or clock is None:
            return "wait", "缺少最新账户风险快照，订单意图继续等待", False, {}
        if not bool(clock.get("is_open")):
            return "wait", "当前不在美股常规交易时段", False, {}
        try:
            definition = RuleDefinition.model_validate(strategy.definition)
        except Exception:
            return "reject", "策略定义已失效", False, {}
        if not definition.is_option:
            return "reject", "策略已不再交易期权，旧期权意图已取消", False, {}
        if payload.get("strategy_version") is not None and int(payload["strategy_version"]) != strategy.version:
            return "reject", "策略版本已变化，旧入场意图已安全取消", False, {}
        unsupported = self._supports(definition)
        if unsupported:
            return "reject", unsupported, False, {}
        parsed = parse_option_symbol(signal.symbol)
        if parsed is None:
            return "reject", "期权合约代码无效", False, {}
        now = datetime.now(timezone.utc)
        if days_to_expiry(parsed.expiration, now.astimezone(ET)) <= definition.option.close_dte:
            return "reject", "合约已临近到期，不再开仓", False, {}
        bar_timestamp = signal.bar_timestamp
        bar_timestamp = (bar_timestamp.replace(tzinfo=timezone.utc) if bar_timestamp.tzinfo is None
                         else bar_timestamp.astimezone(timezone.utc))
        with SessionLocal() as db:
            risk_settings = db.scalar(select(RiskSettings).where(RiskSettings.user_id == self.user_id))
            state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
        if risk_settings is None or state is None:
            return "reject", "风险设置或引擎状态不存在", False, {}
        timeframe = str(payload.get("timeframe") or definition.timeframe)
        max_age = max(risk_settings.stale_data_seconds, TIMEFRAME_SECONDS[timeframe] * 3)
        latest_reference = (reference_bars or {}).get((timeframe, str(payload.get("underlying") or parsed.root).upper()))
        if latest_reference is None:
            return "wait", "缺少标的最新已完成K线，无法确认信号有效期", False, {}
        latest_bar_timestamp = latest_reference[0]
        if latest_bar_timestamp.tzinfo is None:
            latest_bar_timestamp = latest_bar_timestamp.replace(tzinfo=timezone.utc)
        if not self._entry_intent_is_fresh(bar_timestamp, latest_bar_timestamp.astimezone(timezone.utc), timeframe,
                                           now, max_age, self._frame_session_close(latest_reference[2], bar_timestamp)):
            return "reject", "入场信号对应K线或交易时段已过期", False, {}
        try:
            quotes = await asyncio.to_thread(self.alpaca.get_option_quotes, [signal.symbol])
        except Exception:
            self._abort_new_orders_for_cycle = True
            return "wait", "期权报价暂不可用，订单意图继续等待", False, {}
        bid, ask, quote_time = self._option_quote(quotes, signal.symbol)
        if quote_time is None:
            return "wait", "期权报价缺少时间戳，订单意图继续等待", False, {}
        age = (datetime.now(timezone.utc) - quote_time).total_seconds()
        if age < -2 or age > risk_settings.stale_data_seconds:
            return "wait", "期权报价已过期，订单意图继续等待", False, {}
        if ask <= 0 or bid <= 0:
            return "wait", "期权买卖价无效，订单意图继续等待", False, {}
        spread_pct = (ask - bid) / ((ask + bid) / 2) * 100
        if spread_pct > definition.option.max_spread_pct:
            return "reject", f"期权买卖价差 {spread_pct:.1f}% 超过上限 {definition.option.max_spread_pct:.1f}%", False, {}
        order_type = str(payload.get("order_type") or "market")
        limit_price = round_option_price(ask * (1 + definition.order.limit_offset_bps / 10_000), "buy")
        premium = limit_price if order_type == "limit" else ask
        qty = self._option_contracts_for_budget(definition, as_float(account.get("equity")), premium)
        original_qty = as_float(payload.get("original_qty") or payload.get("qty"))
        if original_qty > 0:
            qty = min(qty, int(original_qty))
        if qty < 1:
            return "reject", "预算不足以买入 1 张期权", False, {}
        desired_notional = qty * premium * 100
        validation_reason = self._validation_entry_reason(strategy.id, definition, signal_id=signal.id,
                                                          qty=qty, notional=desired_notional)
        if validation_reason:
            return "reject", validation_reason, False, {}
        try:
            contract = await asyncio.to_thread(self.alpaca.get_option_contract, signal.symbol)
        except Exception:
            self._abort_new_orders_for_cycle = True
            return "wait", "期权合约状态暂不可用，订单意图继续等待", False, {}
        asset = {"tradable": contract.get("tradable", False), "status": contract.get("status", "inactive"),
                 "fractionable": False}
        own_client_id = str(payload.get("client_order_id") or "")
        risk_open_orders = [order for order in open_orders
                            if str(order.get("client_order_id") or "") != own_client_id
                            and str(order.get("id") or "") != f"pending:{signal.id}"]
        with SessionLocal() as db:
            risk_settings = db.scalar(select(RiskSettings).where(RiskSettings.user_id == self.user_id))
            state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
            decision = self.risk.check_entry(
                symbol=signal.symbol, desired_notional=desired_notional, account=account, positions=positions,
                asset=asset, clock=clock, bar_timestamp=quote_time, max_data_age_seconds=max_age,
                settings=risk_settings, state=state, strategy_max_symbol_pct=definition.risk.max_symbol_pct,
                strategy_max_positions=definition.risk.max_positions, open_orders=risk_open_orders,
                reference_price=premium * 100,
            )
            db.commit()
        return (
            "allow" if decision.allowed else "reject", decision.reason, decision.halt_engine,
            {"qty": qty, "notional": desired_notional, "risk_reference_price": premium, "limit_price": limit_price,
             "option_bid": bid, "option_ask": ask,
             "risk_settings_snapshot": self._risk_settings_snapshot(risk_settings)},
        )

    async def _settle_expired_options(self) -> list[str]:
        """Close the ledger for contracts that expired while still owned.

        After expiration Alpaca removes the position (worthless expiry) or
        replaces it with shares (exercise/assignment). Without this step the
        audit would read "owned > actual" and quarantine a normal expiry. Only
        contracts past their expiration close with no broker position settle.
        """
        now_et = datetime.now(ET)
        with SessionLocal() as db:
            rows = [row for row in db.scalars(select(StrategyPosition).where(
                StrategyPosition.user_id == self.user_id, StrategyPosition.qty > 0)).all()
                if (parsed := parse_option_symbol(row.symbol)) is not None
                and (parsed.expiration < now_et.date() or (parsed.expiration == now_et.date() and now_et.hour >= 16))]
        if not rows:
            return []
        positions = await self._fresh_positions()
        expired = [row for row in rows if abs(self._position_qty(positions, row.symbol)) <= 1e-9]
        if not expired:
            return []
        activities: dict[str, dict[str, Any]] = {}
        reader = getattr(self.alpaca, "get_option_activities", None)
        if reader is not None:
            earliest = min(parse_option_symbol(row.symbol).expiration for row in expired) - timedelta(days=1)
            try:
                for item in await asyncio.to_thread(reader, earliest):
                    activities[str(item.get("symbol") or "").upper()] = item
            except Exception as exc:
                logger.warning("Option activities unavailable: %s", exc)
        intrinsic: dict[str, float] = {}
        for held in expired:
            parsed = parse_option_symbol(held.symbol)
            kind = str((activities.get(held.symbol.upper()) or {}).get("activity_type") or "").upper().split(".")[-1]
            if kind not in {"OPEXC", "OPASN"}:
                continue
            try:
                frames = await asyncio.to_thread(self.alpaca.recent_bars, [parsed.root], "1Day", 15)
                frame = frames.get(parsed.root)
                closes = frame[frame.index.tz_convert(ET).date == parsed.expiration]["close"] if frame is not None else []
                if len(closes):
                    spot = float(closes.iloc[-1])
                    intrinsic[held.symbol] = max(0.0, spot - parsed.strike if parsed.right == "call" else parsed.strike - spot)
            except Exception as exc:
                logger.warning("Expiry close for %s unavailable: %s", held.symbol, exc)
        settled: list[str] = []
        with SessionLocal() as db:
            for held in expired:
                row = db.get(StrategyPosition, held.id)
                parsed = parse_option_symbol(row.symbol)
                activity = activities.get(row.symbol.upper()) or {}
                kind = str(activity.get("activity_type") or "OPEXP").upper().split(".")[-1]
                exercised = kind in {"OPEXC", "OPASN"}
                record_id = f"expiry-{row.strategy_id[:12]}-{row.symbol}"
                if db.get(OrderRecord, record_id) is None:
                    db.add(OrderRecord(
                        id=record_id, user_id=self.user_id, client_order_id=record_id, strategy_id=row.strategy_id,
                        signal_id=None, symbol=row.symbol, side="sell",
                        order_type="option_exercise" if exercised else "option_expiration",
                        qty=row.qty, notional=None, status="filled", filled_qty=row.qty,
                        # Worthless expiry closes at 0. Exercise/assignment closes at intrinsic value
                        # from the expiration-day close; the shares it creates are not strategy-owned.
                        filled_avg_price=intrinsic.get(row.symbol, 0.0) if exercised else 0.0,
                        raw={"filled_at": datetime.combine(parsed.expiration, datetime_time(16, 0), tzinfo=ET).isoformat(),
                             "activity": activity, "settlement": "exercise" if exercised else "worthless",
                             "settlement_price_source": ("expiration_close_intrinsic" if row.symbol in intrinsic
                                                         else "unavailable") if exercised else "worthless"}))
                row.qty = 0.0
                settled.append(row.symbol)
                db.add(EventLog(user_id=self.user_id, level="warning", category="order",
                                message=(f"{row.symbol} 到期被行权/指派，已结束策略期权归属；生成的{parsed.root}持仓需人工确认"
                                         if exercised else f"{row.symbol} 到期作废（价外），已结束策略期权归属"),
                                details={"activity": activity, "qty": held.qty}))
            db.commit()
        return settled

    async def _manage_option_positions(self, items: list[PreparedStrategy], snapshot: "EvaluationSnapshot") -> None:
        """Premium stop/take-profit and pre-expiry exits for strategy-owned contracts."""
        now = datetime.now(timezone.utc)
        today = now.astimezone(ET).date()
        held: list[tuple[PreparedStrategy, str, float]] = []
        for item in items:
            if self._supports(item.definition):
                continue
            with SessionLocal() as db:
                rows = db.scalars(select(StrategyPosition).where(
                    StrategyPosition.user_id == self.user_id,
                    StrategyPosition.strategy_id == item.strategy.id,
                    StrategyPosition.qty > 0,
                )).all()
            for row in rows:
                symbol = row.symbol.upper()
                if not is_option_symbol(symbol):
                    continue
                qty = min(row.qty, as_float(snapshot.position_map.get(symbol, {}).get("qty")))
                if qty > 0 and not self._has_pending_reconciliation(item.strategy.id, symbol):
                    held.append((item, symbol, qty))
        if not held:
            return
        try:
            quotes = await asyncio.to_thread(self.alpaca.get_option_quotes, sorted({symbol for _i, symbol, _q in held}))
        except Exception as exc:
            quotes = {}
            await self._log_throttled(held[0][0].strategy, "options", f"期权持仓报价读取失败，止损止盈暂缓检查：{exc}")
        with SessionLocal() as db:
            risk_settings = db.scalar(select(RiskSettings).where(RiskSettings.user_id == self.user_id))
        stale_seconds = getattr(risk_settings, "stale_data_seconds", None) or 300
        minute = now.replace(second=0, microsecond=0)
        for item, symbol, qty in held:
            if self._abort_new_orders_for_cycle:
                return
            config = item.definition.option
            parsed = parse_option_symbol(symbol)
            dte = days_to_expiry(parsed.expiration, today)
            reason = ""
            bid, _ask, quote_time = self._option_quote(quotes, symbol)
            entry = as_float(snapshot.position_map.get(symbol, {}).get("avg_entry_price"))
            # A stale quote must never trigger a premium stop or take-profit.
            quote_fresh = quote_time is not None and -2 <= (now - quote_time).total_seconds() <= stale_seconds
            if dte <= config.close_dte:
                reason = f"距到期还有 {dte} 天，按规则平仓"
            elif quote_fresh and entry > 0 and bid > 0:
                change = (bid / entry - 1) * 100
                if config.stop_loss_pct and change <= -config.stop_loss_pct:
                    reason = f"权利金下跌 {abs(change):.1f}%，触发止损"
                elif config.take_profit_pct and change >= config.take_profit_pct:
                    reason = f"权利金上涨 {change:.1f}%，触发止盈"
            if not reason:
                continue
            frame = pd.DataFrame({"close": [bid or entry]}, index=pd.DatetimeIndex([minute]))
            await self._create_exit_signal(item.strategy, item.definition, symbol, frame, RuleResult(True, minute, [reason]),
                                           qty, snapshot.open_orders, snapshot.positions,
                                           timestamp=minute, price=bid or entry)

    @staticmethod
    def _frame_session_close(
        frame: pd.DataFrame, timestamp: datetime
    ) -> datetime | None:
        session_date = timestamp.astimezone(ET).date()
        raw = (frame.attrs.get("session_closes", {}) or {}).get(
            session_date.isoformat()
        )
        if not raw:
            return None
        parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=ET)
        return parsed.astimezone(ET)

    @staticmethod
    def _entry_intent_is_fresh(
        bar_timestamp: datetime,
        latest_bar_timestamp: datetime,
        timeframe: str,
        now: datetime,
        max_age_seconds: int,
        session_close_at: datetime | None = None,
    ) -> bool:
        if latest_bar_timestamp != bar_timestamp:
            return False
        bar_et = bar_timestamp.astimezone(ET)
        now_et = now.astimezone(ET)
        if bar_et.date() == now_et.date():
            return (now - bar_timestamp).total_seconds() <= max_age_seconds
        if now_et.date() < bar_et.date():
            return False
        if not (
            (now_et.hour, now_et.minute) >= (9, 30)
            and (now_et.hour, now_et.minute) < (10, 0)
        ):
            return False
        if timeframe == "1Day":
            return True
        bar_end = bar_et + timedelta(seconds=TIMEFRAME_SECONDS[timeframe])
        session_close_at = session_close_at or datetime.combine(
            bar_et.date(), datetime_time(16, 0), tzinfo=ET
        )
        # The final regular-session bar can only be acted on at the next open.
        # Exact latest-bar equality handles weekends/holidays without guessing a
        # calendar gap, and rejects once any newer completed session bar exists.
        return bar_end >= session_close_at

    def _revalidated_exit_qty(
        self,
        signal: Signal,
        positions: list[dict[str, Any]] | None,
    ) -> float:
        if positions is None:
            return 0.0
        account_qty = as_float(
            next(
                (
                    position.get("qty")
                    for position in positions
                    if str(position.get("symbol", "")).upper() == signal.symbol.upper()
                ),
                0,
            )
        )
        if signal.action == "cover":
            return min(self._owned_short_qty(signal.strategy_id, signal.symbol), max(0.0, -account_qty))
        return min(self._owned_qty(signal.strategy_id, signal.symbol), account_qty)

    def _short_entry_block_reason(self, account: dict[str, Any], asset: dict[str, Any],
                                  positions: list[dict[str, Any]] | None, symbol: str) -> str:
        """Non-quarantine reasons a short sale must not be opened."""
        if account.get("shorting_enabled") is False:
            return "券商账户未开通做空（账户净值需至少 2,000 美元）"
        if not asset.get("shortable", False):
            return f"{symbol} 当前不可做空"
        if not asset.get("easy_to_borrow", False):
            return f"{symbol} 不是易借券（ETB）股票，暂不支持做空"
        if positions is not None and self._position_qty(positions, symbol) > 1e-6:
            return f"{symbol} 账户持有多头，不能同时做空"
        with SessionLocal() as db:
            long_owned = db.scalar(select(StrategyPosition.id).where(
                StrategyPosition.user_id == self.user_id,
                StrategyPosition.symbol == symbol.upper(),
                StrategyPosition.qty > 0,
            ))
        if long_owned is not None:
            return f"{symbol} 有策略持有多头，不能同时做空"
        return ""

    async def _submit_pending_signal(
        self,
        signal_id: str,
        open_orders: list[dict[str, Any]],
        *,
        account: dict[str, Any] | None = None,
        positions: list[dict[str, Any]] | None = None,
        clock: dict[str, Any] | None = None,
        reference_bars: dict[
            tuple[str, str], tuple[datetime, float, pd.DataFrame]
        ] | None = None,
        recover_existing: bool = True,
    ) -> bool:
        with SessionLocal() as db:
            signal = db.get(Signal, signal_id)
            if signal is None or signal.status != "pending_submission":
                return True
            payload = dict(signal.payload or {})
            strategy = db.get(Strategy, signal.strategy_id)
            state = db.scalar(
                select(EngineState).where(EngineState.user_id == self.user_id)
            )

        client_order_id = str(payload.get("client_order_id") or "")
        if not client_order_id:
            self._update_signal_state(
                signal.id,
                "rejected",
                error=RuntimeError("持久化订单意图缺少客户端订单号"),
            )
            self._remove_pending_reservation(open_orders, signal.id)
            return True

        if recover_existing:
            lookup = getattr(self.alpaca, "get_order_by_client_order_id", None)
            if lookup is None:
                lookup = getattr(self.alpaca, "get_order_by_client_id", None)
            if lookup is not None:
                try:
                    existing_order = await asyncio.to_thread(
                        lookup, client_order_id
                    )
                except Exception as exc:
                    saved = self._update_signal_state(
                        signal.id, "pending_submission", error=exc
                    )
                    if saved is not None:
                        self._reserve_pending_buy(
                            open_orders, saved, "pending_submission"
                        )
                    await self.log(
                        "warning",
                        "order",
                        f"{signal.symbol} 待提交订单查询失败，将在退避后重试",
                        {"client_order_id": client_order_id},
                    )
                    return False
                if existing_order is not None:
                    saved = self._save_submitted_order(signal.id, existing_order)
                    self._remove_pending_reservation(open_orders, signal.id)
                    if saved.action in ENTRY_ACTIONS:
                        open_orders.append(
                            {
                                **existing_order,
                                "_estimated_notional": saved.payload.get("notional"),
                            }
                        )
                    await self.log(
                        "info",
                        "order",
                        f"{signal.symbol} 待提交订单已按客户端订单号恢复",
                        {"client_order_id": client_order_id},
                    )
                    return True

        # Recovery must precede local pause/disable checks: the POST may already
        # have succeeded before the process stopped.  Pausing blocks only a new
        # POST; it must never discard tracking of an existing Paper order.
        if state is None or state.status != "running":
            return False
        if strategy is None or not strategy.enabled:
            self._update_signal_state(
                signal.id,
                "cancelled",
                extra={"resolution": "strategy_disabled_before_submission"},
            )
            self._remove_pending_reservation(open_orders, signal.id)
            await self.log(
                "warning",
                "order",
                f"{signal.symbol} 待提交订单已取消：策略已停用",
            )
            return True
        strategy_name = strategy.name

        if signal.action in ENTRY_ACTIONS:
            revalidate = (self._revalidate_option_entry if payload.get("instrument") == "option"
                          else self._revalidate_pending_entry)
            (
                disposition,
                reason,
                halt_engine,
                intent_updates,
            ) = await revalidate(
                signal,
                strategy,
                payload,
                open_orders,
                account,
                positions,
                clock,
                reference_bars,
            )
            if disposition == "wait":
                saved = self._update_signal_state(
                    signal.id,
                    "pending_submission",
                    error=RuntimeError(reason),
                )
                if saved is not None:
                    self._reserve_pending_buy(
                        open_orders, saved, "pending_submission"
                    )
                await self.log(
                    "warning",
                    "order",
                    f"{strategy.name}/{signal.symbol}: {reason}",
                )
                return False
            if disposition != "allow":
                self._update_signal_state(
                    signal.id,
                    "rejected",
                    extra={"resolution": "pre_submit_revalidation", "error": reason},
                )
                self._remove_pending_reservation(open_orders, signal.id)
                await self.log(
                    "warning",
                    "risk",
                    f"{strategy.name}/{signal.symbol}: 待提交订单已取消：{reason}",
                )
                if halt_engine:
                    await self.halt_new_risk(reason, kind="circuit_breaker")
                return True
            payload.update(intent_updates)
            signal = self._update_signal_state(
                signal.id,
                "pending_submission",
                extra=intent_updates,
            ) or signal
        else:
            exit_qty = self._revalidated_exit_qty(signal, positions)
            if exit_qty <= 0:
                self._update_signal_state(
                    signal.id,
                    "cancelled",
                    extra={"resolution": "no_strategy_owned_position"},
                )
                self._remove_pending_reservation(open_orders, signal.id)
                await self.log(
                    "warning",
                    "order",
                    f"{signal.symbol} 待平仓订单已取消：策略已无可平仓持仓",
                )
                return True
            payload["qty"] = exit_qty
            signal = self._update_signal_state(
                signal.id, "pending_submission", extra={"qty": exit_qty}
            ) or signal

        if signal.action in ("sell", "cover") and payload.get("cancel_strategy_orders", True):
            try:
                await self._cancel_strategy_symbol_orders(
                    signal.strategy_id, signal.symbol, open_orders
                )
            except StrategyOrderCancellationError as exc:
                saved = self._update_signal_state(
                    signal.id,
                    "pending_submission",
                    error=exc,
                    extra={"cancel_failed_order_ids": exc.order_ids},
                )
                if saved is not None:
                    await self.log(
                        "warning",
                        "order",
                        f"{signal.symbol} 自有订单未全部取消，本轮不会提交市价平仓",
                        {
                            "client_order_id": client_order_id,
                            "failed_order_ids": exc.order_ids,
                        },
                    )
                return True

        try:
            async with self._order_submission_lock:
                # Re-read the durable control state immediately before the POST.
                # The earlier validation performs network I/O and may have raced
                # with a user pause or strategy disable.
                with SessionLocal() as db:
                    current_state = db.scalar(
                        select(EngineState).where(
                            EngineState.user_id == self.user_id
                        )
                    )
                    current_strategy = db.get(Strategy, signal.strategy_id)
                    current_risk_settings = db.scalar(
                        select(RiskSettings).where(
                            RiskSettings.user_id == self.user_id
                        )
                    )
                if current_state is None or current_state.status != "running":
                    return False
                if current_strategy is None or not current_strategy.enabled:
                    return False
                expected_risk_settings = payload.get("risk_settings_snapshot")
                if (
                    expected_risk_settings is not None
                    and (
                        current_risk_settings is None
                        or self._risk_settings_snapshot(current_risk_settings)
                        != expected_risk_settings
                    )
                ):
                    return False
                if signal.action == "short":
                    current_definition = RuleDefinition.model_validate(current_strategy.definition)
                    validation_reason = self._validation_entry_reason(current_strategy.id, current_definition,
                        signal_id=signal.id, qty=as_float(payload.get('qty')),
                        notional=as_float(payload.get('notional')))
                    if validation_reason:
                        self._update_signal_state(signal.id, 'rejected', extra={'error': validation_reason})
                        self._remove_pending_reservation(open_orders, signal.id)
                        return True
                    await self._verify_short_entry_capacity(
                        signal.symbol, as_float(payload.get("qty")), client_order_id)
                    order = await asyncio.to_thread(
                        self.alpaca.submit_entry_order,
                        symbol=signal.symbol,
                        qty=as_float(payload.get("qty")) or None,
                        notional=None,
                        order_type=str(payload.get("order_type") or "market"),
                        time_in_force=self._entry_time_in_force(payload),
                        client_order_id=client_order_id,
                        limit_price=payload.get("limit_price"),
                        stop_price=payload.get("stop_price"),
                        take_price=payload.get("take_price"),
                        side="sell",
                    )
                elif signal.action == "cover":
                    await self._verify_cover_capacity(
                        signal.symbol, as_float(payload.get("qty")), client_order_id)
                    order = await asyncio.to_thread(
                        self.alpaca.submit_exit_order,
                        signal.symbol,
                        as_float(payload.get("qty")),
                        client_order_id,
                        "buy",
                    )
                elif signal.action == "buy":
                    current_definition = RuleDefinition.model_validate(current_strategy.definition)
                    validation_reason = self._validation_entry_reason(current_strategy.id, current_definition,
                        signal_id=signal.id, qty=as_float(payload.get('qty')),
                        notional=as_float(payload.get('notional')))
                    if validation_reason:
                        self._update_signal_state(signal.id, 'rejected', extra={'error': validation_reason})
                        self._remove_pending_reservation(open_orders, signal.id)
                        return True
                    if getattr(self.alpaca, 'broker_name', 'alpaca') == 'ibkr':
                        # IBKR's recent-order list cannot establish a permanent
                        # 404 by cOID. Persist the attempt before a possible POST;
                        # after a crash, absence remains unknown and is never replayed.
                        self._update_signal_state(signal.id, 'pending_reconciliation', extra={
                            'broker':'ibkr','broker_account_id':getattr(self.alpaca,'account_id',''),
                            'ibkr_submission_started_at':datetime.now(timezone.utc).isoformat()})
                    if current_risk_settings and getattr(current_risk_settings, "cash_sweep_enabled", False):
                        estimated_cost = (
                            as_float(payload.get("notional")) if payload.get("instrument") == "option"
                            else as_float(payload.get("qty")) * as_float(signal.price)
                        )
                        await self._execute_cash_sweep_liquidation_if_needed(
                            current_risk_settings,
                            signal.symbol,
                            estimated_cost,
                        )
                    order = await asyncio.to_thread(
                        self.alpaca.submit_entry_order,
                        symbol=signal.symbol,
                        qty=as_float(payload.get("qty")) or None,
                        notional=None,
                        order_type=str(payload.get("order_type") or "market"),
                        time_in_force=self._entry_time_in_force(payload),
                        client_order_id=client_order_id,
                        limit_price=payload.get("limit_price"),
                        stop_price=payload.get("stop_price"),
                        take_price=payload.get("take_price"),
                    )
                else:
                    if getattr(self.alpaca, 'broker_name', 'alpaca') == 'ibkr':
                        self._update_signal_state(signal.id, 'pending_reconciliation', extra={
                            'broker':'ibkr','broker_account_id':getattr(self.alpaca,'account_id',''),
                            'ibkr_submission_started_at':datetime.now(timezone.utc).isoformat()})
                    await self._verify_long_only_sell_capacity(
                        signal.symbol,
                        as_float(payload.get("qty")),
                        client_order_id,
                    )
                    order = await asyncio.to_thread(
                        self.alpaca.submit_exit_order,
                        signal.symbol,
                        as_float(payload.get("qty")),
                        client_order_id,
                    )
        except LongOnlyInvariantError as exc:
            self._update_signal_state(
                signal.id,
                "cancelled",
                extra={"resolution": "long_only_quarantine", "error": str(exc)},
            )
            self._remove_pending_reservation(open_orders, signal.id)
            await self.log("critical", "risk", f"{signal.symbol}: {exc}")
            return False
        except AlpacaAmbiguousOrderError as exc:
            self._abort_new_orders_for_cycle = True
            saved = self._update_signal_state(
                signal.id, "pending_reconciliation", error=exc
            )
            if saved is not None:
                self._reserve_pending_buy(
                    open_orders, saved, "pending_reconciliation"
                )
            await self.log(
                "warning",
                "order",
                f"{signal.symbol} 订单结果不确定，已等待按客户端订单号对账",
                {"client_order_id": client_order_id},
            )
            return False
        except AlpacaTransientError as exc:
            self._abort_new_orders_for_cycle = True
            # The adapter raises AlpacaAmbiguousOrderError after an attempted POST.
            # Other transient errors therefore mean the circuit rejected the call
            # before submission; keep the outbox item replayable.
            saved = self._update_signal_state(
                signal.id, "pending_submission", error=exc
            )
            if saved is not None:
                self._reserve_pending_buy(open_orders, saved, "pending_submission")
            await self.log(
                "warning",
                "order",
                f"{signal.symbol} 订单尚未提交，连接恢复后将自动重试",
                {"client_order_id": client_order_id},
            )
            return False
        except Exception as exc:
            self._update_signal_state(signal.id, "rejected", error=exc)
            self._remove_pending_reservation(open_orders, signal.id)
            await self.log("error", "order", f"{signal.symbol} 下单失败: {exc}")
            return True

        try:
            saved = self._save_submitted_order(signal.id, order)
        except Exception as exc:
            # The remote order is known to exist but local persistence failed.
            # Reconciliation, not a second POST, is the only safe next action.
            saved = self._update_signal_state(
                signal.id,
                "pending_reconciliation",
                error=exc,
                extra={"known_remote_order": order},
            )
            if saved is not None:
                self._reserve_pending_buy(
                    open_orders, saved, "pending_reconciliation"
                )
            await self.log(
                "warning",
                "order",
                f"{signal.symbol} 订单已被券商接收，本地记录等待自动对账",
                {"client_order_id": client_order_id},
            )
            return True

        self._remove_pending_reservation(open_orders, signal.id)
        if saved.action in ENTRY_ACTIONS:
            open_orders.append(
                {**order, "_estimated_notional": saved.payload.get("notional"),
                 **({"_entry": True} if saved.action == "short" else {})}
            )
        environment_label = "模拟" if getattr(self.alpaca, 'paper', True) else "真实"
        action_label = environment_label + {"buy": "买单", "short": "做空卖单", "cover": "平空买单"}.get(saved.action, "平仓")
        await self.log(
            "info", "order", f"{strategy_name}: 已提交 {signal.symbol} {action_label}"
        )
        await websocket_manager.broadcast(
            self.user_id,
            "signal",
            {
                "action": saved.action,
                "symbol": saved.symbol,
                "strategy": strategy_name,
            },
        )

    @staticmethod
    def _guard_price(price: float, guard, atr_value: float | None, is_take: bool, short: bool = False) -> float | None:
        if guard is None:
            return None
        if guard.mode == "percent":
            distance = price * guard.value / 100
        else:
            if atr_value is None:
                return None
            distance = atr_value * guard.value
        # Long: stop below, take above. Short: stop above, take below.
        upward = is_take != short
        return round(price + distance if upward else price - distance, 2)

    def cache_bars(self, symbol: str, timeframe: str, frame: pd.DataFrame) -> None:
        # This legacy table has no provider in its uniqueness key. IBKR keeps
        # its own adapter cache; frozen backtests store their full input separately.
        if getattr(self.alpaca, 'broker_name', 'alpaca') != 'alpaca':
            return
        with SessionLocal() as db:
            for timestamp, row in frame.iterrows():
                existing = db.scalar(
                    select(MarketBar).where(
                        MarketBar.symbol == symbol,
                        MarketBar.timeframe == timeframe,
                        MarketBar.timestamp == timestamp.to_pydatetime(),
                    )
                )
                if existing:
                    existing.open = float(row["open"])
                    existing.high = float(row["high"])
                    existing.low = float(row["low"])
                    existing.close = float(row["close"])
                    existing.volume = float(row["volume"])
                else:
                    db.add(
                        MarketBar(
                            symbol=symbol,
                            timeframe=timeframe,
                            timestamp=timestamp.to_pydatetime(),
                            open=float(row["open"]),
                            high=float(row["high"]),
                            low=float(row["low"]),
                            close=float(row["close"]),
                            volume=float(row["volume"]),
                            feed="iex",
                        )
                    )
            db.commit()

    @classmethod
    def _flatten_orders(cls, orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
        flattened: list[dict[str, Any]] = []
        seen: dict[str, int] = {}

        def visit(order: dict[str, Any], parent_id: str = "") -> None:
            current = dict(order)
            order_id = str(current.get("id") or "")
            if parent_id and not current.get("parent_order_id"):
                current["parent_order_id"] = parent_id
            if order_id and order_id in seen:
                index = seen[order_id]
                previous = flattened[index]
                # Nested and top-level copies may disagree during a fill/cancel.
                # Cumulative fills and terminal status must never go backwards.
                if (as_float(current.get('filled_qty')), cls._order_is_terminal(current)) > (
                    as_float(previous.get('filled_qty')), cls._order_is_terminal(previous)
                ):
                    flattened[index] = {**previous, **current}
                elif current.get('parent_order_id') and not previous.get('parent_order_id'):
                    previous['parent_order_id'] = current['parent_order_id']
            else:
                if order_id:
                    seen[order_id] = len(flattened)
                flattened.append(current)
            for leg in order.get("legs") or []:
                if isinstance(leg, dict):
                    visit(leg, order_id or parent_id)

        for order in orders:
            visit(order)
        return flattened

    async def reconcile_orders(self) -> None:
        if not self.alpaca.configured:
            return
        connection = self._alpaca_connection_status()
        if not self._reconciliation_connection_ready(connection):
            with SessionLocal() as db:
                pending_count = len(
                    db.scalars(
                    select(Signal.id)
                    .where(
                        Signal.user_id == self.user_id,
                        Signal.status.in_(UNRESOLVED_ORDER_STATUSES),
                    )
                    ).all()
                )
            if pending_count:
                await self._log_pending_connection_wait(
                    pending_count, str(connection.get("state") or "unknown")
                )
            return
        try:
            orders = self._flatten_orders(
                await asyncio.to_thread(self.alpaca.get_orders, "all")
            )
            all_orders_observed_at = datetime.now(timezone.utc).isoformat()
            with SessionLocal() as db:
                pending_snapshot = db.scalars(
                    select(Signal).where(
                        Signal.user_id == self.user_id,
                        Signal.status.in_(UNRESOLVED_ORDER_STATUSES),
                    )
                ).all()

            order_client_ids = {
                str(order.get("client_order_id") or "") for order in orders
            }
            confirmed_missing: set[str] = set()
            lookup_failures: dict[str, Exception] = {}
            lookup = getattr(self.alpaca, "get_order_by_client_id", None)
            reconciliation_now = datetime.now(timezone.utc)
            for pending_signal in pending_snapshot:
                payload = pending_signal.payload or {}
                client_order_id = str(payload.get("client_order_id") or "")
                if not client_order_id or client_order_id in order_client_ids:
                    continue
                known_remote = payload.get("known_remote_order")
                if isinstance(known_remote, dict) and known_remote.get("id"):
                    orders.extend(self._flatten_orders([known_remote]))
                    order_client_ids.add(client_order_id)
                    continue
                next_attempt_at = self._payload_datetime(payload.get("next_attempt_at"))
                if next_attempt_at is not None and next_attempt_at > reconciliation_now:
                    continue
                if lookup is None:
                    lookup_failures[pending_signal.id] = RuntimeError(
                        "Alpaca 客户端订单号查询接口不可用"
                    )
                    break
                try:
                    recovered = await asyncio.to_thread(lookup, client_order_id)
                except Exception as exc:
                    lookup_failures[pending_signal.id] = exc
                    # The first uncertain lookup usually degrades/opens the shared
                    # channel. Do not fan the same outage across every pending row.
                    break
                if recovered is None:
                    confirmed_missing.add(pending_signal.id)
                else:
                    orders.extend(self._flatten_orders([recovered]))
                    order_client_ids.add(client_order_id)

            recovered_pending: list[tuple[str, str]] = []
            expired_pending: list[tuple[str, str]] = []
            external_sell_fills: list[tuple[str, str]] = []
            with SessionLocal() as db:
                pending_signals = db.scalars(
                    select(Signal).where(
                        Signal.user_id == self.user_id,
                        Signal.status.in_(UNRESOLVED_ORDER_STATUSES),
                    )
                ).all()
                pending_by_client_id = {
                    str(signal.payload.get("client_order_id")): signal
                    for signal in pending_signals
                    if signal.payload and signal.payload.get("client_order_id")
                }
                for order in orders:
                    order_id = str(order.get("id"))
                    if not order_id or order_id == "None":
                        continue
                    record = db.scalar(
                        select(OrderRecord).where(
                            OrderRecord.id == order_id,
                            OrderRecord.user_id == self.user_id,
                        )
                    )
                    if record is None:
                        client_order_id = str(order.get("client_order_id") or "")
                        pending_signal = pending_by_client_id.get(client_order_id)
                        if pending_signal is not None:
                            payload = pending_signal.payload or {}
                            record = OrderRecord(
                                user_id=self.user_id,
                                id=order_id,
                                client_order_id=client_order_id,
                                strategy_id=pending_signal.strategy_id,
                                signal_id=pending_signal.id,
                                symbol=str(
                                    order.get("symbol") or pending_signal.symbol
                                ).upper(),
                                side=self._order_side(order),
                                order_type=str(order.get("type") or "market"),
                                qty=as_float(order.get("qty") or payload.get("qty"))
                                or None,
                                notional=(
                                    as_float(payload.get("notional")) or None
                                    if pending_signal.action == "buy"
                                    else None
                                ),
                                status=str(order.get("status", "accepted")),
                                filled_qty=0.0,
                                raw=order,
                            )
                            db.add(record)
                            db.flush()
                            remote_status = str(order.get("status", "accepted")).lower()
                            pending_signal.status = (
                                "rejected"
                                if remote_status in {"rejected", "expired"}
                                else "submitted"
                            )
                            reconciled_payload = {
                                **payload,
                                "reconciled_order_id": order_id,
                            }
                            reconciled_payload.pop("next_attempt_at", None)
                            pending_signal.payload = reconciled_payload
                            recovered_pending.append(
                                (pending_signal.symbol, client_order_id)
                            )
                            pending_by_client_id.pop(client_order_id, None)

                    if record is None or record.strategy_id is None:
                        parent_id = str(order.get("parent_order_id") or "")
                        parent = db.scalar(
                            select(OrderRecord).where(
                                OrderRecord.id == parent_id,
                                OrderRecord.user_id == self.user_id,
                            )
                        ) if parent_id else None
                        if parent is None:
                            parent = self._parent_record_for_leg(db, order)
                        if parent is not None and parent.strategy_id and record is not None:
                            record.strategy_id = parent.strategy_id
                            record.signal_id = parent.signal_id
                            record.filled_qty = 0.0
                        elif parent is not None and record is None:
                            record = OrderRecord(
                                user_id=self.user_id,
                                id=order_id,
                                client_order_id=str(
                                    order.get("client_order_id") or f"leg-{order_id[:20]}"
                                ),
                                strategy_id=parent.strategy_id,
                                signal_id=parent.signal_id,
                                symbol=str(order.get("symbol") or parent.symbol),
                                side=self._order_side(order),
                                order_type=str(order.get("type") or "bracket_leg"),
                                qty=as_float(order.get("qty")) or None,
                                notional=None,
                                status=str(order.get("status", "accepted")),
                                raw=order,
                            )
                            db.add(record)
                            db.flush()
                    if record is None:
                        client_order_id = str(order.get("client_order_id") or "")
                        parent_id = str(order.get("parent_order_id") or "")
                        if not client_order_id.startswith("qp-") and not parent_id:
                            record = OrderRecord(
                                user_id=self.user_id,
                                id=order_id,
                                client_order_id=(
                                    client_order_id or f"external-{order_id}"
                                ),
                                strategy_id=None,
                                signal_id=None,
                                symbol=str(order.get("symbol") or "").upper(),
                                side=self._order_side(order),
                                order_type=str(order.get("type") or "external"),
                                qty=as_float(order.get("qty")) or None,
                                notional=None,
                                status=str(order.get("status", "unknown")),
                                # First sight of a historical external order is a
                                # baseline. Current risk is established by the
                                # position/open-order invariant audit below.
                                filled_qty=as_float(order.get("filled_qty")),
                                filled_avg_price=(
                                    as_float(order.get("filled_avg_price")) or None
                                ),
                                raw=order,
                            )
                            db.add(record)
                            db.flush()
                    if record:
                        previous_filled_qty = record.filled_qty
                        record.status = str(order.get("status", record.status))
                        record.filled_avg_price = as_float(order.get("filled_avg_price")) or None
                        record.raw = order
                        self._apply_fill_delta(db, record, order)
                        self._register_order_legs(db, record, order)
                        is_sweep = bool(record.client_order_id and str(record.client_order_id).startswith("qp-sweep-"))
                        if (
                            record.strategy_id is None
                            and not is_sweep
                            and record.side == "sell"
                            and record.filled_qty > previous_filled_qty
                        ):
                            external_sell_fills.append((record.symbol, record.id))

                for pending_signal in pending_by_client_id.values():
                    payload = pending_signal.payload or {}
                    lookup_error = lookup_failures.get(pending_signal.id)
                    if lookup_error is not None:
                        attempts = int(payload.get("attempts") or 0) + 1
                        delay = min(300, 15 * (2 ** min(attempts - 1, 4)))
                        pending_signal.payload = {
                            **payload,
                            "error": str(lookup_error),
                            "attempts": attempts,
                            "last_attempt_at": reconciliation_now.isoformat(),
                            "next_attempt_at": (
                                reconciliation_now + timedelta(seconds=delay)
                            ).isoformat(),
                        }
                        continue
                    if pending_signal.id not in confirmed_missing:
                        continue
                    if pending_signal.status == "pending_submission":
                        # A paused engine is allowed to discover an order that a
                        # pre-crash POST already created, but a confirmed 404 is
                        # not permission to submit. Keep the durable intent for
                        # the next explicit engine resume.
                        pending_signal.payload = {
                            **payload,
                            "last_reconciliation_at": reconciliation_now.isoformat(),
                            "reconciliation_resolution": "not_found_without_submission",
                        }
                        continue
                    misses = int(payload.get("reconciliation_misses") or 0) + 1
                    pending_signal.payload = {
                        **payload,
                        "reconciliation_misses": misses,
                        "last_reconciliation_at": reconciliation_now.isoformat(),
                    }
                    created_at = pending_signal.created_at
                    if created_at.tzinfo is None:
                        created_at = created_at.replace(tzinfo=timezone.utc)
                    if (
                        misses >= PENDING_RECONCILIATION_MIN_MISSES
                        and reconciliation_now - created_at
                        >= timedelta(seconds=PENDING_RECONCILIATION_TIMEOUT_SECONDS)
                    ):
                        pending_signal.status = "rejected"
                        pending_signal.payload = {
                            **pending_signal.payload,
                            "reconciliation_resolution": "not_found",
                        }
                        expired_pending.append(
                            (
                                pending_signal.symbol,
                                str(payload.get("client_order_id") or ""),
                            )
                        )
                db.commit()
            newly_quarantined: set[str] = set()
            for symbol, order_id in external_sell_fills:
                if self._activate_execution_incident(
                    symbol,
                    "REST 对账检测到未由 QuantPilot 跟踪的卖出增量",
                    trigger_order_id=order_id,
                    details={"source": "rest_reconciliation"},
                ):
                    newly_quarantined.add(symbol)
            # Historical/all-order snapshots can retain canceled legs. They are
            # for fill accounting, not a current executable-sell inventory.
            async with self._order_submission_lock:
                await self._settle_expired_options()
                violations, snapshots = await self._audit_reconciliation_snapshot(orders, all_orders_observed_at)
                already_held = {row.symbol for row in self._hold_incidents()}
                for symbol, reason in violations.items():
                    if symbol in already_held:
                        continue
                    lag = snapshots[symbol].get('kind') == 'entry_fill_lag'
                    if self._activate_execution_incident(
                        symbol, OWNERSHIP_LAG_REASON if lag else reason,
                        details={'source': 'long_only_invariant', **snapshots[symbol]},
                        destructive=not lag,
                    ):
                        if lag:
                            await self.log('warning', 'risk', f'{symbol} {OWNERSHIP_LAG_REASON}，系统将自动复核')
                        else:
                            newly_quarantined.add(symbol)
                await self._resolve_ownership_lag_holds()
            for symbol in sorted(newly_quarantined):
                await self.log(
                    "critical",
                    "risk",
                    f"{symbol} 违反只做多执行约束，已暂停引擎并进入安全隔离",
                )
            had_incidents = bool(self._active_incident_symbols())
            if had_incidents:
                await self._contain_active_execution_incidents()
            else:
                await self._ensure_trailing_intents_for_filled_entries()
                await self.repair_missing_protection()
            for symbol, client_order_id in recovered_pending:
                await self.log(
                    "info",
                    "order",
                    f"{symbol} 不确定订单已通过券商对账恢复",
                    {"client_order_id": client_order_id},
                )
            for symbol, client_order_id in expired_pending:
                await self.log(
                    "warning",
                    "order",
                    f"{symbol} 不确定订单经多次对账确认未找到，已解除交易阻塞",
                    {"client_order_id": client_order_id},
                )
        except Exception as exc:  # pragma: no cover - network dependent
            await self.log("warning", "connection", f"订单对账失败: {exc}")

    @asynccontextmanager
    async def connection_reconfiguration(
        self, reason: str
    ) -> AsyncIterator[None]:
        """Freeze intent creation and POSTs while broker/account configuration is replaced."""
        completed = False
        async with self._order_submission_lock:
            with SessionLocal() as db:
                active_incident = db.scalar(
                    select(ExecutionIncident.id).where(
                        ExecutionIncident.user_id == self.user_id,
                        ExecutionIncident.status == "active",
                    )
                )
                if active_incident is not None or user_has_unresolved_execution(
                    db, self.user_id
                ):
                    raise ConnectionReconfigurationBlockedError()
                state = db.scalar(
                    select(EngineState).where(EngineState.user_id == self.user_id)
                )
                state.status = "paused"
                state.reason = reason
                state.day_start_equity = None
                state.daily_high_equity = None
                state.session_date = None
                db.commit()
            yield
            completed = True
        if completed:
            await self.log("warning", "engine", f"交易引擎已暂停：{reason}")
            await websocket_manager.broadcast(
                self.user_id,
                "engine",
                {"status": "paused", "reason": reason},
            )

    async def clear_execution_incidents(self, symbol: str | None = None) -> list[str]:
        """Manually resolve and clear active execution quarantines after verification."""
        cleared: list[str] = []
        async with self._order_submission_lock:
            if not self.alpaca.configured:
                raise ExecutionQuarantineError()
            open_orders = await self._fresh_open_orders()
            positions = await self._fresh_positions()
            violations = self._audit_long_only_invariants(positions, open_orders)
            with SessionLocal() as db:
                stmt = select(ExecutionIncident).where(
                    ExecutionIncident.user_id == self.user_id,
                    ExecutionIncident.status == "active",
                )
                if symbol:
                    stmt = stmt.where(ExecutionIncident.symbol == symbol.upper())
                incidents = db.scalars(stmt).all()
                for inc in incidents:
                    signal_rows = db.scalars(select(Signal).where(
                        Signal.user_id == self.user_id,
                        Signal.symbol == inc.symbol,
                    )).all()
                    pending = any(
                        signal.status in UNRESOLVED_ORDER_STATUSES
                        or ((signal.payload or {}).get('trailing_stop_intent') or {}).get('status') in UNRESOLVED_ORDER_STATUSES
                        for signal in signal_rows
                    )
                    has_open_order = any(
                        str(order.get('symbol', '')).upper() == inc.symbol
                        and not self._order_is_terminal(order) for order in open_orders
                    )
                    if inc.symbol in violations or has_open_order or pending:
                        raise ExecutionQuarantineError()
                now = datetime.now(timezone.utc)
                for inc in incidents:
                    inc.status = "contained"
                    inc.resolved_at = now
                    inc.details = {**(inc.details or {}), 'resolution': 'manual_fresh_snapshot_safe',
                                   'verified_at': now.isoformat(), 'verified_by_user_id': self.user_id,
                                   'actual_qty': self._position_qty(positions, inc.symbol)}
                    cleared.append(inc.symbol)
                db.commit()
        for sym in cleared:
            await self.log("info", "risk", f"{sym} 执行安全隔离已由用户手动解除")
        return cleared

    async def resume(self, reason: str = "用户开启") -> None:
        if not self.alpaca.configured:
            raise RuntimeError("请先完成当前券商的模拟/真实账户连接配置")
        async with self._order_submission_lock:
            with SessionLocal() as db:
                active_incident = db.scalar(
                    select(ExecutionIncident.id).where(
                        ExecutionIncident.user_id == self.user_id,
                        ExecutionIncident.status == "active",
                    )
                )
                if active_incident is not None:
                    raise ExecutionQuarantineError()
                state = db.scalar(
                    select(EngineState).where(EngineState.user_id == self.user_id)
                )
                state.status = "running"
                state.reason = reason
                db.commit()
        await self.log("info", "engine", "交易引擎已开启")
        await websocket_manager.broadcast(self.user_id, "engine", {"status": "running"})

    async def disable_strategy(self, strategy_id: str) -> None:
        """Disable only at the same gate used by automatic order submissions."""
        async with self._order_submission_lock:
            with SessionLocal() as db:
                strategy = db.scalar(
                    select(Strategy).where(
                        Strategy.id == strategy_id,
                        Strategy.owner_user_id == self.user_id,
                    )
                )
                if strategy is None:
                    raise KeyError(strategy_id)
                if strategy_has_unresolved_execution(
                    db, self.user_id, strategy_id
                ):
                    raise StrategyExecutionActiveError()
                strategy.enabled = False
                db.commit()

    async def update_risk_settings(self, values: dict[str, Any]) -> None:
        """Apply global risk changes at the same boundary as order POSTs."""
        async with self._order_submission_lock:
            with SessionLocal() as db:
                settings = db.scalar(
                    select(RiskSettings).where(
                        RiskSettings.user_id == self.user_id
                    )
                )
                if settings is None:
                    raise RuntimeError("风险设置不存在")
                for key, value in values.items():
                    setattr(settings, key, value)
                db.commit()

    # ----- scoped halts (checklist 01) ------------------------------------
    def _known_order_roles(self) -> tuple[dict[str, str], dict[str, str], dict[str, bool]]:
        """Roles and owning strategies of every order QuantPilot recorded."""
        roles: dict[str, str] = {}
        owners: dict[str, str] = {}
        with SessionLocal() as db:
            records = db.scalars(select(OrderRecord).where(OrderRecord.user_id == self.user_id)).all()
            signals = {row.id: row.action for row in db.scalars(
                select(Signal).where(Signal.user_id == self.user_id)).all()}
            strategies = db.scalars(select(Strategy).where(Strategy.owner_user_id == self.user_id)).all()
        for record in records:
            raw = record.raw or {}
            client_id = str(record.client_order_id or "")
            if raw.get("parent_order_id") or client_id.startswith(("leg-", "qp-t-", "qp-p-")):
                role = execution_scope.ROLE_PROTECTIVE
            elif client_id.startswith("qp-sweep-buy"):
                role = execution_scope.ROLE_CASH_ENTRY
            elif client_id.startswith("qp-sweep-sell"):
                role = execution_scope.ROLE_CASH_EXIT
            elif record.signal_id and signals.get(record.signal_id) in ENTRY_ACTIONS:
                role = execution_scope.ROLE_ENTRY
            elif record.signal_id and record.strategy_id:
                role = execution_scope.ROLE_EXIT
            elif record.strategy_id:
                role = execution_scope.order_role({"client_order_id": client_id})
            else:
                continue
            roles[str(record.id)] = role
            if record.strategy_id:
                owners[str(record.id)] = record.strategy_id
        configured: dict[str, bool] = {}
        for strategy in strategies:
            order = (strategy.definition or {}).get("order") or {}
            configured[strategy.id] = bool(order.get("stop_loss") or order.get("trailing_stop"))
        return roles, owners, configured

    def _ledger_snapshot(self) -> dict[tuple[str, str], float]:
        with SessionLocal() as db:
            rows = db.scalars(select(StrategyPosition).where(StrategyPosition.user_id == self.user_id)).all()
        return {(row.strategy_id, row.symbol.upper()): float(row.qty or 0) for row in rows if abs(row.qty or 0) > 1e-9}

    async def _scoped_cancel(self, scope: str, strategy_id: str | None = None,
                             only_ids: set[str] | None = None) -> dict[str, Any]:
        """Cancel the orders of ``scope`` and verify the result against fresh broker state.

        Caller holds ``_order_submission_lock``.  Cancellation is idempotent:
        only orders still open at the broker are targeted, and a lost cancel
        response is settled by re-reading the open orders.  No order is ever
        submitted here.
        """
        roles, owners, configured = self._known_order_roles()
        strategy_orders = {order_id for order_id, owner in owners.items() if owner == strategy_id}
        current = self._flatten_orders(await self._fresh_open_orders())
        plan = execution_scope.halt_plan(current, roles, scope=scope, strategy_orders=strategy_orders)
        if only_ids is not None:
            # Rechecks retry the original targets only; later orders are never touched.
            plan["keep"] += [item for item in plan["cancel"] if item["order_id"] not in only_ids]
            plan["cancel"] = [item for item in plan["cancel"] if item["order_id"] in only_ids]
        requested = [item["order_id"] for item in plan["cancel"]]
        errors: dict[str, str] = {}
        if scope == "account" and only_ids is None:
            try:
                await asyncio.to_thread(self.alpaca.cancel_all_orders)
            except Exception as exc:
                errors["*"] = str(exc)[:200]
        for _attempt in range(2):
            targets = [order for order in current if execution_scope.is_open(order)
                       and str(order.get("id") or "") in requested]
            if not targets:
                break
            if scope != "account" or only_ids is not None or _attempt:
                for order in targets:
                    # Legs of a cancelled parent close with it; skip them.
                    if str(order.get("parent_order_id") or "") in requested:
                        continue
                    order_id = str(order.get("id") or "")
                    try:
                        await asyncio.to_thread(self.alpaca.cancel_order, order_id)
                    except Exception as exc:
                        errors[order_id] = str(exc)[:200]
            current = self._flatten_orders(await self._fresh_open_orders())
        still_open = [execution_scope.summarize(order, execution_scope.order_role(order, roles))
                      for order in current if execution_scope.is_open(order)
                      and str(order.get("id") or "") in requested]
        positions = await self._fresh_positions()
        position_qty = {str(item.get("symbol", "")).upper(): as_float(item.get("qty")) for item in positions}
        current = await self._with_held_sibling_legs(current)
        coverage = execution_scope.protection_coverage(
            self._ledger_snapshot(), current, roles, owners, configured, positions=position_qty)
        problems = [row for row in coverage if row["status"] in execution_scope.COVERAGE_PROBLEMS]
        kept = [execution_scope.summarize(order, execution_scope.order_role(order, roles))
                for order in current if execution_scope.is_open(order)]
        return {
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "cancel_requested": plan["cancel"],
            "cancelled": [item for item in plan["cancel"] if item["order_id"] not in {o["order_id"] for o in still_open}],
            "still_open": still_open,
            "kept": kept,
            "protection": coverage,
            "protection_problems": problems,
            "errors": errors,
        }

    async def _with_held_sibling_legs(self, orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Add bracket legs the open-orders list omits.

        After a bracket entry fills, Alpaca lists the live take-profit leg but
        not its ``held`` stop sibling. The parent order (by its client id) still
        returns both legs, so protection is counted from the complete pair.
        """
        flattened = self._flatten_orders(orders)
        known = {str(order.get("id") or "") for order in flattened}
        parents = {str(order.get("parent_order_id") or "") for order in flattened if order.get("parent_order_id")}
        lookup = getattr(self.alpaca, "get_order_by_client_id", None)
        if lookup is None:
            return flattened
        with SessionLocal() as db:
            client_ids = {record.id: record.client_order_id for record in db.scalars(select(OrderRecord).where(
                OrderRecord.user_id == self.user_id, OrderRecord.id.in_(parents - known))).all()}
        for parent_id, client_order_id in client_ids.items():
            try:
                parent = await asyncio.to_thread(lookup, client_order_id)
            except Exception:
                continue
            for leg in self._flatten_orders([parent] if parent else []):
                if str(leg.get("id") or "") not in known and str(leg.get("id") or "") != parent_id \
                        and execution_scope.is_open(leg):
                    flattened.append(leg)
                    known.add(str(leg.get("id") or ""))
        return flattened

    def _save_risk_action(self, kind: str, scope: str, reason: str, details: dict[str, Any],
                          action_id: int | None = None) -> int:
        status = ("pending_reconciliation"
                  if details.get("still_open") or details.get("protection_problems") or details.get("errors")
                  else "completed")
        with SessionLocal() as db:
            row = db.get(RiskAction, action_id) if action_id else None
            if row is None:
                row = RiskAction(user_id=self.user_id, kind=kind, scope=scope, reason=reason)
                db.add(row)
                details = {**details, "targets": [item["order_id"] for item in details.get("cancel_requested") or []],
                           "initial_cancelled": details.get("cancelled") or []}
            else:
                previous = row.details or {}
                details = {**details, "targets": previous.get("targets", []),
                           "initial_cancelled": previous.get("initial_cancelled", [])}
                history = list(previous.get("checks", []))[-9:]
                details["checks"] = history
            details.setdefault("checks", [])
            details["checks"] = [*details["checks"], {
                "observed_at": details.get("observed_at"), "status": status,
                "still_open": len(details.get("still_open") or []),
                "protection_problems": len(details.get("protection_problems") or [])}]
            row.details = details
            row.status = status
            db.commit()
            return row.id

    async def halt_new_risk(self, reason: str, *, kind: str = "circuit_breaker") -> int | None:
        """Stop new risk: pause the engine and cancel only unfilled QuantPilot entries.

        Exits, stop-loss/take-profit/trailing legs and manual orders stay active.
        """
        action_id = None
        async with self._order_submission_lock:
            with SessionLocal() as db:
                state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
                state.status = "paused"
                state.reason = reason
                db.commit()
            if self.alpaca.configured:
                try:
                    details = await self._scoped_cancel("entries")
                except Exception as exc:
                    details = {"observed_at": datetime.now(timezone.utc).isoformat(),
                               "errors": {"snapshot": str(exc)[:200]}}
                action_id = self._save_risk_action(kind, "entries", reason, details)
        await self.log("warning", "risk", f"已停止新增风险：{reason}（只撤销策略未成交入场单，保护单与手工单保留）",
                       {"risk_action_id": action_id})
        await websocket_manager.broadcast(self.user_id, "engine", {"status": "paused", "reason": reason})
        return action_id

    async def cancel_strategy_entries(self, strategy_id: str, reason: str) -> int | None:
        """Cancel one strategy's unfilled entries; its protections stay active."""
        async with self._order_submission_lock:
            details = await self._scoped_cancel("strategy", strategy_id)
            return self._save_risk_action("strategy_entries", "strategy", reason,
                                          {**details, "strategy_id": strategy_id})

    async def cancel_all_orders(self, reason: str = "用户账户级紧急撤单") -> dict[str, Any]:
        """Explicit user emergency: cancel every open order, manual and protective included."""
        async with self._order_submission_lock:
            details = await self._scoped_cancel("account")
            action_id = self._save_risk_action("account_cancel", "account", reason, details)
        await self.log("critical", "risk", f"{reason}：已请求撤销账户全部开放订单（含手工单与保护单）",
                       {"risk_action_id": action_id})
        return {"risk_action_id": action_id, **details}

    async def pause(self, reason: str = "用户暂停", cancel_orders: bool = True) -> None:
        """User pause: stop new signals; with ``cancel_orders`` also cancel unfilled entries.

        Protective legs, exits and manual orders are never cancelled by a pause;
        use :meth:`cancel_all_orders` for an account-level emergency.
        """
        if cancel_orders:
            await self.halt_new_risk(reason, kind="user_pause")
            return
        async with self._order_submission_lock:
            with SessionLocal() as db:
                state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
                state.status = "paused"
                state.reason = reason
                db.commit()
        await self.log("warning", "engine", f"交易引擎已暂停：{reason}")
        await websocket_manager.broadcast(
            self.user_id, "engine", {"status": "paused", "reason": reason}
        )

    async def recheck_risk_actions(self) -> None:
        """Settle actions left pending (lost cancel responses, restarts, protection gaps).

        Re-reads broker state, retries cancelling the same entries if they are
        still open, and recomputes protection.  It never submits an order.
        """
        with SessionLocal() as db:
            pending = db.scalars(select(RiskAction).where(
                RiskAction.user_id == self.user_id,
                RiskAction.status == "pending_reconciliation",
            ).order_by(RiskAction.id)).all()
            items = [(row.id, row.kind, row.scope, row.reason, (row.details or {}).get("strategy_id"),
                      set((row.details or {}).get("targets") or [])) for row in pending]
        if not items:
            return
        async with self._order_submission_lock:
            for action_id, kind, scope, reason, strategy_id, targets in items:
                try:
                    details = await self._scoped_cancel(
                        scope if scope in {"strategy", "account"} else "entries", strategy_id,
                        only_ids=targets)
                except Exception as exc:
                    logger.warning("Risk action %s recheck failed: %s", action_id, exc)
                    continue
                self._save_risk_action(kind, scope, reason, {**details, **({"strategy_id": strategy_id} if strategy_id else {})}, action_id)

    async def emergency_liquidate(self, reason: str = "用户紧急平仓") -> list[Any]:
        # Keep the account-operation gate from the pause boundary through the
        # cancel-and-close request so resume or credential replacement cannot
        # redirect any part of the emergency action to another account.
        async with self._order_submission_lock:
            with SessionLocal() as db:
                state = db.scalar(
                    select(EngineState).where(EngineState.user_id == self.user_id)
                )
                state.status = "paused"
                state.reason = reason
                db.commit()
            result = await asyncio.to_thread(self.alpaca.close_all_positions)
            with SessionLocal() as db:
                db.query(StrategyPosition).filter(
                    StrategyPosition.user_id == self.user_id
                ).update({StrategyPosition.qty: 0.0, StrategyPosition.entry_count: 0})
                db.add(RiskAction(user_id=self.user_id, kind="emergency_liquidate", scope="account",
                                  reason=reason, status="completed",
                                  details={"observed_at": datetime.now(timezone.utc).isoformat(),
                                           "note": "已请求撤销全部订单并平掉全部持仓"}))
                db.commit()
        await self.log("critical", "risk", "已向当前券商账户发送全部平仓指令")
        await websocket_manager.broadcast(self.user_id, "engine", {"status": "liquidating"})
        return result

    async def log(self, level: str, category: str, message: str, details: dict | None = None) -> None:
        with SessionLocal() as db:
            db.add(
                EventLog(
                    user_id=self.user_id,
                    level=level,
                    category=category,
                    message=message,
                    details=details or {},
                )
            )
            db.commit()
        await websocket_manager.broadcast(
            self.user_id,
            "log",
            {
                "level": level,
                "category": category,
                "message": message,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )
        return True

    async def _execute_cash_sweep_liquidation_if_needed(
        self,
        risk_settings: RiskSettings,
        target_symbol: str,
        estimated_cost: float,
    ) -> None:
        sweep_symbol = (risk_settings.cash_sweep_symbol or "SGOV").upper()
        if target_symbol.upper() == sweep_symbol or estimated_cost <= 0:
            return
        try:
            positions = await self._fresh_positions()
            sweep_qty = self._position_qty(positions, sweep_symbol)
            if sweep_qty <= 0:
                return
            sweep_pos = next(
                (p for p in positions if str(p.get("symbol", "")).upper() == sweep_symbol),
                None,
            )
            sweep_price = as_float((sweep_pos or {}).get("current_price")) or 100.0
            buffer_pct = getattr(risk_settings, "cash_sweep_buffer_pct", 2.0)
            required_dollar = estimated_cost * (1.0 + max(0.0, buffer_pct) / 100.0)
            needed_qty = int(math.ceil(required_dollar / max(sweep_price, 0.01)))
            sell_qty = min(sweep_qty, float(needed_qty))
            if sell_qty > 0:
                client_order_id = f"qp-sweep-sell-{uuid.uuid4().hex[:16]}"
                await self._verify_long_only_sell_capacity(
                    sweep_symbol, sell_qty, client_order_id
                )
                await asyncio.to_thread(
                    self.alpaca.submit_exit_order,
                    sweep_symbol,
                    sell_qty,
                    client_order_id,
                )
                await self.log(
                    "info",
                    "order",
                    f"[现金管理] 买入 {target_symbol} 自动市价卖出 {sell_qty} 股 {sweep_symbol} 释放资金",
                    {"target_symbol": target_symbol, "sweep_symbol": sweep_symbol, "qty": sell_qty},
                )
        except Exception as exc:
            await self.log("warning", "risk", f"[现金管理] 自动赎回 {sweep_symbol} 失败: {exc}")

    def last_cash_rotation_at(self) -> datetime | None:
        """Last strategy buy or SGOV redemption; reinvestment waits after either."""
        with SessionLocal() as db:
            values = [
                db.scalar(select(func.max(EventLog.created_at)).where(
                    EventLog.user_id == self.user_id,
                    EventLog.message.like('[现金管理] 买入 %自动市价卖出%'),
                )),
                db.scalar(select(func.max(OrderRecord.submitted_at)).where(
                    OrderRecord.user_id == self.user_id,
                    OrderRecord.strategy_id.is_not(None),
                    OrderRecord.side == 'buy',
                )),
            ]
        stamps = [value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
                  for value in values if value is not None]
        return max(stamps) if stamps else None

    def cash_sweep_status(self, risk_settings: RiskSettings, now: datetime | None = None) -> dict[str, Any]:
        now = now or datetime.now(timezone.utc)
        paused_until = getattr(risk_settings, 'cash_sweep_paused_until', None)
        if paused_until is not None and paused_until.tzinfo is None:
            paused_until = paused_until.replace(tzinfo=timezone.utc)
        last = self.last_cash_rotation_at()
        cooldown_until = (last + timedelta(minutes=int(getattr(risk_settings, 'cash_sweep_cooldown_minutes', 0) or 0))
                          if last else None)
        if not getattr(risk_settings, 'cash_sweep_enabled', False):
            state, reason, until = 'disabled', '自动现金管理未启用', None
        elif paused_until and paused_until > now:
            state, reason, until = 'paused', '自动买入已暂停（赎回仍可为策略买单释放资金）', paused_until
        elif cooldown_until and cooldown_until > now:
            state, reason, until = 'cooldown', '最近发生策略买入或赎回，冷却期内不再买入', cooldown_until
        else:
            state, reason, until = 'ready', '满足条件时可自动买入', None
        return {'state': state, 'reason': reason, 'until': until, 'last_rotation_at': last,
                'min_trade_usd': float(getattr(risk_settings, 'cash_sweep_min_trade_usd', 0) or 0)}

    def cash_sweep_block_reason(self, risk_settings: RiskSettings) -> str:
        status = self.cash_sweep_status(risk_settings)
        return '' if status['state'] == 'ready' else status['reason']

    async def _execute_cash_sweep_investment(
        self,
        risk_settings: RiskSettings,
    ) -> None:
        if not getattr(self.alpaca,'supports_cash_sweep',True) or not getattr(risk_settings, "cash_sweep_enabled", False):
            return
        if self.cash_sweep_block_reason(risk_settings):
            return
        sweep_symbol = (risk_settings.cash_sweep_symbol or "SGOV").upper()
        try:
            clock = await asyncio.to_thread(self.alpaca.get_clock)
            if not bool(clock.get("is_open")):
                return
            account = await asyncio.to_thread(self.alpaca.get_account)
            cash = as_float(account.get("cash") or account.get("buying_power"))
            # Short-sale proceeds sit in cash but are collateral, not idle money.
            reader = getattr(self.alpaca, "get_positions", None)
            positions = await asyncio.to_thread(reader) if reader is not None else []
            cash -= sum(abs(as_float(position.get("market_value"))) for position in positions
                        if as_float(position.get("qty")) < 0)
            # Keep at least  buffer or min trade threshold
            if cash < 150.0:
                return
            open_orders = await self._fresh_open_orders()
            # Do not submit SGOV buy order if there are active buy orders
            has_pending_buys = any(
                self._order_side(o) == "buy" and not self._order_is_terminal(o)
                for o in open_orders
            )
            if has_pending_buys:
                return
            quotes = await asyncio.to_thread(self.alpaca.get_latest_quotes, [sweep_symbol])
            quote = quotes.get(sweep_symbol) or {}
            ask_price = as_float(quote.get("ask_price") or quote.get("price")) or 100.0
            invest_cash = cash - 50.0 # leave  buffer
            if invest_cash < float(getattr(risk_settings, 'cash_sweep_min_trade_usd', 0) or 0):
                return
            buy_qty = int(invest_cash // max(ask_price, 0.01))
            if buy_qty >= 1:
                client_order_id = f"qp-sweep-buy-{uuid.uuid4().hex[:16]}"
                async with self._order_submission_lock:
                    with SessionLocal() as db:
                        state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
                        current_risk = db.scalar(select(RiskSettings).where(RiskSettings.user_id == self.user_id))
                        pending = db.scalar(select(Signal.id).where(Signal.user_id == self.user_id, Signal.status.in_(UNRESOLVED_ORDER_STATUSES)))
                        if (state is None or state.status != 'running' or current_risk is None
                            or not current_risk.cash_sweep_enabled or pending is not None
                            or self.cash_sweep_block_reason(current_risk)
                            or self._active_incident_symbols()):
                            return
                    await asyncio.to_thread(
                        self.alpaca.submit_entry_order,
                        symbol=sweep_symbol,
                        qty=buy_qty,
                        notional=None,
                        order_type="market",
                        time_in_force="day",
                        client_order_id=client_order_id,
                    )
                await self.log(
                    "info",
                    "order",
                    f"[现金管理] 闲置资金自动买入 {buy_qty} 股 {sweep_symbol}",
                    {"sweep_symbol": sweep_symbol, "qty": buy_qty, "cash": cash},
                )
        except Exception as exc:
            await self.log("warning", "risk", f"[现金管理] 自动买入 {sweep_symbol} 失败: {exc}")
