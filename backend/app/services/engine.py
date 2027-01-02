from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import secrets
import time
from collections import defaultdict
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from datetime import time as datetime_time
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
from sqlalchemy import exists, func, literal_column, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased

from app.config import Settings
from app.database import SessionLocal
from app.models import (
    AuxiliaryIntent,
    EngineState,
    EventLog,
    ExecutionIncident,
    OrderRecord,
    RiskAction,
    RiskSettings,
    Signal,
    Strategy,
    StrategyPosition,
    WatchlistItem,
)
from app.schemas import RuleDefinition

from . import auxiliary, execution_scope, order_state
from .alerts import alert_dispatcher
from .alpaca_service import (
    AlpacaAmbiguousOrderError,
    AlpacaService,
    AlpacaServiceError,
    AlpacaTransientError,
)
from .backtest import signal_score
from .broker_service import BrokerService
from .entry_decision import (
    bars_since_entry,
    bars_since_fill,
    entry_eligibility,
    requested_entry_qty,
)
from .indicators import latest_atr
from .instruments import (
    choose_contract,
    days_to_expiry,
    is_option_symbol,
    parse_option_symbol,
    round_option_price,
    underlying_of,
)
from .risk import RiskManager, as_float
from .rules import RuleResult, evaluate_latest, required_history
from .sizing import normalize_entry_qty
from .strategy_safety import (
    TERMINAL_ORDER_STATUSES,
    strategy_has_unresolved_execution,
    user_has_unresolved_execution,
)
from .websocket import websocket_manager


async def _run_db[T](fn: Callable[[Any], T]) -> T:
    def _work() -> T:
        with SessionLocal() as db:
            return fn(db)

    return await asyncio.to_thread(_work)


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
RECONCILE_DB_BATCH_SIZE = 500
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


class BrokerNotConfiguredError(RuntimeError):
    """Raised when an operation requires configured broker credentials."""

    default_message = "请先在设置页完成当前券商的模拟/真实账户连接配置"

    def __init__(self, user_message: str | None = None):
        self.user_message = user_message or self.default_message
        super().__init__(self.user_message)


class ExecutionQuarantineError(RuntimeError):
    """Automatic trading remains paused until long-only invariants are restored."""

    def __init__(self):
        super().__init__("持仓、订单或处置结果尚未核实，请先查看执行隔离与对账记录")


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


@dataclass(slots=True)
class StrategyEvaluationState:
    unresolved_symbols: set[str]
    positions_by_symbol: dict[str, list[StrategyPosition]]
    option_positions_by_underlying: dict[str, list[StrategyPosition]]


class TradingEngine:
    def __init__(self, settings: Settings, alpaca: BrokerService, user_id: int = 1):
        self.settings = settings
        self.alpaca = alpaca
        self.user_id = user_id
        self.risk = RiskManager()
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._control_lock = asyncio.Lock()
        self._control_epoch = 0
        self._submission_freeze_lock = asyncio.Lock()
        self._broker_post_lock = asyncio.Lock()
        # Backward-compatible alias for the submission freeze gate.
        self._order_submission_lock = self._submission_freeze_lock
        self._account_op_lock = asyncio.Lock()
        self.control_context = secrets.token_hex(16)
        self._last_evaluated: dict[tuple[str, str], str] = {}
        self._last_reconcile = datetime.min.replace(tzinfo=UTC)
        self.last_reconciled_at: datetime | None = None
        self.last_reconciliation_error: str | None = None
        self.account_snapshot_issue: str | None = None
        self._next_strategy_evaluation = datetime.min.replace(tzinfo=UTC)
        self._stream_signature: tuple[str, ...] = ()
        self._connection_failure_active = False
        self._last_connection_error_log = datetime.min.replace(tzinfo=UTC)
        self._last_insufficient_data_log: dict[tuple[str, str], datetime] = {}
        self._last_pending_wait_log = datetime.min.replace(tzinfo=UTC)
        self._stream_limit_error_active = False
        self._abort_new_orders_for_cycle = False
        self._monotonic = time.monotonic
        self._stream_failure_count = 0
        self._next_stream_retry_monotonic = 0.0
        self._stream_recovery_pending = False
        self._last_risk_snapshot = datetime.min.replace(tzinfo=UTC)
        self._evaluation_status: dict[tuple[str, str], dict[str, Any]] = {}
        self._last_evaluation_stall_log = datetime.min.replace(tzinfo=UTC)
        self._uncertain_symbols: set[str] = set()
        self._protection_notices: dict[tuple[str, str], dict] = {}
        self._cycle_entries: dict[str, dict] = {}
        self._last_protection_check: datetime | None = None
        self._protection_snapshot: list[dict] = []
        self._portfolio_task: asyncio.Task | None = None
        self._portfolio_expires = 0.0
        self._protection_log_at: dict[tuple[str, str, str], datetime] = {}
        self.market_open_observed = False
        self._preopen_checked_for: str | None = None

    def _bump_control_epoch(self) -> int:
        self._control_epoch += 1
        return self._control_epoch

    async def _preopen_check(self, prepared: list[PreparedStrategy], clock: dict[str, Any]) -> None:
        """Probe the broker and load strategy bars once, shortly before the open."""
        next_open = self._payload_datetime(clock.get("next_open"))
        now = datetime.now(UTC)
        if (
            next_open is None
            or self._preopen_checked_for == next_open.isoformat()
            or not timedelta(0) < next_open - now <= timedelta(minutes=10)
        ):
            return
        self._preopen_checked_for = next_open.isoformat()
        try:
            probe = getattr(self.alpaca, "probe_connection", None)
            if probe is not None:
                await asyncio.to_thread(probe)
            bars = await self._fetch_grouped_bars(prepared)
            missing = sorted(
                {
                    symbol
                    for item in prepared
                    for symbol in item.definition.symbols
                    if (frame := (bars.get(item.definition.timeframe) or {}).get(symbol)) is None
                    or frame.empty
                }
            )
        except Exception as exc:
            self._preopen_checked_for = None
            await self.log(
                "warning", "connection", f"开盘前预检失败，将在下一轮重试：{type(exc).__name__}"
            )
            return
        if missing:
            await self.log(
                "warning", "market_data", f"开盘前预检：缺少K线 {'、'.join(missing[:10])}"
            )
        else:
            await self.log("info", "market_data", "开盘前预检通过：券商连接与策略K线可用")

    async def _warn_evaluation_stalls(self) -> None:
        health = self.evaluation_health(self.market_open_observed)
        now = datetime.now(UTC)
        if health["stalled"] and now - self._last_evaluation_stall_log >= timedelta(minutes=30):
            self._last_evaluation_stall_log = now
            await self.log(
                "warning",
                "strategy",
                f"策略评估心跳滞后：{'、'.join(health['stalled'][:8])}",
                {"stalled": health["stalled"]},
            )

    def _record_evaluation(
        self,
        strategy: Strategy,
        symbol: str,
        timeframe: str,
        outcome: str,
        bar: Any = None,
        **extra: Any,
    ) -> None:
        self._evaluation_status[(strategy.id, symbol)] = {
            "strategy_id": strategy.id,
            "strategy_name": strategy.name,
            "symbol": symbol,
            "strategy_version": getattr(strategy, "version", None),
            "timeframe": timeframe,
            "outcome": outcome,
            "bar_timestamp": bar.isoformat() if hasattr(bar, "isoformat") else bar,
            "checked_at": datetime.now(UTC).isoformat(),
            **extra,
        }

    def evaluation_health(self, market_open: bool, now: datetime | None = None) -> dict[str, Any]:
        """Per strategy/symbol heartbeat: distinguishes no trigger from stalled evaluation."""
        now = now or datetime.now(UTC)
        # Bars only exist in the session: before the first bar of the day completes,
        # yesterday's last bar is the newest one possible, so age counts from the open.
        session_open = (
            now.astimezone(ET).replace(hour=9, minute=30, second=0, microsecond=0).astimezone(UTC)
        )
        rows, stalled = [], []
        for row in sorted(
            self._evaluation_status.values(),
            key=lambda item: (item["strategy_name"], item["symbol"]),
        ):
            checked = self._payload_datetime(row["checked_at"])
            bar = self._payload_datetime(row.get("bar_timestamp"))
            if bar is not None and bar < session_open <= now:
                bar = session_open
            limit = TIMEFRAME_SECONDS.get(row["timeframe"], 900) * 2 + 300
            is_stalled = bool(
                market_open
                and (
                    checked is None
                    or (now - checked).total_seconds() > EVALUATION_INTERVAL_SECONDS * 8
                    or row["outcome"] in {"missing_bars", "error"}
                    or (
                        row["timeframe"] != "1Day"
                        and bar is not None
                        and (now - bar).total_seconds() > limit
                        and row["outcome"] != "insufficient_bars"
                    )
                )
            )
            rows.append({**row, "stalled": is_stalled})
            if is_stalled:
                stalled.append(f"{row['strategy_name']}/{row['symbol']}")
        return {
            "checked_at": now.isoformat(),
            "tracked": len(rows),
            "stalled": stalled,
            "rows": rows,
        }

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
        self.control_context = secrets.token_hex(16)
        self._stream_signature = ()
        self._last_evaluated.clear()
        self._evaluation_status.clear()
        self._protection_notices.clear()
        self._cycle_entries.clear()
        self._protection_snapshot.clear()
        self._portfolio_task = None
        self._portfolio_expires = 0.0
        self._last_protection_check = None
        self._uncertain_symbols.clear()
        self.last_reconciled_at = None
        self.last_reconciliation_error = None
        self.account_snapshot_issue = None
        self._last_reconcile = datetime.min.replace(tzinfo=UTC)
        self._next_strategy_evaluation = datetime.min.replace(tzinfo=UTC)
        self._connection_failure_active = False
        self._last_connection_error_log = datetime.min.replace(tzinfo=UTC)
        self._last_insufficient_data_log.clear()
        self._last_pending_wait_log = datetime.min.replace(tzinfo=UTC)
        self._stream_limit_error_active = False
        self._abort_new_orders_for_cycle = False
        self._stream_failure_count = 0
        self._next_stream_retry_monotonic = 0.0
        self._stream_recovery_pending = False
        self._last_risk_snapshot = datetime.min.replace(tzinfo=UTC)

    async def _run_loop(self) -> None:
        await self.log("info", "engine", "交易引擎后台任务已启动")
        while not self._stop.is_set():
            try:
                await self._heartbeat()
                if self.alpaca.configured:
                    await self._sync_streams()

                    def _is_running(db) -> bool:
                        state = db.scalar(
                            select(EngineState).where(EngineState.user_id == self.user_id)
                        )
                        return state is not None and state.status == "running"

                    running = await _run_db(_is_running)
                    now = datetime.now(UTC)
                    evaluation_due = running and now >= self._next_strategy_evaluation
                    reconcile_due = now - self._last_reconcile > timedelta(
                        seconds=RECONCILE_INTERVAL_SECONDS
                    )
                    if reconcile_due:
                        await self.reconcile_orders()
                        try:
                            await self.recheck_risk_actions()
                        except Exception as exc:  # pragma: no cover - safety boundary
                            logger.warning("Risk action recheck failed: %s", exc)
                        self._last_reconcile = datetime.now(UTC)
                    if evaluation_due and await asyncio.to_thread(self._control_allows):
                        await self.evaluate_active_strategies()
                        await self._warn_evaluation_stalls()
                    elif now - self._last_risk_snapshot >= timedelta(
                        seconds=RISK_SNAPSHOT_INTERVAL_SECONDS
                    ):
                        self._last_risk_snapshot = now
                        await self._refresh_risk_equity_snapshot()
                    if reconcile_due and not self.last_reconciliation_error:
                        current_risk = await _run_db(
                            lambda db: db.scalar(
                                select(RiskSettings).where(RiskSettings.user_id == self.user_id)
                            )
                        )
                        if (
                            running
                            and current_risk
                            and getattr(current_risk, "cash_sweep_enabled", False)
                            and self._accepting_new_orders(self._alpaca_connection_status())
                        ):
                            await self._execute_cash_sweep_investment(current_risk)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - safety boundary
                logger.exception("Trading engine loop error")
                await self.log("error", "engine", f"交易引擎循环异常: {exc}")
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=self.settings.quote_interval_seconds
                )
            except TimeoutError:
                pass

    async def _heartbeat(self) -> None:
        def _update(db) -> None:
            state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
            if state:
                state.last_heartbeat = datetime.now(UTC)
                db.commit()

        await _run_db(_update)

    async def _refresh_risk_equity_snapshot(
        self,
        account: dict[str, Any] | None = None,
        positions: list[dict] | None = None,
    ) -> bool:
        """Refresh day-start equity and the intraday high independently of signals."""
        try:
            if account is None:
                clock = await asyncio.to_thread(self.alpaca.get_clock)
                if not bool(clock.get("is_open")):
                    return False
                account = await asyncio.to_thread(self.alpaca.get_account)
            if hasattr(self.alpaca, "get_account_fresh"):
                from .portfolio import account_checks

                if positions is None:
                    positions = await asyncio.to_thread(self.alpaca.get_positions)
                problems = account_checks(account, positions)
                if problems:
                    self.account_snapshot_issue = "账户快照不一致，暂停新增风险"
                    return False
                self.account_snapshot_issue = None

            def _update_equity(db) -> bool:
                state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
                if state is None:
                    return False
                self.risk.update_equity_state(account=account, state=state)
                db.commit()
                return True

            if not await _run_db(_update_equity):
                return False
            self._last_risk_snapshot = datetime.now(UTC)
            return True
        except Exception as exc:
            logger.info("Unable to refresh Alpaca risk equity snapshot: %s", type(exc).__name__)
            return False

    async def _sync_streams(self) -> None:
        def _load_symbols(db) -> list[str]:
            active = db.scalars(
                select(Strategy).where(
                    Strategy.enabled.is_(True), Strategy.owner_user_id == self.user_id
                )
            ).all()
            watchlist = db.scalars(
                select(WatchlistItem.symbol).where(WatchlistItem.user_id == self.user_id)
            ).all()
            return sorted(
                set(watchlist).union(
                    symbol
                    for strategy in active
                    for symbol in strategy.definition.get("symbols", [])
                )
            )

        symbols = await _run_db(_load_symbols)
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
        self._portfolio_expires = 0.0
        event = str(payload.get("event", "update"))
        order = payload.get("order") or {}
        if event in {"fill", "partial_fill", "filled"} and payload.get("timestamp"):
            order = {**order, "_execution_timestamp": payload["timestamp"]}
        order_id = str(order.get("id", ""))

        def _process_update(db) -> tuple[tuple[str, str] | None, str | None]:
            manual_sell_fill: tuple[str, str] | None = None
            trailing_signal_id: str | None = None
            parent = None
            record = (
                db.scalar(
                    select(OrderRecord).where(
                        OrderRecord.id == order_id, OrderRecord.user_id == self.user_id
                    )
                )
                if order_id
                else None
            )
            if order_id and (record is None or record.strategy_id is None):
                parent_id = str(order.get("parent_order_id") or "")
                parent = (
                    db.scalar(
                        select(OrderRecord).where(
                            OrderRecord.id == parent_id,
                            OrderRecord.user_id == self.user_id,
                        )
                    )
                    if parent_id
                    else None
                )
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
                        client_order_id=str(order.get("client_order_id") or f"leg-{order_id[:20]}"),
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
                client_order_id = str(order.get("client_order_id") or "")
                if not self._has_local_client_intent(db, client_order_id):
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
                order_state.observe(record, order, parent=parent.id if parent else None)
                self._apply_fill_delta(db, record, order)
                self._register_order_legs(db, record, order)
                db.commit()
                is_sweep = record.purpose == execution_scope.ROLE_CASH_EXIT
                if (
                    record.strategy_id is None
                    and not is_sweep
                    and record.side == "sell"
                    and record.filled_qty > previous_filled_qty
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
                                trailing_signal_id = record.signal_id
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
            return manual_sell_fill, trailing_signal_id

        manual_sell_fill, trailing_signal_id = await _run_db(_process_update)
        if trailing_signal_id:
            await self._submit_pending_trailing_intent(trailing_signal_id, recover_existing=False)
        if manual_sell_fill and manual_sell_fill[0]:
            symbol, trigger_order_id = manual_sell_fill
            newly_active = await asyncio.to_thread(
                self._activate_execution_incident,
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

    def _has_local_client_intent(self, db, client: str) -> bool:
        """During POST/stream races, require an exact durable intent, never a prefix alone."""
        if not client or not client.startswith("qp-"):
            return False
        intent = db.get(AuxiliaryIntent, client)
        if (
            intent
            and intent.user_id == self.user_id
            and intent.account_scope == order_state.account_scope(self.alpaca)
        ):
            return True
        reference = db.scalar(
            select(Signal.id).where(
                Signal.user_id == self.user_id,
                (Signal.payload["client_order_id"].as_string() == client)
                | (Signal.payload["trailing_stop_intent"]["client_order_id"].as_string() == client),
            )
        )
        return reference is not None

    @staticmethod
    def _order_side(order: dict[str, Any]) -> str:
        value = str(order.get("side", "")).lower()
        return "sell" if "sell" in value else "buy"

    @staticmethod
    def _chunked(
        values: list[str], chunk_size: int = RECONCILE_DB_BATCH_SIZE
    ) -> Iterator[list[str]]:
        for index in range(0, len(values), chunk_size):
            yield values[index : index + chunk_size]

    @staticmethod
    def _extract_leg_ids(raw_payload: dict[str, Any] | None) -> list[str]:
        raw = raw_payload or {}
        if isinstance(raw.get("order"), dict):
            raw = raw["order"]
        leg_ids: list[str] = []
        for leg in raw.get("legs") or []:
            if isinstance(leg, dict):
                leg_id = str(leg.get("id") or "")
                if leg_id:
                    leg_ids.append(leg_id)
        return leg_ids

    def _preload_order_records(self, db, order_ids: set[str]) -> dict[str, OrderRecord]:
        records_by_id: dict[str, OrderRecord] = {}
        if not order_ids:
            return records_by_id
        for chunk in self._chunked(sorted(order_ids)):
            for record in db.scalars(
                select(OrderRecord).where(
                    OrderRecord.user_id == self.user_id,
                    OrderRecord.id.in_(chunk),
                )
            ):
                records_by_id[record.id] = record
        return records_by_id

    def _preload_auxiliary_intents(
        self, db, records_by_id: dict[str, OrderRecord]
    ) -> dict[str, AuxiliaryIntent]:
        intents_by_client_id: dict[str, AuxiliaryIntent] = {}
        client_ids = sorted(
            {
                record.client_order_id
                for record in records_by_id.values()
                if record.purpose and record.client_order_id
            }
        )
        if not client_ids:
            return intents_by_client_id
        for chunk in self._chunked(client_ids):
            for intent in db.scalars(
                select(AuxiliaryIntent).where(
                    AuxiliaryIntent.user_id == self.user_id,
                    AuxiliaryIntent.client_order_id.in_(chunk),
                )
            ):
                intents_by_client_id[intent.client_order_id] = intent
        return intents_by_client_id

    def _historical_parents_with_legs(self, db, symbols: list[str]) -> list[OrderRecord]:
        if not symbols:
            return []
        parents: list[OrderRecord] = []
        for chunk in self._chunked(symbols):
            parents.extend(
                db.scalars(
                    select(OrderRecord).where(
                        OrderRecord.user_id == self.user_id,
                        OrderRecord.strategy_id.is_not(None),
                        OrderRecord.symbol.in_(chunk),
                        or_(
                            func.json_array_length(OrderRecord.raw, "$.legs") > 0,
                            func.json_array_length(OrderRecord.raw, "$.order.legs") > 0,
                        ),
                    )
                ).all()
            )
        return parents

    def _parent_record_for_leg(self, db, order):
        """Recover ownership from exact broker leg IDs, never from symbol alone."""
        order_id = str(order.get("id") or "")
        if not order_id:
            return None
        parents = db.scalars(
            select(OrderRecord).where(
                OrderRecord.user_id == self.user_id,
                OrderRecord.strategy_id.is_not(None),
                OrderRecord.symbol == str(order.get("symbol") or "").upper(),
            )
        ).all()
        for parent in parents:
            raw = parent.raw or {}
            raw = raw.get("order") or raw
            if any(str(leg.get("id") or "") == order_id for leg in raw.get("legs") or []):
                return parent
        return None

    def _register_order_legs(
        self,
        db,
        parent,
        order,
        *,
        records_by_id: dict[str, OrderRecord] | None = None,
        intents_by_client_id: dict[str, AuxiliaryIntent] | None = None,
    ):
        if not parent.strategy_id:
            return
        for leg in order.get("legs") or []:
            leg_id = str(leg.get("id") or "")
            if not leg_id or leg_id == parent.id:
                continue
            if records_by_id is not None:
                record = records_by_id.get(leg_id)
            else:
                record = db.scalar(
                    select(OrderRecord).where(
                        OrderRecord.id == leg_id, OrderRecord.user_id == self.user_id
                    )
                )
            if record is None:
                record = OrderRecord(
                    id=leg_id,
                    user_id=self.user_id,
                    strategy_id=parent.strategy_id,
                    signal_id=parent.signal_id,
                    client_order_id=str(leg.get("client_order_id") or f"leg-{leg_id}"),
                    symbol=str(leg.get("symbol") or parent.symbol),
                    side=self._order_side(leg),
                    order_type=str(leg.get("type") or "bracket_leg"),
                    qty=as_float(leg.get("qty")) or None,
                    status=self._order_status_str(leg),
                    filled_qty=0,
                    raw={**leg, "parent_order_id": parent.id},
                )
                db.add(record)
                db.flush()
                if records_by_id is not None:
                    records_by_id[record.id] = record
            elif record.strategy_id is None:
                # A leg update can arrive before the parent POST is persisted.
                # Exact nested broker IDs establish its owner when the parent arrives.
                record.strategy_id = parent.strategy_id
                record.signal_id = parent.signal_id
                record.filled_qty = 0.0
            if (
                record.strategy_id != parent.strategy_id
                or record.symbol.upper() != parent.symbol.upper()
            ):
                raise RuntimeError("保护子单归属与父单不一致")
            record.account_scope = parent.account_scope
            order_state.observe(record, leg, parent=parent.id)
            self._apply_fill_delta(
                db,
                record,
                leg,
                intents_by_client_id=intents_by_client_id,
            )

    def _apply_fill_delta(
        self,
        db,
        record: OrderRecord,
        order: dict[str, Any],
        *,
        intents_by_client_id: dict[str, AuxiliaryIntent] | None = None,
    ) -> None:
        if record.account_scope is None:
            record.account_scope = order_state.account_scope(self.alpaca)
        elif record.account_scope != order_state.account_scope(self.alpaca):
            raise RuntimeError("订单所属账户与当前连接不一致")
        if record.purpose and record.client_order_id:
            intent = (
                intents_by_client_id.get(record.client_order_id)
                if intents_by_client_id is not None
                else db.get(AuxiliaryIntent, record.client_order_id)
            )
            if (
                intent
                and intent.user_id == self.user_id
                and intent.account_scope == record.account_scope
                and intent.order_id == record.id
                and intent.status != record.status
            ):
                intent.status = record.status
        new_filled_qty = as_float(order.get("filled_qty"))
        if not math.isfinite(new_filled_qty) or new_filled_qty <= record.filled_qty:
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
            db.flush()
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
        is_leg = bool(order_state.parent_id(record))
        entry_side = "sell" if signal is not None and signal.action == "short" else "buy"
        if (
            first_fill
            and not is_leg
            and signal is not None
            and signal.action in ENTRY_ACTIONS
            and record.side == entry_side
        ):
            # One filled entry order is one entry, however many partial fills it has.
            position.entry_count = (
                1 if abs(previous_qty) < 1e-9 else (position.entry_count or 0) + 1
            )
            last_entry_time = order_state.parse_time(position.last_entry_bar)
            signal_bar_time = order_state.parse_time(signal.bar_timestamp)
            if (
                not position.last_entry_bar
                or last_entry_time is None
                or (signal_bar_time is not None and last_entry_time <= signal_bar_time)
            ):
                position.last_entry_bar = signal.bar_timestamp
                position.last_entry_fill_at = record.execution_at or order_state.parse_time(
                    order.get("filled_at") or order.get("_execution_timestamp")
                )
        if abs(position.qty) < 1e-9:
            position.entry_count = 0

    @staticmethod
    def _record_is_short(db, record: OrderRecord) -> bool:
        if not record.signal_id:
            return False
        signal = db.get(Signal, record.signal_id)
        return signal is not None and signal.action in SHORT_ACTIONS

    def _load_strategy_evaluation_state(self, strategy_id: str) -> StrategyEvaluationState:
        with SessionLocal() as db:
            unresolved_raw = db.scalars(
                select(Signal.symbol).where(
                    Signal.user_id == self.user_id,
                    Signal.strategy_id == strategy_id,
                    Signal.status.in_(UNRESOLVED_ORDER_STATUSES),
                )
            ).all()
            position_rows = db.scalars(
                select(StrategyPosition).where(
                    StrategyPosition.user_id == self.user_id,
                    StrategyPosition.strategy_id == strategy_id,
                )
            ).all()
        unresolved_symbols: set[str] = set()
        for item in unresolved_raw:
            unresolved_symbols.add(str(item).upper())
            if is_option_symbol(item):
                unresolved_symbols.add(underlying_of(item))
        positions_by_symbol: dict[str, list[StrategyPosition]] = defaultdict(list)
        option_positions_by_underlying: dict[str, list[StrategyPosition]] = defaultdict(list)
        for row in position_rows:
            positions_by_symbol[row.symbol.upper()].append(row)
            if is_option_symbol(row.symbol):
                option_positions_by_underlying[underlying_of(row.symbol)].append(row)
        return StrategyEvaluationState(
            unresolved_symbols=unresolved_symbols,
            positions_by_symbol=dict(positions_by_symbol),
            option_positions_by_underlying=dict(option_positions_by_underlying),
        )

    def _owned_qty(
        self,
        strategy_id: str,
        symbol: str,
        *,
        state: StrategyEvaluationState | None = None,
    ) -> float:
        if state is not None:
            rows = state.positions_by_symbol.get(symbol.upper(), ())
            position = (
                next((row for row in rows if row.symbol == symbol), rows[0]) if rows else None
            )
            return max(0.0, position.qty if position else 0.0)
        with SessionLocal() as db:
            position = db.scalar(
                select(StrategyPosition).where(
                    StrategyPosition.user_id == self.user_id,
                    StrategyPosition.strategy_id == strategy_id,
                    StrategyPosition.symbol == symbol,
                )
            )
            return max(0.0, position.qty if position else 0.0)

    def _owned_short_qty(
        self,
        strategy_id: str,
        symbol: str,
        *,
        state: StrategyEvaluationState | None = None,
    ) -> float:
        if state is not None:
            rows = state.positions_by_symbol.get(symbol.upper(), ())
            position = (
                next((row for row in rows if row.symbol == symbol), rows[0]) if rows else None
            )
            return max(0.0, -(position.qty if position else 0.0))
        with SessionLocal() as db:
            position = db.scalar(
                select(StrategyPosition).where(
                    StrategyPosition.user_id == self.user_id,
                    StrategyPosition.strategy_id == strategy_id,
                    StrategyPosition.symbol == symbol,
                )
            )
            return max(0.0, -(position.qty if position else 0.0))

    def _owned_option_contracts(
        self,
        strategy_id: str,
        underlying: str,
        *,
        state: StrategyEvaluationState | None = None,
    ) -> dict[str, float]:
        """Contracts this strategy holds for one underlying (ledger only)."""
        if state is not None:
            rows = state.option_positions_by_underlying.get(underlying.upper(), ())
            return {row.symbol.upper(): row.qty for row in rows if row.qty > 0}
        with SessionLocal() as db:
            rows = list(
                db.scalars(
                    select(StrategyPosition).where(
                        StrategyPosition.user_id == self.user_id,
                        StrategyPosition.strategy_id == strategy_id,
                        StrategyPosition.qty > 0,
                    )
                ).all()
            )
        return {
            row.symbol.upper(): row.qty
            for row in rows
            if is_option_symbol(row.symbol) and underlying_of(row.symbol) == underlying.upper()
        }

    @staticmethod
    def _order_status_str(order: dict[str, Any]) -> str:
        raw = order.get("status")
        if raw is not None and hasattr(raw, "value"):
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
        positions = await asyncio.to_thread(reader)
        if not isinstance(positions, list):
            raise AlpacaTransientError("券商未返回持仓列表")
        seen = set()
        for row in positions:
            symbol = str(row.get("symbol") or "").strip().upper() if isinstance(row, dict) else ""
            if (
                not symbol
                or symbol in seen
                or not math.isfinite(as_float(row.get("qty"), math.nan))
            ):
                raise AlpacaTransientError("券商持仓快照缺少数量、标的或存在重复记录")
            seen.add(symbol)
        return positions

    async def _fresh_open_orders(self) -> list[dict[str, Any]]:
        reader = getattr(self.alpaca, "get_open_orders_fresh", None)
        orders = (
            await asyncio.to_thread(reader)
            if reader is not None
            else await asyncio.to_thread(self.alpaca.get_orders, "open")
        )
        if not isinstance(orders, list):
            raise AlpacaTransientError("券商未返回开放订单列表")
        if len(orders) >= 500 and getattr(self.alpaca, "broker_name", "") == "alpaca":
            raise AlpacaTransientError("开放订单达到查询上限，无法核实完整委托")
        flat = await self._with_held_sibling_legs(orders)
        for row in flat:
            if self._order_is_terminal(row):
                continue
            qty = as_float(row.get("qty"), math.nan)
            filled = as_float(row.get("filled_qty", 0), math.nan)
            if (
                not row.get("symbol")
                or self._order_side(row) not in {"buy", "sell"}
                or not math.isfinite(filled)
                or filled < 0
                or (not math.isfinite(qty) or qty <= 0 or filled > qty + 1e-6)
                and not (self._order_side(row) == "buy" and as_float(row.get("notional")) > 0)
            ):
                raise AlpacaTransientError("开放委托数量或标的无法核实")
        return flat

    @classmethod
    def _reserved_qty(
        cls,
        orders: list[dict[str, Any]],
        symbol: str,
        *,
        side: str,
        parent_side: str,
        exclude_client_order_id: str = "",
        track_oco_siblings: bool = False,
    ) -> float:
        groups: dict[str, float] = {}
        group_filled: dict[str, float] = defaultdict(float)
        group_size: dict[str, float] = {}
        normalized = symbol.upper()
        flattened = cls._flatten_orders(orders)
        by_id = {str(order.get("id")): order for order in flattened}
        for order in flattened:
            if cls._order_side(order) != side:
                continue
            if str(order.get("symbol", "")).upper() != normalized:
                continue
            parent_id = str(order.get("parent_order_id") or "")
            order_identity = str(order.get("id") or order.get("client_order_id") or id(order))
            if (
                track_oco_siblings
                and not parent_id
                and str(order.get("order_class", "")).lower().split(".")[-1] == "oco"
            ):
                # OCO's top-level take-profit is itself a sell, unlike bracket's
                # buy parent. It and the nested stop consume the same shares.
                parent_id = order_identity
            group = f"parent:{parent_id}" if parent_id else f"single:{order_identity}"
            if track_oco_siblings and parent_id:
                # Sibling legs share one quantity: a fill on one leg shrinks what the
                # other can still sell, even while its own remaining is not yet updated.
                group_filled[group] += as_float(order.get("filled_qty"))
                group_size[group] = max(group_size.get(group, 0.0), as_float(order.get("qty")))
            if cls._order_is_terminal(order):
                continue
            parent = by_id.get(str(order.get("parent_order_id") or ""))
            if cls._order_status_str(order) == "held" and order.get("_unfilled_parent"):
                continue
            if (
                cls._order_status_str(order) == "held"
                and parent
                and cls._order_side(parent) == parent_side
                and str(parent.get("order_class", "")).lower().split(".")[-1] in {"bracket", "oto"}
                and not cls._order_is_terminal(parent)
                and as_float(parent.get("filled_qty")) < as_float(parent.get("qty"))
            ):
                # Conditional exits cannot activate before the parent entry fills.
                # Unknown held orders are still reserved conservatively.
                continue
            if (
                exclude_client_order_id
                and str(order.get("client_order_id") or "") == exclude_client_order_id
            ):
                continue
            remaining = max(
                0.0,
                as_float(order.get("qty")) - as_float(order.get("filled_qty")),
            )
            if remaining <= 0:
                continue
            groups[group] = max(groups.get(group, 0.0), remaining)
        if not track_oco_siblings:
            return sum(groups.values())
        return sum(
            # A sibling still open after a complete fill must be reserved
            # until its terminal status has been verified.
            min(value, group_size[group] - group_filled[group])
            if group in group_size and group_size[group] > group_filled[group]
            else value
            for group, value in groups.items()
        )

    @classmethod
    def _reserved_sell_qty(
        cls,
        orders: list[dict[str, Any]],
        symbol: str,
        *,
        exclude_client_order_id: str = "",
    ) -> float:
        return cls._reserved_qty(
            orders,
            symbol,
            side="sell",
            parent_side="buy",
            exclude_client_order_id=exclude_client_order_id,
            track_oco_siblings=True,
        )

    async def _verify_long_only_sell_capacity(
        self,
        symbol: str,
        intended_qty: float,
        client_order_id: str,
        *,
        strategy_id: str | None = None,
    ) -> None:
        started_at = datetime.now(UTC).isoformat()
        try:
            positions = await self._fresh_positions()
            positions_at = datetime.now(UTC).isoformat()
            open_orders = await self._fresh_open_orders()
        except Exception as exc:
            raise AlpacaTransientError("无法取得最新持仓和开放订单，已阻止卖单提交") from exc
        actual_qty = self._position_qty(positions, symbol)
        reserved_qty = self._reserved_sell_qty(
            open_orders,
            symbol,
            exclude_client_order_id=client_order_id,
        )

        def _check_sell_capacity() -> None:
            if actual_qty < -1e-6:
                reason = "券商账户已出现空头持仓，禁止继续卖出"
            elif not math.isfinite(intended_qty) or intended_qty <= 0:
                reason = "待提交卖单数量无效"
            elif (
                any(row.get("_group_unknown") for row in open_orders if row.get("symbol") == symbol)
                or self._ledger_by_symbol(symbol)[0].get(symbol, 0) > actual_qty + 1e-6
                or (
                    strategy_id
                    and (
                        intended_qty > self._owned_qty(strategy_id, symbol) + 1e-6
                        or not self._control_allows(strategy_id)
                    )
                )
            ):
                raise AlpacaTransientError("持仓归属、保护组或交易状态待核实，暂缓卖出")
            elif reserved_qty + intended_qty > max(actual_qty, 0.0) + 1e-6:
                reason = "卖单数量与其他开放卖单合计超过实际多头持仓"
            else:
                return
            self._activate_execution_incident(
                symbol,
                reason,
                details={
                    **self._incident_snapshot_details(
                        symbol,
                        positions,
                        open_orders,
                        snapshot_started_at=started_at,
                        positions_observed_at=positions_at,
                        orders_observed_at=datetime.now(UTC).isoformat(),
                    ),
                    "source": "pre_submit_sell_capacity",
                    "actual_qty": actual_qty,
                    "reserved_sell_qty": reserved_qty,
                    "intended_qty": intended_qty,
                },
            )
            raise LongOnlyInvariantError(symbol, reason)

        await asyncio.to_thread(_check_sell_capacity)

    @classmethod
    def _reserved_cover_qty(
        cls,
        orders: list[dict[str, Any]],
        symbol: str,
        *,
        exclude_client_order_id: str = "",
    ) -> float:
        """Open buy quantity that would cover a short (mirror of _reserved_sell_qty)."""
        return cls._reserved_qty(
            orders,
            symbol,
            side="buy",
            parent_side="sell",
            exclude_client_order_id=exclude_client_order_id,
            track_oco_siblings=False,
        )

    @classmethod
    def _short_entry_sell_qty(cls, orders: list[dict[str, Any]], symbol: str) -> float:
        """Remaining quantity of open QuantPilot short-sale entries."""
        total = 0.0
        for order in cls._flatten_orders(orders):
            if (
                str(order.get("symbol", "")).upper() == symbol.upper()
                and cls._order_side(order) == "sell"
                and not cls._order_is_terminal(order)
                and not order.get("parent_order_id")
                and (
                    str(order.get("client_order_id") or "").startswith("qp-x-")
                    or order.get("_entry")
                )
            ):
                total += max(0.0, as_float(order.get("qty")) - as_float(order.get("filled_qty")))
        return total

    def _ledger_by_symbol(
        self, symbol: str | None = None
    ) -> tuple[dict[str, float], dict[str, float]]:
        """(long, short) strategy-owned quantities by symbol; shorts are positive magnitudes."""
        with SessionLocal() as db:
            statement = select(StrategyPosition).where(
                StrategyPosition.user_id == self.user_id, StrategyPosition.qty != 0
            )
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
        started_at = datetime.now(UTC).isoformat()
        try:
            positions = await self._fresh_positions()
            positions_at = datetime.now(UTC).isoformat()
            open_orders = await self._fresh_open_orders()
        except Exception as exc:
            raise AlpacaTransientError(message) from exc
        return (
            positions,
            open_orders,
            {
                "snapshot_started_at": started_at,
                "positions_observed_at": positions_at,
                "orders_observed_at": datetime.now(UTC).isoformat(),
            },
        )

    def _raise_short_incident(
        self, symbol, reason, positions, open_orders, times, source, **extra
    ) -> None:
        self._activate_execution_incident(
            symbol,
            reason,
            details={
                **self._incident_snapshot_details(symbol, positions, open_orders, **times),
                "source": source,
                **extra,
            },
        )
        raise LongOnlyInvariantError(symbol, reason)

    async def _verify_short_entry_capacity(self, symbol: str, intended_qty: float) -> None:
        """Right before a short sale: the account short must be fully owned by strategies, never mixed with a long."""
        positions, open_orders, times = await self._fresh_capacity_snapshot(
            "无法取得最新持仓和开放订单，已阻止做空卖单提交"
        )
        actual = self._position_qty(positions, symbol)

        def _check_short_entry_capacity() -> None:
            long_owned, short_owned = self._ledger_by_symbol(symbol)
            if intended_qty <= 0 or intended_qty != math.floor(intended_qty):
                raise LongOnlyInvariantError(symbol, "做空数量必须是正整数股")
            if actual > 1e-6 or long_owned.get(symbol.upper(), 0.0) > 1e-6:
                # A long holding is not a breach; selling into it would close it instead of opening a short.
                raise LongOnlyInvariantError(symbol, "该标的存在多头持仓，已取消做空卖单")
            if -actual > short_owned.get(symbol.upper(), 0.0) + 1e-6:
                self._raise_short_incident(
                    symbol,
                    "券商空头数量超过策略归属，禁止继续做空",
                    positions,
                    open_orders,
                    times,
                    "pre_submit_short_capacity",
                    actual_qty=actual,
                    owned_short_qty=short_owned.get(symbol.upper(), 0.0),
                    intended_qty=intended_qty,
                )

        await asyncio.to_thread(_check_short_entry_capacity)

    async def _verify_cover_capacity(
        self,
        symbol: str,
        intended_qty: float,
        client_order_id: str,
        *,
        strategy_id: str | None = None,
    ) -> None:
        """Right before buy-to-cover: never buy more than the actual short (no flip to long)."""
        positions, open_orders, times = await self._fresh_capacity_snapshot(
            "无法取得最新持仓和开放订单，已阻止平空买单提交"
        )
        actual = self._position_qty(positions, symbol)
        reserved = self._reserved_cover_qty(
            open_orders, symbol, exclude_client_order_id=client_order_id
        )

        def _check_cover_capacity() -> None:
            if actual > 1e-6:
                reason = "做空标的出现券商多头持仓，禁止继续买入"
            elif not math.isfinite(intended_qty) or intended_qty <= 0:
                reason = "待提交平空买单数量无效"
            elif reserved + intended_qty > max(-actual, 0.0) + 1e-6:
                reason = "平空买单与其他开放买单合计超过实际空头"
            elif (
                abs(self._ledger_by_symbol(symbol)[1].get(symbol, 0) + actual) > 1e-6
                or any(
                    row.get("_group_unknown") for row in open_orders if row.get("symbol") == symbol
                )
                or (
                    strategy_id
                    and (
                        intended_qty > self._owned_short_qty(strategy_id, symbol) + 1e-6
                        or not self._control_allows(strategy_id)
                    )
                )
            ):
                raise AlpacaTransientError("空头归属、保护组或交易状态待核实，暂缓回补")
            else:
                return
            self._raise_short_incident(
                symbol,
                reason,
                positions,
                open_orders,
                times,
                "pre_submit_cover_capacity",
                actual_qty=actual,
                reserved_cover_qty=reserved,
                intended_qty=intended_qty,
            )

        await asyncio.to_thread(_check_cover_capacity)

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
        now = datetime.now(UTC)
        details = {**(details or {}), "triggered_at": now.isoformat()}
        with SessionLocal() as db:
            owned_rows = db.scalars(
                select(StrategyPosition).where(
                    StrategyPosition.user_id == self.user_id,
                    StrategyPosition.symbol == normalized,
                    StrategyPosition.qty != 0,
                )
            ).all()
            details["owned_qty"] = sum(row.qty for row in owned_rows)
            details["owned_breakdown"] = {row.strategy_id: row.qty for row in owned_rows}
            details["destructive"] = destructive
            incident = db.scalar(
                select(ExecutionIncident).where(
                    ExecutionIncident.user_id == self.user_id,
                    ExecutionIncident.symbol == normalized,
                )
            )
            newly_active = incident is None or incident.status != "active"
            if incident is not None and newly_active:
                db.add(
                    EventLog(
                        user_id=self.user_id,
                        level="info",
                        category="risk",
                        message=f"{normalized} 历史隔离已归档",
                        details={
                            "previous": incident.details,
                            "reason": incident.reason,
                            "trigger_order_id": incident.trigger_order_id,
                        },
                    )
                )
            if (
                incident is not None
                and not newly_active
                and (incident.details or {}).get("destructive")
            ):
                self._abort_new_orders_for_cycle = True
                return False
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
                incident.trigger_order_id = trigger_order_id
                incident.details = details
                incident.resolved_at = None
                incident.updated_at = now
            state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
            if state is not None:
                auto_resume = state.status == "running" or str(state.reason or "").startswith(
                    HOLD_REASON_PREFIX
                )
                incident.details = {**details, "auto_resume": auto_resume and not destructive}
                if auto_resume:
                    state.status = "paused"
                    state.reason = (
                        f"执行安全隔离：{normalized} {reason}"
                        if destructive
                        else f"{HOLD_REASON_PREFIX}{normalized} {reason}"
                    )
            if details.get("snapshot_completed_at"):
                db.add(
                    EventLog(
                        user_id=self.user_id,
                        level="critical",
                        category="risk",
                        message=f"{normalized} 执行安全隔离快照：{reason}",
                        details=details,
                    )
                )
            db.commit()
        self._abort_new_orders_for_cycle = True
        return newly_active

    def _containment_targets(
        self, symbol: str, positions: list[dict], orders: list[dict]
    ) -> dict[str, dict]:
        """Keep safe exits. Cancel owned entries and the excess exit groups only."""
        roles, owners, _ = self._known_order_roles()
        targets: dict[str, dict] = {}
        groups = defaultdict(list)
        for row in orders:
            if str(row.get("symbol", "")).upper() != symbol or self._order_is_terminal(row):
                continue
            key = str(row.get("id") or "")
            parent = str(row.get("parent_order_id") or "")
            if not key or (
                key not in owners
                and parent not in owners
                and roles.get(key)
                not in {execution_scope.ROLE_CASH_ENTRY, execution_scope.ROLE_CASH_EXIT}
            ):
                continue
            role = execution_scope.order_role(row, roles)
            if execution_scope.cancel_on_halt(role):
                targets[key] = row
            else:
                groups[parent or key].append(row)
        actual = self._position_qty(positions, symbol)

        def priority(group):
            return (
                any(
                    execution_scope.order_role(row, roles) == execution_scope.ROLE_PROTECTIVE
                    for row in group
                ),
                str(group[0].get("id")),
            )

        for group in sorted(groups.values(), key=priority):
            remaining = [row for row in orders if str(row.get("id")) not in targets]
            if self._order_side(group[0]) == "sell":
                excess = self._reserved_sell_qty(remaining, symbol) > max(0, actual) + 1e-6
            else:
                excess = self._reserved_cover_qty(remaining, symbol) > max(0, -actual) + 1e-6
            if excess:
                targets.update({str(row["id"]): row for row in group})
        return targets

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
                reason = self._short_violation(
                    symbol, actual_qty, owned_qty, short_owned, open_orders
                )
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

    def _short_violation(
        self,
        symbol: str,
        actual_qty: float,
        long_owned: float,
        short_owned: float,
        open_orders: list[dict[str, Any]],
    ) -> str:
        short_actual = max(0.0, -actual_qty)
        other_sells = self._reserved_sell_qty(open_orders, symbol) - self._short_entry_sell_qty(
            open_orders, symbol
        )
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
            flat = self._flatten_orders(orders)
            order_ids: set[str] = set()
            for row in flat:
                if row.get("id"):
                    order_ids.add(str(row["id"]))
                for leg_id in self._extract_leg_ids(row):
                    order_ids.add(leg_id)
            by_id = self._preload_order_records(db, order_ids)
            intents_by_client_id = self._preload_auxiliary_intents(db, by_id)
            for order in flat:
                record = by_id.get(str(order.get("id") or ""))
                if record is not None:
                    if (
                        not record.strategy_id
                        and record.side == "sell"
                        and record.purpose != execution_scope.ROLE_CASH_EXIT
                        and as_float(order.get("filled_qty")) > record.filled_qty
                    ):
                        external_fills[record.symbol] = record.id
                    order_state.observe(record, order)
                    self._apply_fill_delta(
                        db,
                        record,
                        order,
                        intents_by_client_id=intents_by_client_id,
                    )
                    if order.get("legs") and record.strategy_id:
                        self._register_order_legs(
                            db,
                            record,
                            order,
                            records_by_id=by_id,
                            intents_by_client_id=intents_by_client_id,
                        )
            db.commit()
        return external_fills

    def _recent_owned_fill_qty(self, symbol: str, orders: list[dict[str, Any]], side: str) -> float:
        now = datetime.now(UTC)
        total = 0.0
        with SessionLocal() as db:
            for order in self._flatten_orders(orders):
                if (
                    str(order.get("symbol", "")).upper() != symbol
                    or self._order_side(order) != side
                    or as_float(order.get("filled_qty")) <= 0
                ):
                    continue
                seen = self._payload_datetime(order.get("filled_at") or order.get("updated_at"))
                if seen is None or (now - seen).total_seconds() > ENTRY_FILL_LAG_WINDOW_SECONDS:
                    continue
                record = db.scalar(
                    select(OrderRecord).where(
                        OrderRecord.user_id == self.user_id,
                        OrderRecord.id == str(order.get("id") or ""),
                    )
                )
                if record is not None and record.strategy_id:
                    total += as_float(order.get("filled_qty"))
        return total

    def _possible_entry_snapshot_race(
        self,
        symbol: str,
        positions: list[dict[str, Any]],
        open_orders: list[dict[str, Any]],
        observed_orders: list[dict[str, Any]],
    ) -> bool:
        """A just-filled tracked buy can reach the ledger before the position endpoint."""
        actual = self._position_qty(positions, symbol)
        _long, short_owned = self._ledger_by_symbol(symbol)
        if short_owned.get(symbol, 0.0) > 1e-6:
            # Same lag for a just-filled short sale: the owned short leads the position endpoint.
            gap = short_owned[symbol] - max(0.0, -actual)
            return (
                actual <= 1e-6
                and gap > 1e-6
                and gap <= self._recent_owned_fill_qty(symbol, observed_orders, "sell") + 1e-6
            )
        if actual < -1e-6 or self._reserved_sell_qty(open_orders, symbol) > max(actual, 0.0) + 1e-6:
            return False
        with SessionLocal() as db:
            owned = sum(
                db.scalars(
                    select(StrategyPosition.qty).where(
                        StrategyPosition.user_id == self.user_id,
                        StrategyPosition.symbol == symbol,
                        StrategyPosition.qty > 0,
                    )
                ).all()
            )
        gap = owned - actual
        return (
            gap > 1e-6 and gap <= self._recent_owned_fill_qty(symbol, observed_orders, "buy") + 1e-6
        )

    def _incident_snapshot_details(
        self,
        symbol: str,
        positions: list[dict[str, Any]],
        orders: list[dict[str, Any]],
        **observation_times: Any,
    ) -> dict[str, Any]:
        return {
            **observation_times,
            "snapshot_completed_at": datetime.now(UTC).isoformat(),
            "actual_qty": self._position_qty(positions, symbol),
            "reserved_sell_qty": self._reserved_sell_qty(orders, symbol),
            "open_orders": [
                {
                    **{
                        key: order.get(key)
                        for key in (
                            "id",
                            "parent_order_id",
                            "side",
                            "status",
                            "qty",
                            "filled_qty",
                            "order_class",
                            "submitted_at",
                            "updated_at",
                            "filled_at",
                            "canceled_at",
                        )
                    },
                    "remaining_qty": max(
                        0.0, as_float(order.get("qty")) - as_float(order.get("filled_qty"))
                    ),
                }
                for order in self._flatten_orders(orders)
                if str(order.get("symbol", "")).upper() == symbol
                and self._order_side(order) == "sell"
                and not self._order_is_terminal(order)
            ],
        }

    async def _audit_reconciliation_snapshot(
        self, recent_orders: list[dict[str, Any]], all_orders_observed_at: str
    ) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
        history: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._uncertain_symbols.clear()
        for attempt in range(INVARIANT_SNAPSHOT_ATTEMPTS):
            started_at = datetime.now(UTC).isoformat()
            if attempt:
                # Also recover an exit that became terminal between the initial
                # all-orders read and the position read (it is no longer open).
                recent_orders = self._flatten_orders(
                    await asyncio.to_thread(self.alpaca.get_orders, "all")
                )
                all_orders_observed_at = datetime.now(UTC).isoformat()
            open_orders = await self._fresh_open_orders()
            orders_at = datetime.now(UTC).isoformat()
            positions = await self._fresh_positions()
            positions_at = datetime.now(UTC).isoformat()
            observed_orders = self._flatten_orders(open_orders + recent_orders)
            observed_by_id = {str(order.get("id") or ""): order for order in observed_orders}
            # Restrict reservations to the open inventory, but retain a newer
            # cumulative fill/terminal status from the other broker observation.
            open_orders = [
                observed_by_id.get(str(order.get("id") or ""), order) for order in open_orders
            ]
            groups = {
                order["parent_order_id"] for order in open_orders if order.get("parent_order_id")
            }
            open_orders = self._flatten_orders(
                open_orders
                + [
                    order
                    for order in observed_orders
                    if order.get("parent_order_id") in groups
                    and as_float(order.get("filled_qty")) > 0
                ]
            )
            external_fills = await asyncio.to_thread(self._sync_audit_fills, observed_orders)
            violations = await asyncio.to_thread(
                self._audit_long_only_invariants, positions, open_orders
            )
            violations.update(
                {
                    symbol: "REST 对账检测到未由 QuantPilot 跟踪的卖出增量"
                    for symbol in external_fills
                }
            )
            details = {}
            race_candidates = [symbol for symbol in violations if symbol not in external_fills]
            if race_candidates:

                def _find_entry_lag(
                    candidates: list[str],
                    snap_positions: list[dict[str, Any]],
                    snap_open_orders: list[dict[str, Any]],
                    snap_observed_orders: list[dict[str, Any]],
                ) -> set[str]:
                    return {
                        symbol
                        for symbol in candidates
                        if self._possible_entry_snapshot_race(
                            symbol, snap_positions, snap_open_orders, snap_observed_orders
                        )
                    }

                entry_lag = await asyncio.to_thread(
                    _find_entry_lag, race_candidates, positions, open_orders, observed_orders
                )
            else:
                entry_lag = set()
            for symbol in violations:
                snapshot = self._incident_snapshot_details(
                    symbol,
                    positions,
                    open_orders,
                    snapshot_started_at=started_at,
                    orders_observed_at=orders_at,
                    positions_observed_at=positions_at,
                    all_orders_observed_at=all_orders_observed_at,
                )
                history[symbol].append(snapshot)
                details[symbol] = {
                    **snapshot,
                    "snapshot_attempts": attempt + 1,
                    "snapshot_history": history[symbol],
                }
                if symbol in external_fills:
                    details[symbol]["external_order_id"] = external_fills[symbol]
                if symbol in entry_lag:
                    details[symbol]["kind"] = "entry_fill_lag"
            # Only broker evidence acts on one read: an untracked sell fill or a
            # short in a long-only symbol. Anything else can be two REST reads
            # racing a fill, or one incomplete read, so it must persist on every
            # re-read and survive the single-symbol position check.
            hard = {
                symbol: reason
                for symbol, reason in violations.items()
                if symbol in external_fills or reason == BROKER_SHORT_REASON
            }
            if hard:
                for symbol in hard:
                    details[symbol].pop("kind", None)
                return hard, details
            self._protection_snapshot = await asyncio.to_thread(
                self.protection_status, open_orders, positions
            )
            self._last_protection_check = datetime.now(UTC)
            if not violations:
                return {}, details
            if attempt == INVARIANT_SNAPSHOT_ATTEMPTS - 1:
                for symbol in violations:
                    if len(history[symbol]) < INVARIANT_SNAPSHOT_ATTEMPTS:
                        details[symbol]["kind"] = "snapshot_uncertain"
                return await self._confirm_with_symbol_positions(
                    violations, details, positions, open_orders
                ), details
            # Caller holds the submission lock: no new orders during ambiguity.
            await asyncio.sleep(INVARIANT_SNAPSHOT_RETRY_DELAYS[attempt])
        raise AssertionError("unreachable")

    async def _confirm_with_symbol_positions(
        self,
        violations: dict[str, str],
        details: dict[str, dict[str, Any]],
        positions: list[dict],
        open_orders: list[dict],
    ) -> dict[str, str]:
        """Check every invariant against the independent symbol observation."""
        reader = getattr(self.alpaca, "get_position_qty", None)
        if reader is None:
            for symbol, reason in violations.items():
                if reason == OWNED_EXCEEDS_REASON and not self._position_qty(positions, symbol):
                    details[symbol].update(
                        kind="snapshot_uncertain", independent_check="not_supported"
                    )
            return violations
        confirmed = {}
        for symbol in violations:
            try:
                quantity = float(await asyncio.to_thread(reader, symbol))
                if not math.isfinite(quantity):
                    raise ValueError("invalid position")
            except Exception as exc:
                details[symbol].update(kind="snapshot_uncertain", lookup_error=type(exc).__name__)
                confirmed[symbol] = "单标的持仓暂不可核实，等待对账"
                continue
            details[symbol]["symbol_endpoint_qty"] = quantity
            corrected = [row for row in positions if str(row.get("symbol")).upper() != symbol]
            corrected.append({"symbol": symbol, "qty": quantity})
            current = (
                await asyncio.to_thread(self._audit_long_only_invariants, corrected, open_orders)
            ).get(symbol)
            if current:
                confirmed[symbol] = current
                if current in {BROKER_SHORT_REASON, RESERVED_EXCEEDS_REASON}:
                    details[symbol].pop("kind", None)
            else:
                await self.log(
                    "warning",
                    "risk",
                    f"{symbol} 持仓列表与单标的读数冲突，独立核对通过，本轮跳过新增订单",
                    details[symbol],
                )
                self._abort_new_orders_for_cycle = True
                self._uncertain_symbols.add(symbol)
        return confirmed

    def _hold_incidents(self) -> list[ExecutionIncident]:
        with SessionLocal() as db:
            return [
                row
                for row in db.scalars(
                    select(ExecutionIncident).where(
                        ExecutionIncident.user_id == self.user_id,
                        ExecutionIncident.status == "active",
                    )
                ).all()
                if (row.details or {}).get("destructive") is False
            ]

    async def _resolve_ownership_lag_holds(self) -> None:
        """Auto-confirm non-destructive holds from fresh broker data, or escalate."""
        holds = await asyncio.to_thread(self._hold_incidents)
        if not holds:
            return
        positions = await self._fresh_positions()
        open_orders = await self._fresh_open_orders()
        confirm_positions = await self._fresh_positions()
        confirm_orders = await self._fresh_open_orders()
        violations = await asyncio.to_thread(
            self._audit_long_only_invariants, positions, open_orders
        )
        confirm = await asyncio.to_thread(
            self._audit_long_only_invariants, confirm_positions, confirm_orders
        )
        uncertain = set(self._uncertain_symbols)
        for held in holds:
            symbol = held.symbol
            listed = self._position_qty(positions, symbol)
            if abs(listed - self._position_qty(confirm_positions, symbol)) > 1e-6:
                uncertain.add(symbol)
            reader = getattr(self.alpaca, "get_position_qty", None)
            if (held.details or {}).get("lookup_error") and reader is None:
                uncertain.add(symbol)
            if reader:
                try:
                    qty = float(await asyncio.to_thread(reader, symbol))
                    if not math.isfinite(qty) or abs(qty - listed) > 1e-6:
                        uncertain.add(symbol)
                except Exception:
                    uncertain.add(symbol)
        now = datetime.now(UTC)
        recoverable = all((held.details or {}).get("auto_resume", False) for held in holds)
        held_ids = [held.id for held in holds]

        def _update_holds(db) -> tuple[list[str], list[str], bool]:
            recovered: list[str] = []
            escalated: list[str] = []
            for held_id in held_ids:
                incident = db.get(ExecutionIncident, held_id)
                if (
                    not incident
                    or incident.status != "active"
                    or (incident.details or {}).get("destructive")
                ):
                    continue
                details = dict(incident.details or {})
                created = self._payload_datetime(details.get("triggered_at")) or now
                if (
                    incident.symbol not in violations
                    and incident.symbol not in confirm
                    and incident.symbol not in uncertain
                    and not self._unsettled_action(db)
                ):
                    incident.status = "contained"
                    incident.resolved_at = now
                    incident.details = {
                        **details,
                        "resolution": "auto_recovered_consistent",
                        "recovered_at": now.isoformat(),
                        "recovery_actual_qty": self._position_qty(
                            confirm_positions, incident.symbol
                        ),
                    }
                    recovered.append(incident.symbol)
                elif (now - created).total_seconds() >= OWNERSHIP_LAG_ESCALATE_SECONDS:
                    incident.reason = f"{OWNERSHIP_LAG_REASON}超过{OWNERSHIP_LAG_ESCALATE_SECONDS // 60}分钟，转为安全隔离"
                    incident.details = {
                        **details,
                        "destructive": True,
                        "escalated_at": now.isoformat(),
                        "auto_resume": False,
                    }
                    escalated.append(incident.symbol)
            db.flush()
            state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
            remaining = db.scalar(
                select(ExecutionIncident.id).where(
                    ExecutionIncident.user_id == self.user_id, ExecutionIncident.status == "active"
                )
            )
            unresolved = self._unsettled_action(db)
            resumed = bool(
                recovered
                and recoverable
                and remaining is None
                and not violations
                and not confirm
                and not unresolved
                and state is not None
                and state.status == "paused"
                and str(state.reason or "").startswith(HOLD_REASON_PREFIX)
            )
            if resumed:
                state.status = "running"
                state.reason = "执行安全核对通过：券商持仓已与策略归属一致，自动恢复"
            elif (
                escalated
                and state is not None
                and str(state.reason or "").startswith(HOLD_REASON_PREFIX)
            ):
                state.reason = f"执行安全隔离：{'、'.join(escalated)} 持仓长时间与策略归属不一致"
            db.commit()
            return recovered, escalated, resumed

        async with self._control_lock:
            recovered, escalated, resumed = await _run_db(_update_holds)
            if resumed or escalated:
                self._bump_control_epoch()
        for symbol in recovered:
            await self.log("warning", "risk", f"{symbol} 成交后持仓已追平，执行安全核对自动通过")
        if resumed:
            await self.log("info", "engine", "交易引擎已自动恢复：执行安全核对通过")
            await websocket_manager.broadcast(self.user_id, "engine", {"status": "running"})
        for symbol in escalated:
            await self.log(
                "critical", "risk", f"{symbol} 持仓长时间未追平，已转为安全隔离，需人工确认"
            )

    async def _contain_active_execution_incidents(self) -> bool:
        def _active_non_held() -> tuple[list[str], bool]:
            held = {row.symbol for row in self._hold_incidents()}
            active_symbols = self._active_incident_symbols()
            return [symbol for symbol in active_symbols if symbol not in held], not active_symbols

        symbols, no_active = await asyncio.to_thread(_active_non_held)
        if not symbols or not self.alpaca.configured:
            return no_active
        contained: list[str] = []
        async with self._submission_freeze_lock:
            started_at = datetime.now(UTC).isoformat()
            open_orders: list[dict[str, Any]] = []
            positions: list[dict[str, Any]] = []
            orders_at = started_at
            positions_at = started_at
            try:
                open_orders = await self._fresh_open_orders()
                orders_at = datetime.now(UTC).isoformat()
                positions = await self._fresh_positions()
                positions_at = datetime.now(UTC).isoformat()
                snapshot_error = None
            except Exception as exc:
                snapshot_error = type(exc).__name__

            # External fills pause immediately, then capture the pre-cancel
            # broker observations. Keep the trigger pair for invariant incidents.
            def _save_snapshots(db) -> None:
                for symbol in symbols:
                    incident = db.scalar(
                        select(ExecutionIncident).where(
                            ExecutionIncident.user_id == self.user_id,
                            ExecutionIncident.symbol == symbol,
                        )
                    )
                    if incident is None or (incident.details or {}).get("snapshot_completed_at"):
                        continue
                    snapshot = (
                        {
                            "snapshot_started_at": started_at,
                            "snapshot_error": snapshot_error,
                            "snapshot_completed_at": datetime.now(UTC).isoformat(),
                            "actual_qty": None,
                            "open_orders": None,
                        }
                        if snapshot_error
                        else self._incident_snapshot_details(
                            symbol,
                            positions,
                            open_orders,
                            snapshot_started_at=started_at,
                            orders_observed_at=orders_at,
                            positions_observed_at=positions_at,
                        )
                    )
                    incident.details = {**(incident.details or {}), **snapshot}
                    db.add(
                        EventLog(
                            user_id=self.user_id,
                            level="critical",
                            category="risk",
                            message=f"{symbol} 执行安全隔离快照：{incident.reason}",
                            details=incident.details,
                        )
                    )
                db.commit()

            await _run_db(_save_snapshots)
            if snapshot_error:
                return False
            target_map = {}
            for symbol in symbols:
                reader = getattr(self.alpaca, "get_position_qty", None)
                if reader:
                    try:
                        qty = float(await asyncio.to_thread(reader, symbol))
                        if (
                            not math.isfinite(qty)
                            or abs(qty - self._position_qty(positions, symbol)) > 1e-6
                        ):
                            return False
                    except Exception:
                        return False
                target_map[symbol] = await asyncio.to_thread(
                    self._containment_targets, symbol, positions, open_orders
                )

            # Remember exact targets before a cancel. Missing from the next open
            # list does not mean that an order was cancelled.
            def _save_targets(db) -> dict[str, dict[str, Any]]:
                updated_targets: dict[str, dict[str, Any]] = {}
                for symbol, targets in target_map.items():
                    incident = db.scalar(
                        select(ExecutionIncident).where(
                            ExecutionIncident.user_id == self.user_id,
                            ExecutionIncident.symbol == symbol,
                        )
                    )
                    previous = (incident.details or {}).get("containment_targets") or {}
                    saved = {
                        **previous,
                        **{
                            key: {
                                field: row.get(field)
                                for field in ("id", "side", "symbol", "qty", "filled_qty")
                            }
                            for key, row in targets.items()
                        },
                    }
                    incident.details = {**(incident.details or {}), "containment_targets": saved}
                    updated_targets[symbol] = saved
                db.commit()
                return updated_targets

            target_map = await _run_db(_save_targets)
            for row in open_orders:
                symbol, key = str(row.get("symbol", "")).upper(), str(row.get("id") or "")
                if key in target_map.get(symbol, {}) and not self._order_is_terminal(row):
                    try:
                        await asyncio.to_thread(self.alpaca.cancel_order, key)
                    except Exception:
                        pass  # settle by exact identity below
            try:
                fresh_open_orders = await self._fresh_open_orders()
                pending = set()
                for symbol, targets in target_map.items():
                    _, unknown = await self._confirmed_terminals(
                        set(targets), fresh_open_orders, targets
                    )
                    if unknown:
                        pending.add(symbol)
                fresh_positions = await self._fresh_positions()
            except Exception:
                return False
            adjustments = await self._reconcile_excess_ownership(
                symbols, fresh_positions, positions
            )

            def _finalize_containment(db) -> list[str]:
                unresolved = self._audit_long_only_invariants(fresh_positions, fresh_open_orders)
                newly_contained: list[str] = []
                for symbol in symbols:
                    unsafe_orders = self._containment_targets(
                        symbol, fresh_positions, fresh_open_orders
                    )
                    incident = db.scalar(
                        select(ExecutionIncident).where(
                            ExecutionIncident.user_id == self.user_id,
                            ExecutionIncident.symbol == symbol,
                        )
                    )
                    if (
                        incident is not None
                        and symbol not in unresolved
                        and symbol not in pending
                        and not unsafe_orders
                        and not self._unsettled_action(db)
                    ):
                        incident.status = "contained"
                        incident.resolved_at = datetime.now(UTC)
                        incident.details = {
                            **(incident.details or {}),
                            "resolution": "fresh_snapshot_safe",
                            **(
                                {"ledger_adjustment": adjustments[symbol]}
                                if symbol in adjustments
                                else {}
                            ),
                        }
                        newly_contained.append(symbol)
                db.commit()
                return newly_contained

            contained = await _run_db(_finalize_containment)
        for symbol in contained:
            await self.log(
                "warning",
                "risk",
                f"{symbol} 执行安全隔离已解除，可由用户确认后重新启动引擎",
            )
        return not await asyncio.to_thread(self._active_incident_symbols)

    async def portfolio_snapshot(self) -> dict:
        from .portfolio import build_portfolio

        def load():
            with SessionLocal() as db:
                return build_portfolio(self.alpaca, db, self.user_id, include_raw=True)

        async def fetch():
            snapshot = await asyncio.to_thread(load)
            if snapshot["status"] == "ok":
                orders = await self._with_held_sibling_legs(snapshot["_raw"]["orders"])
                snapshot["protection"], (roles, owners, _) = await asyncio.to_thread(
                    lambda: (
                        self.protection_status(orders, snapshot["positions"]),
                        self._known_order_roles(orders),
                    )
                )
                if self._portfolio_task is asyncio.current_task():
                    self._protection_snapshot = snapshot["protection"]
                    self._last_protection_check = snapshot["as_of"]
                names = {
                    owner["strategy_id"]: owner["strategy_name"]
                    for position in snapshot["positions"]
                    for owner in position["owners"]
                }
                for row in snapshot["protection"]:
                    row["strategy_name"] = names.get(row["strategy_id"])
                current_ids = {
                    str(item.get("id")) for item in orders if execution_scope.is_open(item)
                }
                raw_orders = {
                    row["id"]: row for row in snapshot["orders"] if row["id"] in current_ids
                }
                for order in orders:
                    if not execution_scope.is_open(order):
                        continue
                    order_id = str(order.get("id", ""))
                    parent_id = order.get("parent_order_id")
                    owner = owners.get(order_id) or owners.get(str(parent_id))
                    row = raw_orders.setdefault(order_id, {})
                    row.update(
                        {
                            key: order.get(key)
                            for key in (
                                "id",
                                "symbol",
                                "side",
                                "status",
                                "type",
                                "qty",
                                "filled_qty",
                                "limit_price",
                                "stop_price",
                                "submitted_at",
                            )
                            if order.get(key) is not None
                        }
                    )
                    row.update(
                        parent_order_id=parent_id,
                        strategy_name=names.get(owner, row.get("strategy_name")),
                        purpose=execution_scope.order_role(order, roles),
                    )
                snapshot["orders"] = list(raw_orders.values())
            snapshot.pop("_raw", None)
            return snapshot

        if self._portfolio_task is None or (
            self._portfolio_task.done() and self._monotonic() >= self._portfolio_expires
        ):
            self._portfolio_expires = self._monotonic() + 4
            self._portfolio_task = asyncio.create_task(fetch())
        task = self._portfolio_task
        try:
            result = await asyncio.wait_for(asyncio.shield(task), timeout=10)
            if task is not self._portfolio_task:
                raise RuntimeError("账户已改变")
            return result
        except Exception as exc:
            return {
                "status": "unavailable",
                "as_of": datetime.now(UTC),
                "source": getattr(self.alpaca, "broker_name", "alpaca"),
                "paper": bool(getattr(self.alpaca, "paper", True)),
                "checks": [],
                "errors": [f"账户快照暂不可用：{type(exc).__name__}"],
            }

    def _control_allows(self, strategy_id: str | None = None, version: int | None = None) -> bool:
        with SessionLocal() as db:
            state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
            if (
                not state
                or state.status != "running"
                or db.scalar(
                    select(ExecutionIncident.id).where(
                        ExecutionIncident.user_id == self.user_id,
                        ExecutionIncident.status == "active",
                    )
                )
            ):
                return False
            if strategy_id:
                strategy = db.get(Strategy, strategy_id)
                if (
                    not strategy
                    or strategy.owner_user_id != self.user_id
                    or not strategy.enabled
                    or (version is not None and strategy.version != version)
                ):
                    return False
        return True

    def _bind_auxiliary(self, client_id: str, order: dict) -> None:
        with SessionLocal() as db:
            intent = db.get(AuxiliaryIntent, client_id)
            if (
                not intent
                or intent.user_id != self.user_id
                or intent.account_scope != order_state.account_scope(self.alpaca)
            ):
                raise ValueError("待对账委托与当前券商账户不符")
            record = auxiliary.bind(db, intent, order)
            self._apply_fill_delta(db, record, order)
            self._register_order_legs(db, record, order)
            db.commit()

    async def _recover_auxiliary(self, orders: list[dict]) -> None:
        pending = await _run_db(lambda db: auxiliary.pending(db, self.user_id))
        by_client = {str(order.get("client_order_id")): order for order in orders}
        for intent in pending:
            if intent.account_scope != order_state.account_scope(self.alpaca):
                continue
            order = by_client.get(intent.client_order_id)
            if order is None:
                order = await asyncio.to_thread(
                    self.alpaca.get_order_by_client_id, intent.client_order_id
                )
            if order:
                await asyncio.to_thread(self._bind_auxiliary, intent.client_order_id, order)

    async def _post_auxiliary(
        self, intent: AuxiliaryIntent, submit, *args, **kwargs
    ) -> dict | None:
        received = False
        try:
            order = await asyncio.to_thread(submit, *args, **kwargs)
            received = True
            await asyncio.to_thread(self._bind_auxiliary, intent.client_order_id, order)
            return order
        except Exception as exc:
            rejected = (
                not received
                and isinstance(exc, AlpacaServiceError)
                and not isinstance(exc, (AlpacaTransientError, AlpacaAmbiguousOrderError))
                and AlpacaService._http_status(exc) in {400, 401, 403, 422}
            )
            message = str(exc)[:200] if rejected else type(exc).__name__

            def _record_failure(db) -> None:
                stored = db.get(AuxiliaryIntent, intent.client_order_id)
                if rejected:
                    stored.status = "rejected"
                stored.details = {**stored.details, "last_error": message}
                db.commit()

            await _run_db(_record_failure)
            await self.log(
                "warning",
                "risk",
                f"{intent.symbol} 券商明确拒绝委托，{message}"
                if rejected
                else f"{intent.symbol} 委托结果待核，已禁止重复提交",
                {
                    "client_order_id": intent.client_order_id,
                    "error": message,
                    "purpose": intent.purpose,
                },
            )
            return None

    def protection_status(self, orders: list[dict], positions: list[dict]) -> list[dict]:
        orders = self._flatten_orders(orders)
        roles, owners, configured = self._known_order_roles(orders)
        actual = {
            str(position["symbol"]).upper(): as_float(position.get("qty")) for position in positions
        }
        rows = execution_scope.protection_coverage(
            self._ledger_snapshot(), orders, roles, owners, configured, positions=actual
        )
        if not rows:
            return []
        scope = order_state.account_scope(self.alpaca)
        with SessionLocal() as db:
            review = db.scalars(
                select(AuxiliaryIntent)
                .where(
                    AuxiliaryIntent.user_id == self.user_id,
                    AuxiliaryIntent.account_scope == scope,
                    AuxiliaryIntent.purpose == execution_scope.ROLE_PROTECTIVE,
                    AuxiliaryIntent.status.in_([auxiliary.REVIEW, auxiliary.UNCONFIRMED]),
                )
                .order_by(AuxiliaryIntent.created_at.desc())
            ).all()
            review_by_owner: dict[tuple[str | None, str], AuxiliaryIntent] = {}
            for item in review:
                key = (item.strategy_id, item.symbol)
                review_by_owner.setdefault(key, item)
        for row in rows:
            owner_key = (row["strategy_id"], row["symbol"])
            notice = self._protection_notices.get(owner_key)
            pending = review_by_owner.get(owner_key)
            if pending and row["status"] in execution_scope.COVERAGE_PROBLEMS:
                params = pending.details or {}
                crossed = pending.status == auxiliary.REVIEW
                row.update(
                    quote_at=params.get("quote_at"),
                    bid=params.get("bid"),
                    review_required=crossed,
                    stop_price=params.get("stop_price"),
                    take_price=params.get("take_price"),
                    message=(
                        f"曾越过原保护区间 {params.get('stop_price')}–{params.get('take_price')}，"
                        "需人工核对，禁止自动重新挂单"
                        if crossed
                        else "保护委托回报待核，禁止重复提交"
                    ),
                )
                continue
            if notice and row["status"] in execution_scope.COVERAGE_PROBLEMS:
                row["message"] = notice["message"]
                row["stop_price"] = notice.get("stop_price")
                row["take_price"] = notice.get("take_price")
        return rows

    def _entry_freeze(self, symbol: str, orders: list[dict], positions: list[dict]) -> str:
        if self.account_snapshot_issue:
            return self.account_snapshot_issue
        if self.last_reconciliation_error:
            return "最近一次对账未成功，暂停新增风险"
        if symbol in self._uncertain_symbols:
            return "持仓快照冲突，暂停该标的新增风险"
        with SessionLocal() as db:
            if self._unsettled_action(db):
                return "有委托或处置结果待核，暂停新增风险"
            if self._task is not None:
                state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
                issue = self.reconciliation_gate(state, datetime.now(UTC))
                if issue:
                    return issue
        for row in self.protection_status(orders, positions):
            if row["symbol"] == symbol and row["status"] in execution_scope.COVERAGE_PROBLEMS:
                return row.get("message") or f"{symbol} 持仓保护不足或尚未核实，暂停新增风险"
        return ""

    def reconciliation_gate(self, state: EngineState | None, now: datetime) -> str:
        """The scheduler and the authenticated monitor must agree on stale reads."""
        heartbeat = order_state.parse_time(state.last_heartbeat) if state else None
        if not heartbeat or not -5 <= (now - heartbeat).total_seconds() <= max(
            120, self.settings.quote_interval_seconds * 3
        ):
            return "心跳缺失或滞后"
        last = order_state.parse_time(self.last_reconciled_at)
        if (
            self.last_reconciliation_error
            or not last
            or not -5 <= (now - last).total_seconds() <= 180
        ):
            return "对账失败或尚未取得近期对账结果"
        return ""

    async def repair_missing_protection(self) -> list[dict[str, Any]]:
        """Re-arm a GTC stop/take OCO for long strategy positions that lost both legs.

        Covers positions whose DAY bracket legs expired at the close or were
        cancelled. Only runs while the engine is running and the market is open,
        never adds to existing partial protection, and never sells more than the
        broker position minus other open sells. Returns what was done or skipped.
        """
        if not hasattr(self.alpaca, "submit_protection_order") or not self.alpaca.configured:
            return []

        def _load_candidates(db) -> list[tuple[str, str, float, RuleDefinition, int]]:
            state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
            if state is None or state.status != "running" or self._active_incident_symbols():
                return []
            rows = db.scalars(
                select(StrategyPosition).where(
                    StrategyPosition.user_id == self.user_id, StrategyPosition.qty > 0
                )
            ).all()
            owned = [
                (row.strategy_id, row.symbol.upper(), float(row.qty))
                for row in rows
                if not is_option_symbol(row.symbol)
            ]
            strategies = {
                item.id: item
                for item in db.scalars(
                    select(Strategy).where(Strategy.owner_user_id == self.user_id)
                ).all()
            }
            found = []
            for strategy_id, symbol, qty in owned:
                strategy = strategies.get(strategy_id)
                try:
                    definition = (
                        RuleDefinition.model_validate(strategy.definition) if strategy else None
                    )
                except Exception:
                    definition = None
                if (
                    strategy is None
                    or definition is None
                    or not strategy.enabled
                    or definition.is_short
                    or definition.is_option
                    or definition.order.stop_loss is None
                    or definition.order.take_profit is None
                ):
                    continue
                found.append((strategy_id, symbol, qty, definition, strategy.version))
            return found

        candidates = await _run_db(_load_candidates)
        if not candidates:
            return []
        clock = await asyncio.to_thread(self.alpaca.get_clock)
        if not clock.get("is_open") or not self._accepting_new_orders(
            self._alpaca_connection_status()
        ):
            return []
        results: list[dict[str, Any]] = []
        open_orders = await self._fresh_open_orders()
        _roles, owners, _configured = await asyncio.to_thread(self._known_order_roles, open_orders)
        positions = await self._fresh_positions()
        for strategy_id, symbol, qty, definition, version in candidates:
            key = (strategy_id, symbol)
            self._protection_notices.pop(key, None)
            if symbol in self._uncertain_symbols or not await asyncio.to_thread(
                self._control_allows, strategy_id, version
            ):
                continue
            outcome = await self._repair_one_protection(
                strategy_id, symbol, qty, definition, open_orders, positions, owners, version
            )
            if outcome:
                self._protection_notices[key] = outcome
                results.append(outcome)
        for outcome in results:
            level = "info" if outcome["status"] == "submitted" else "warning"
            log_key = (outcome["strategy_id"], outcome["symbol"], outcome["status"])
            now = datetime.now(UTC)
            if outcome["status"] != "submitted" and now - self._protection_log_at.get(
                log_key, datetime.min.replace(tzinfo=UTC)
            ) < timedelta(minutes=30):
                continue
            self._protection_log_at[log_key] = now
            await self.log(level, "risk", outcome["message"], outcome)
        return results

    async def _repair_one_protection(
        self, strategy_id, symbol, qty, definition, open_orders, positions, owners, version
    ) -> dict[str, Any] | None:
        base = {"strategy_id": strategy_id, "symbol": symbol, "qty": qty}
        start_epoch = self._control_epoch

        def skip(message: str, **details) -> dict:
            return {**base, **details, "status": "skipped", "message": f"{symbol} {message}"}

        live = [
            order
            for order in open_orders
            if execution_scope.is_open(order) and str(order.get("symbol") or "").upper() == symbol
        ]
        mine = [
            order
            for order in live
            if owners.get(str(order.get("id") or "")) == strategy_id
            or owners.get(str(order.get("parent_order_id") or "")) == strategy_id
        ]
        if mine:
            return None
        if await asyncio.to_thread(self._has_pending_reconciliation, strategy_id, symbol):
            return None
        if any(order.get("_group_unknown") for order in live):
            return skip("保护订单组信息不完整，等待券商确认")
        account = order_state.account_scope(self.alpaca)

        def _load_lots(db):
            if auxiliary.pending(db, self.user_id):
                return skip("存在结果未确认的委托，暂缓补挂"), None, 900
            lots = auxiliary.remaining_lots(db, self.user_id, strategy_id, symbol, account, qty)
            if not lots or abs(sum(lot.quantity for lot in lots) - qty) > 1e-6:
                return skip("未能按开仓批次核对剩余数量，请核对归属"), None, 900
            risk = db.scalar(select(RiskSettings).where(RiskSettings.user_id == self.user_id))
            max_age = risk.stale_data_seconds if risk else 900
            working = db.scalars(
                select(OrderRecord).where(
                    OrderRecord.user_id == self.user_id,
                    OrderRecord.symbol == symbol,
                    OrderRecord.side == "sell",
                    OrderRecord.strategy_id.is_not(None),
                    OrderRecord.status.not_in(TERMINAL_ORDER_STATUSES),
                )
            ).all()
            if any(record.id not in {str(order.get("id")) for order in live} for record in working):
                return skip("有本地未结卖单未出现在开放列表，等待逐单确认"), None, max_age
            return None, lots, max_age

        skip_reason, lots, max_age = await _run_db(_load_lots)
        if skip_reason is not None:
            return skip_reason
        if self._position_qty(positions, symbol) < qty - 1e-6:
            return skip("券商可核实持仓不足，未补挂")
        prepared = []
        for lot in lots:
            entry = lot.entry
            if (
                not entry.signal_id
                or not entry.filled_avg_price
                or entry.filled_avg_price <= 0
                or not float(lot.quantity).is_integer()
            ):
                return skip("批次成交价、信号或整股数量无法核实")
            stop, take = lot.stop, lot.take
            lookup = getattr(self.alpaca, "get_order_by_id", None)
            if lookup:
                remote = await asyncio.to_thread(lookup, entry.id)
                if (
                    not remote
                    or str(remote.get("id")) != entry.id
                    or remote.get("symbol") != symbol
                    or not self._order_is_terminal(remote)
                    or abs(as_float(remote.get("filled_qty")) - entry.filled_qty) > 1e-6
                ):
                    return skip("原始买单或成交数量未确认")
                legs = remote.get("legs") or []
                if len(legs) != 2 or any(
                    not leg.get("id")
                    or not order_state.terminal_observation(
                        leg, str(leg["id"]), {"symbol": symbol, "side": "sell"}
                    )
                    for leg in legs
                ):
                    return skip("原始保护腿尚未全部核实，等待对账")
                original_stop = next(
                    (leg.get("stop_price") for leg in legs if leg.get("stop_price")), None
                )
                original_take = next(
                    (leg.get("limit_price") for leg in legs if not leg.get("stop_price")), None
                )
                # The broker's original bracket is authoritative. A later strategy edit
                # or a new ATR sample must not silently widen these prices.
                stop, take = original_stop or stop, original_take or take

                def _register_and_verify_legs(
                    db,
                    _entry=entry,
                    _remote=remote,
                    _legs=legs,
                ) -> dict[str, Any] | None:
                    parent = db.get(OrderRecord, _entry.id)
                    self._register_order_legs(db, parent, _remote)
                    db.commit()
                    if any(as_float(leg.get("filled_qty")) > 0 for leg in _legs):
                        for leg in _legs:
                            local = db.get(OrderRecord, str(leg["id"]))
                            if (
                                local is None
                                or local.user_id != self.user_id
                                or local.strategy_id != strategy_id
                                or abs(local.filled_qty - as_float(leg.get("filled_qty"))) > 1e-6
                            ):
                                return skip("原保护成交待核对")
                    if abs(self._owned_qty(strategy_id, symbol) - qty) > 1e-6:
                        return skip("原保护腿有新增成交，等待下一次核对")
                    return None

                leg_skip = await _run_db(_register_and_verify_legs)
                if leg_skip is not None:
                    return leg_skip
            else:
                stop = stop or self._guard_price(
                    entry.filled_avg_price, definition.order.stop_loss, None, False
                )
                take = take or self._guard_price(
                    entry.filled_avg_price, definition.order.take_profit, None, True
                )
            if not (0 < as_float(stop) < entry.filled_avg_price < as_float(take) < math.inf):
                return skip("原始保护价格不完整，等待人工核对")

            def _check_prior(
                db,
                _entry=entry,
                _stop=stop,
                _take=take,
            ) -> tuple[dict[str, Any] | None, int]:
                prior = db.scalars(
                    select(AuxiliaryIntent).where(
                        AuxiliaryIntent.user_id == self.user_id,
                        AuxiliaryIntent.account_scope == account,
                        AuxiliaryIntent.strategy_id == strategy_id,
                        AuxiliaryIntent.symbol == symbol,
                        AuxiliaryIntent.signal_id == _entry.signal_id,
                        AuxiliaryIntent.purpose == execution_scope.ROLE_PROTECTIVE,
                    )
                ).all()
                for intent in prior:
                    record = db.get(OrderRecord, intent.order_id) if intent.order_id else None
                    if (
                        not record
                        or record.status not in {"expired", "canceled", "cancelled"}
                        or record.filled_qty
                        or intent.status == auxiliary.REVIEW
                    ):
                        return skip(
                            "已有保护委托或价格越界记录，等待核实",
                            stop_price=_stop,
                            take_price=_take,
                        ), 0
                return None, len(prior)

            prior_skip, prior_count = await _run_db(_check_prior)
            if prior_skip is not None:
                return prior_skip
            client_id = auxiliary.client_key(
                "qp-p-", self.user_id, account, strategy_id, symbol, entry.id, prior_count
            )
            prepared.append((lot, float(stop), float(take), client_id))
        submitted = []
        for lot, stop, take, client_id in prepared:
            snapshot = await self._fresh_open_orders()
            positions = await self._fresh_positions()
            current = self._flatten_orders([*snapshot, *open_orders])
            actual = self._position_qty(positions, symbol)
            reserved = self._reserved_sell_qty(current, symbol)
            if actual + 1e-6 < reserved + lot.quantity or (
                await asyncio.to_thread(self._audit_long_only_invariants, positions, current)
            ).get(symbol):
                return skip(
                    "券商持仓不足以覆盖其他卖单和本次保护",
                    broker_qty=actual,
                    reserved_sell_qty=reserved,
                )
            if any(
                order.get("_group_unknown") for order in current if order.get("symbol") == symbol
            ):
                return skip("存在未确认的保护订单组")
            existing = await asyncio.to_thread(self.alpaca.get_order_by_client_id, client_id)
            quotes = await asyncio.to_thread(self.alpaca.get_latest_quotes, [symbol])
            quote = quotes.get(symbol) or {}
            bid = as_float(quote.get("bid_price") or quote.get("bp"))
            timestamp = self._payload_datetime(quote.get("timestamp") or quote.get("t"))
            ask = as_float(quote.get("ask_price") or quote.get("ap"), math.nan)
            if (
                not timestamp
                or not -2 <= (datetime.now(UTC) - timestamp).total_seconds() <= min(60, max_age)
                or not math.isfinite(bid)
                or bid <= 0
                or not math.isfinite(ask)
                or ask < bid
            ):
                return skip("最新报价无效或过期，未补挂")
            # A fill may race the client-id lookup or quote request.
            if not existing:
                after_orders = self._flatten_orders(
                    [*await self._fresh_open_orders(), *open_orders]
                )
                after_positions = await self._fresh_positions()
                after_qty = self._position_qty(after_positions, symbol)
                if (
                    abs(after_qty - actual) > 1e-6
                    or self._reserved_sell_qty(after_orders, symbol) != reserved
                    or (
                        await asyncio.to_thread(
                            self._audit_long_only_invariants, after_positions, after_orders
                        )
                    ).get(symbol)
                    or any(
                        row.get("_group_unknown")
                        for row in after_orders
                        if row.get("symbol") == symbol
                    )
                    or (datetime.now(UTC) - timestamp).total_seconds() > min(60, max_age)
                ):
                    return skip("等待报价期间持仓、保护数量或报价时效有变化，暂停补挂")
            # Validate all remaining lots before sending even the first order.
            crossed = next((item for item in prepared if not item[1] < bid < item[2]), None)
            review = not existing and crossed is not None
            if not existing and crossed is not None:
                lot, stop, take, client_id = crossed
            params = {
                "stop_price": stop,
                "take_price": take,
                "bid": bid,
                "ask": ask,
                "quote_at": timestamp.isoformat(),
                "entry_id": lot.entry.id,
            }

            def _reserve(
                db: Any,
                _cid: str = client_id,
                _lot: Any = lot,
                _params: dict[str, Any] = params,
                _review: bool = review,
            ) -> Any:
                return auxiliary.reserve(
                    db,
                    client_id=_cid,
                    user_id=self.user_id,
                    account=account,
                    strategy_id=strategy_id,
                    signal_id=_lot.entry.signal_id,
                    symbol=symbol,
                    qty=_lot.quantity,
                    purpose=execution_scope.ROLE_PROTECTIVE,
                    details=_params,
                    status=auxiliary.REVIEW if _review else auxiliary.UNCONFIRMED,
                )

            order: dict[str, Any] | None
            async with self._submission_freeze_lock, self._broker_post_lock:
                async with self._control_lock:
                    state_ok = (
                        self._control_epoch == start_epoch
                        and symbol not in self._uncertain_symbols
                        and self._accepting_new_orders(self._alpaca_connection_status())
                        and account == order_state.account_scope(self.alpaca)
                        and await asyncio.to_thread(
                            lambda: (
                                self._control_allows(strategy_id, version)
                                and not self._has_pending_reconciliation(strategy_id, symbol)
                                and abs(self._owned_qty(strategy_id, symbol) - qty) <= 1e-6
                            )
                        )
                    )
                    if not state_ok:
                        return skip("引擎、策略或持仓已变化，等待下次核对")
                    intent = await _run_db(_reserve)
                if review:
                    reason = "不高于止损价" if bid <= stop else "不低于止盈价"
                    return skip(
                        f"买价 {bid:g} {reason}，原保护区间 {stop:g}–{take:g}，需人工核对", **params
                    )
                if existing:
                    await asyncio.to_thread(self._bind_auxiliary, client_id, existing)
                    order = existing
                else:
                    order = await self._post_auxiliary(
                        intent,
                        self.alpaca.submit_protection_order,
                        symbol,
                        lot.quantity,
                        stop,
                        take,
                        client_id,
                    )
            if not order or not execution_scope.is_open(order):
                return skip("保护委托待核实，禁止重复发送", **params)
            open_orders.extend(self._flatten_orders([order]))
            submitted.append(str(order["id"]))
        return {
            **base,
            "status": "submitted",
            "order_ids": submitted,
            "message": f"{symbol} 已按 {len(submitted)} 个批次请求 GTC 保护，等待券商核实",
        }

    async def _reconcile_excess_ownership(
        self, symbols: list[str], positions: list[dict[str, Any]], previous: list[dict[str, Any]]
    ) -> dict[str, dict[str, Any]]:
        """Allow only an exactly matched external sell against a single owner."""
        adjustments = {}
        reader = getattr(self.alpaca, "get_position_qty", None)
        for symbol in symbols:
            listed = self._position_qty(positions, symbol)
            if listed < 0 or abs(self._position_qty(previous, symbol) - listed) > 1e-6:
                continue
            if reader:
                try:
                    confirmed = float(await asyncio.to_thread(reader, symbol))
                except Exception:
                    continue
                if not math.isfinite(confirmed) or abs(confirmed - listed) > 1e-6:
                    continue

            def _adjust_symbol(
                db,
                _symbol=symbol,
                _listed=listed,
            ) -> dict[str, Any] | None:
                incident = db.scalar(
                    select(ExecutionIncident).where(
                        ExecutionIncident.user_id == self.user_id,
                        ExecutionIncident.symbol == _symbol,
                        ExecutionIncident.status == "active",
                    )
                )
                if not incident or not incident.trigger_order_id:
                    return None
                external = db.get(OrderRecord, incident.trigger_order_id)
                if (
                    not external
                    or external.user_id != self.user_id
                    or external.strategy_id
                    or external.account_scope != order_state.account_scope(self.alpaca)
                    or external.symbol != _symbol
                    or external.side != "sell"
                    or external.filled_qty <= 0
                    or not self._order_is_terminal({"status": external.status})
                ):
                    return None
                rows = db.scalars(
                    select(StrategyPosition).where(
                        StrategyPosition.user_id == self.user_id,
                        StrategyPosition.symbol == _symbol,
                        StrategyPosition.qty > 0,
                    )
                ).all()
                if len(rows) != 1 or abs(rows[0].qty - _listed - external.filled_qty) > 1e-6:
                    return None
                row = rows[0]
                adjustment = {
                    "broker_qty": _listed,
                    "owned_before": {row.strategy_id: row.qty},
                    "owned_after": {row.strategy_id: _listed},
                    "order_id": external.id,
                }
                row.qty = _listed
                if not _listed:
                    row.entry_count = 0
                incident.details = {**(incident.details or {}), "ledger_adjustment": adjustment}
                db.add(
                    EventLog(
                        user_id=self.user_id,
                        level="warning",
                        category="risk",
                        message=f"{_symbol} 已按外部卖出成交核对唯一策略剩余归属",
                        details=adjustment,
                    )
                )
                db.commit()
                return adjustment

            adjustment = await _run_db(_adjust_symbol)
            if adjustment is not None:
                adjustments[symbol] = adjustment
        return adjustments

    async def _cancel_strategy_symbol_orders(
        self,
        strategy_id: str,
        symbol: str,
        open_orders: list[dict[str, Any]] | None = None,
    ) -> None:
        def _load_records(db) -> tuple[set[str], set[str], dict[str, dict[str, Any]]]:
            records = db.scalars(
                select(OrderRecord).where(
                    OrderRecord.user_id == self.user_id,
                    OrderRecord.strategy_id == strategy_id,
                    OrderRecord.symbol == symbol,
                    (OrderRecord.account_scope == order_state.account_scope(self.alpaca))
                    | OrderRecord.account_scope.is_(None),
                )
            ).all()
            own_ids = {record.id for record in records}
            confirm_ids = {
                record.id
                for record in records
                if not self._order_is_terminal({"status": record.status})
            }
            expected_map = {
                record.id: {
                    "symbol": symbol,
                    "side": record.side,
                    "qty": record.qty,
                    "filled_qty": record.filled_qty,
                }
                for record in records
            }
            return own_ids, confirm_ids, expected_map

        own_order_ids, to_confirm, expected_all = await _run_db(_load_records)
        current = await self._fresh_open_orders()
        if open_orders is None:
            open_orders = current
        else:
            open_orders[:] = current
        for _attempt in range(2):
            targets = [
                order
                for order in current
                if not self._order_is_terminal(order)
                and (
                    str(order.get("id") or "") in own_order_ids
                    or str(order.get("parent_order_id") or "") in own_order_ids
                )
            ]
            if not targets:
                break
            for order in targets:
                order_id = str(order.get("id") or "")
                to_confirm.add(order_id)
                try:
                    await asyncio.to_thread(self.alpaca.cancel_order, order_id)
                except Exception as exc:
                    logger.warning("Unable to cancel strategy order %s: %s", order_id, exc)
            # A lost cancel response is not a failed cancellation; an ACK is
            # not proof of completion either. Only retry broker-open orders.
            current = await self._fresh_open_orders()
            open_orders[:] = current
        still_open = [
            str(order.get("id") or "")
            for order in current
            if not self._order_is_terminal(order)
            and (
                str(order.get("id") or "") in own_order_ids
                or str(order.get("parent_order_id") or "") in own_order_ids
            )
        ]
        if still_open:
            raise StrategyOrderCancellationError(still_open)
        expected = {oid: meta for oid, meta in expected_all.items() if oid in to_confirm}
        _, unknown = await self._confirmed_terminals(to_confirm, current, expected)
        if unknown:
            raise StrategyOrderCancellationError(sorted(unknown))

    async def evaluate_active_strategies(self, *, force: bool = False) -> None:
        now = datetime.now(UTC)
        if not force and now < self._next_strategy_evaluation:
            return
        # Reserve the next slot before performing network I/O. A slow cycle must
        # never cause another evaluation to overlap or immediately repeat.
        self._next_strategy_evaluation = now + timedelta(seconds=EVALUATION_INTERVAL_SECONDS)
        strategies = await _run_db(
            lambda db: db.scalars(
                select(Strategy)
                .where(Strategy.enabled.is_(True), Strategy.is_template.is_(False))
                .where(Strategy.owner_user_id == self.user_id)
                .order_by(Strategy.created_at, Strategy.id)
            ).all()
        )
        prepared = self._prepare_strategies(strategies)
        expected = {
            (item.strategy.id, symbol): item
            for item in prepared
            for symbol in item.definition.symbols
        }
        for key, row in list(self._evaluation_status.items()):
            item = expected.get(key)
            if not item or item.strategy.version != row.get("strategy_version"):
                self._evaluation_status.pop(key, None)
                self._last_evaluated.pop(key, None)
        if not prepared:
            await self._resume_pending_submissions_cycle(now)
            return
        await self._evaluate_prepared_strategies(prepared, now)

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
        now = datetime.now(UTC)
        with SessionLocal() as db:
            signals = db.scalars(
                select(Signal)
                .where(
                    Signal.user_id == self.user_id,
                    Signal.status == "pending_submission",
                )
                .order_by(Signal.created_at, Signal.id)
            ).all()
        return [signal.id for signal in signals if self._is_retry_due(signal.payload, now)]

    def _is_retry_due(self, payload: dict[str, Any] | None, now: datetime) -> bool:
        next_attempt_at = self._payload_datetime((payload or {}).get("next_attempt_at"))
        return next_attempt_at is None or next_attempt_at <= now

    @staticmethod
    def _payload_datetime(value: Any) -> datetime | None:
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(str(value))
        except (TypeError, ValueError):
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)

    async def _log_pending_connection_wait(self, count: int, state: str) -> None:
        now = datetime.now(UTC)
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

    async def _resume_pending_submissions_cycle(self, cycle_started_at: datetime) -> None:
        """Drain persisted order intents even if their strategy is now unavailable.

        This path performs no Alpaca request when the outbox is empty.  A paused
        engine never reaches it because the run loop only evaluates while running.
        """
        if not await asyncio.to_thread(self._pending_submission_ids):
            return
        try:
            clock = await asyncio.to_thread(self.alpaca.get_clock)
            self.market_open_observed = bool(clock.get("is_open"))
            if not bool(clock.get("is_open")):
                self._next_strategy_evaluation = cycle_started_at + timedelta(
                    seconds=CLOSED_MARKET_INTERVAL_SECONDS
                )
                if self._snapshot_connection_ready(self._alpaca_connection_status()):
                    await self._record_connection_recovery()
                return
            account = await asyncio.to_thread(self.alpaca.get_account)
            positions = await asyncio.to_thread(self.alpaca.get_positions)
            await self._refresh_risk_equity_snapshot(account, positions)
            raw_open_orders = await self._fresh_open_orders()
            open_orders = await asyncio.to_thread(
                self._enrich_open_orders, raw_open_orders, positions
            )
            self._cycle_entries.clear()
            connection = self._alpaca_connection_status()
            if not self._snapshot_connection_ready(connection):
                raise RuntimeError(str(connection.get("message") or "Alpaca 连接尚未完全恢复"))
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
                if self._snapshot_connection_ready(self._alpaca_connection_status()):
                    await self._record_connection_recovery()
                return

            now_et = datetime.now(ET)
            eligible = [
                item for item in prepared if now_et.weekday() in item.definition.schedule.weekdays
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
            positions = await asyncio.to_thread(self.alpaca.get_positions)
            await self._refresh_risk_equity_snapshot(account, positions)
            raw_open_orders = await self._fresh_open_orders()
            open_orders = await asyncio.to_thread(
                self._enrich_open_orders, raw_open_orders, positions
            )
            self._cycle_entries.clear()
            self._protection_snapshot = await asyncio.to_thread(
                self.protection_status, open_orders, positions
            )
            self._last_protection_check = datetime.now(UTC)
            bars_by_timeframe = await self._fetch_grouped_bars(eligible)
            connection = self._alpaca_connection_status()
            if not self._snapshot_connection_ready(connection):
                raise RuntimeError(str(connection.get("message") or "Alpaca 连接尚未完全恢复"))
            await self._resume_pending_submissions(
                open_orders,
                account=account,
                positions=positions,
                clock=clock,
                reference_bars=self._latest_reference_bars(bars_by_timeframe, now_et),
            )
            if not self._snapshot_connection_ready(self._alpaca_connection_status()):
                raise RuntimeError("券商执行快照尚未恢复，本轮不生成新信号")
        except Exception as exc:
            await self._record_connection_failure(exc)
            return

        await self._record_connection_recovery()
        snapshot = EvaluationSnapshot(
            clock=clock,
            account=account,
            positions=positions,
            position_map={
                str(position.get("symbol", "")).upper(): position for position in positions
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
        if "failed_operations" not in (connection.get("health") or {}):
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
            (str(item.get("channel")), str(item.get("operation"))) in critical for item in failures
        )

    @classmethod
    def _accepting_new_orders(cls, connection: dict[str, Any]) -> bool:
        if not cls._snapshot_connection_ready(connection):
            return False
        failures = (connection.get("health") or {}).get("failed_operations") or []
        return not any(
            (str(item.get("channel")), str(item.get("operation")))
            in {("trading", "submit_order"), ("trading", "asset"), ("data", "latest_quotes")}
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
        for tf in sorted(symbols_by_timeframe):
            result[tf] = await asyncio.to_thread(
                self.alpaca.recent_bars,
                sorted(symbols_by_timeframe[tf]),
                tf,
                bars_by_timeframe[tf],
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
                    timestamp = timestamp.replace(tzinfo=UTC)
                latest[(timeframe, symbol.upper())] = (
                    timestamp.astimezone(UTC),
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
        eval_state = await asyncio.to_thread(self._load_strategy_evaluation_state, strategy.id)
        for symbol in definition.symbols:
            if self._abort_new_orders_for_cycle or not self._snapshot_connection_ready(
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
                self._record_evaluation(strategy, symbol, definition.timeframe, "missing_bars")
                await self._log_insufficient_bars(
                    strategy, symbol, definition.timeframe, 0, required_bars
                )
                continue
            frame = self._completed_bars(frame, definition.timeframe, now_et)
            if frame.empty:
                self._record_evaluation(strategy, symbol, definition.timeframe, "missing_bars")
                await self._log_insufficient_bars(
                    strategy, symbol, definition.timeframe, 0, required_bars
                )
                continue
            if len(frame) < required_bars:
                await self._log_insufficient_bars(
                    strategy, symbol, definition.timeframe, len(frame), required_bars
                )
                self._record_evaluation(
                    strategy,
                    symbol,
                    definition.timeframe,
                    "insufficient_bars",
                    frame.index[-1],
                    available_bars=len(frame),
                    required_bars=required_bars,
                )
                # Do not consume this bar.  A later REST refill can provide the
                # missing history and safely evaluate the same completed bar.
                continue
            self._last_insufficient_data_log.pop((strategy.id, symbol), None)
            latest_timestamp = frame.index[-1]
            latest_key = latest_timestamp.isoformat()
            key = (strategy.id, symbol)
            if self._last_evaluated.get(key) == latest_key:
                if key in self._evaluation_status:
                    self._evaluation_status[key]["checked_at"] = datetime.now(UTC).isoformat()
                continue
            if self._has_pending_reconciliation(strategy.id, symbol, state=eval_state):
                self._record_evaluation(
                    strategy,
                    symbol,
                    definition.timeframe,
                    "waiting_reconciliation",
                    latest_timestamp,
                )
                # The previous submit may already exist remotely. Leave this bar
                # unconsumed and wait for reconciliation instead of risking a duplicate.
                continue

            outcome = "no_trigger"
            try:

                def _evaluate_bar(_frame=frame) -> tuple[RuleResult, RuleResult]:
                    return (
                        evaluate_latest(_frame, definition.entry),
                        evaluate_latest(_frame, definition.exit),
                    )

                entry, exit_ = await asyncio.to_thread(_evaluate_bar)
                account_position_qty = as_float(snapshot.position_map.get(symbol, {}).get("qty"))
                if definition.is_short or definition.is_option:
                    outcome, has_position = await self._evaluate_derived_strategy(
                        strategy,
                        definition,
                        symbol,
                        frame,
                        entry,
                        exit_,
                        snapshot,
                        account_position_qty,
                        state=eval_state,
                    )
                    if outcome == "entry_candidate":
                        candidates.append(
                            (
                                symbol,
                                frame,
                                entry,
                                exit_,
                                has_position,
                                key,
                                latest_key,
                                latest_timestamp,
                            )
                        )
                        continue
                    self._last_evaluated[key] = latest_key
                    self._record_evaluation(
                        strategy,
                        symbol,
                        definition.timeframe,
                        outcome,
                        latest_timestamp,
                        entry_matched=bool(entry.matched),
                        exit_matched=bool(exit_.matched),
                        has_position=has_position,
                    )
                    continue
                owned_qty = min(
                    self._owned_qty(strategy.id, symbol, state=eval_state), account_position_qty
                )
                has_position = owned_qty > 0

                validation = definition.paper_validation
                if validation:
                    expired = datetime.now(UTC) >= validation.expires_at
                    if has_position and expired:
                        exit_ = RuleResult(
                            True, frame.index[-1], ["Paper验证截止，仅卖出测试策略归属仓位"]
                        )
                    elif not has_position and await asyncio.to_thread(
                        self._validation_entry_reason, strategy.id, definition
                    ):
                        try:
                            await self.disable_strategy(strategy.id)
                            await self.log(
                                "info",
                                "validation",
                                f"{strategy.name} 已达到验证上限/截止时间，自动停用",
                            )
                        except StrategyExecutionActiveError:
                            pass
                        continue

                if has_position and exit_.matched:
                    outcome = "exit_signal"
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
                    blocked = (
                        self._entry_block(
                            strategy.id, symbol, definition, frame, has_position, state=eval_state
                        )
                        if entry.matched
                        else ""
                    )
                    if entry.matched and not blocked:
                        # Created after every symbol was evaluated, in allocation order.
                        candidates.append(
                            (
                                symbol,
                                frame,
                                entry,
                                exit_,
                                has_position,
                                key,
                                latest_key,
                                latest_timestamp,
                            )
                        )
                        continue
                    elif entry.matched:
                        outcome = blocked
            except Exception as exc:
                self._record_evaluation(
                    strategy,
                    symbol,
                    definition.timeframe,
                    "error",
                    latest_timestamp,
                    error=str(exc)[:300],
                )
                await self.log(
                    "error",
                    "strategy",
                    f"{strategy.name}/{symbol} 处理失败: {exc}",
                )
                continue

            # Only consume the bar after all local evaluation and order handling
            # completed. Snapshot/data failures therefore leave it retryable.
            self._last_evaluated[key] = latest_key
            self._record_evaluation(
                strategy,
                symbol,
                definition.timeframe,
                outcome,
                latest_timestamp,
                entry_matched=bool(entry.matched),
                exit_matched=bool(exit_.matched),
                has_position=has_position,
            )
        await self._create_allocated_entries(item, snapshot, candidates)

    @staticmethod
    def _allocation_order(definition: RuleDefinition, candidates: list[tuple]) -> list[tuple]:
        """Same ordering as the backtester: list order, or score (rate of change) then symbol."""
        if definition.position.allocation != "score":
            return list(candidates)
        lookback = definition.position.score_lookback
        return sorted(
            candidates, key=lambda c: (-signal_score(c[1], len(c[1]) - 1, lookback), c[0])
        )

    async def _create_allocated_entries(
        self, item: PreparedStrategy, snapshot: EvaluationSnapshot, candidates: list[tuple]
    ) -> None:
        strategy, definition = item.strategy, item.definition
        if not candidates:
            return
        ordered = self._allocation_order(definition, candidates)
        budget_cap = None
        if definition.position.allocation == "budget_split":
            available = as_float(snapshot.account.get("buying_power"))
            if not definition.is_short:
                available = min(available, as_float(snapshot.account.get("cash")))
            budget_cap = max(0.0, available) / len(ordered)
        for rank, (
            symbol,
            frame,
            entry,
            exit_,
            has_position,
            key,
            latest_key,
            latest_timestamp,
        ) in enumerate(ordered, 1):
            if self._abort_new_orders_for_cycle or not self._snapshot_connection_ready(
                self._alpaca_connection_status()
            ):
                return  # unconsumed: the same bars are evaluated again next cycle
            try:
                outcome = await self._create_entry_signal(
                    strategy,
                    definition,
                    symbol,
                    frame,
                    entry,
                    snapshot.account,
                    snapshot.positions,
                    snapshot.open_orders,
                    snapshot.clock,
                    budget_cap=budget_cap,
                )
            except Exception as exc:
                self._record_evaluation(
                    strategy,
                    symbol,
                    definition.timeframe,
                    "error",
                    latest_timestamp,
                    error=str(exc)[:300],
                )
                await self.log("error", "strategy", f"{strategy.name}/{symbol} 处理失败: {exc}")
                continue
            self._last_evaluated[key] = latest_key
            self._record_evaluation(
                strategy,
                symbol,
                definition.timeframe,
                outcome or "entry_blocked",
                latest_timestamp,
                entry_matched=True,
                exit_matched=bool(exit_.matched),
                has_position=has_position,
                priority_rank=rank,
            )

    def _supports(self, definition: RuleDefinition) -> str:
        """Empty when the current broker can execute this strategy kind, else the reason."""
        if definition.is_short and not getattr(self.alpaca, "supports_short", False):
            return "当前券商接入不支持做空"
        if definition.is_option and not getattr(self.alpaca, "supports_options", False):
            return "当前券商接入不支持期权"
        return ""

    async def _evaluate_derived_strategy(
        self,
        strategy: Strategy,
        definition: RuleDefinition,
        symbol: str,
        frame: pd.DataFrame,
        entry: RuleResult,
        exit_: RuleResult,
        snapshot: EvaluationSnapshot,
        account_position_qty: float,
        *,
        state: StrategyEvaluationState | None = None,
    ) -> tuple[str, bool]:
        """Short-stock and long-option strategies; long stocks keep the original path."""
        unsupported = self._supports(definition)
        if unsupported:
            await self._log_throttled(
                strategy, symbol, f"{strategy.name}: {unsupported}，未生成订单"
            )
            return "unsupported", False
        validation = definition.paper_validation
        expired = bool(validation and datetime.now(UTC) >= validation.expires_at)
        if expired:
            exit_ = RuleResult(True, frame.index[-1], ["Paper验证截止，仅平掉测试策略归属仓位"])
        if definition.is_short:
            owned = min(
                self._owned_short_qty(strategy.id, symbol, state=state),
                max(0.0, -account_position_qty),
            )
            has_position = owned > 0
            if has_position and exit_.matched:
                await self._create_exit_signal(
                    strategy,
                    definition,
                    symbol,
                    frame,
                    exit_,
                    owned,
                    snapshot.open_orders,
                    snapshot.positions,
                    action="cover",
                )
                return "exit_signal", True
        else:
            contracts = {
                contract: min(qty, as_float(snapshot.position_map.get(contract, {}).get("qty")))
                for contract, qty in self._owned_option_contracts(
                    strategy.id, symbol, state=state
                ).items()
            }
            contracts = {contract: qty for contract, qty in contracts.items() if qty > 0}
            has_position = bool(contracts)
            if has_position and exit_.matched:
                for contract, qty in sorted(contracts.items()):
                    await self._create_exit_signal(
                        strategy,
                        definition,
                        contract,
                        frame,
                        exit_,
                        qty,
                        snapshot.open_orders,
                        snapshot.positions,
                    )
                return "exit_signal", True
        if (
            validation
            and not has_position
            and await asyncio.to_thread(self._validation_entry_reason, strategy.id, definition)
        ):
            try:
                await self.disable_strategy(strategy.id)
                await self.log(
                    "info", "validation", f"{strategy.name} 已达到验证上限/截止时间，自动停用"
                )
            except StrategyExecutionActiveError:
                pass
            return "validation_finished", False
        blocked = (
            self._entry_block(strategy.id, symbol, definition, frame, has_position, state=state)
            if entry.matched
            else ""
        )
        if entry.matched and not blocked:
            if definition.is_short:
                return "entry_candidate", has_position
            else:
                await self._create_option_entry_signal(
                    strategy, definition, symbol, frame, entry, snapshot
                )
            return "entry_signal", has_position
        return (blocked if entry.matched else "no_trigger"), has_position

    async def _log_throttled(self, strategy: Strategy, symbol: str, message: str) -> None:
        key = (strategy.id, f"notice:{symbol}")
        now = datetime.now(UTC)
        last = self._last_insufficient_data_log.get(key)
        if (
            last is not None
            and (now - last).total_seconds() < INSUFFICIENT_DATA_LOG_INTERVAL_SECONDS
        ):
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
        now = datetime.now(UTC)
        last_logged = self._last_insufficient_data_log.get(key)
        if last_logged is not None and now - last_logged < timedelta(
            seconds=INSUFFICIENT_DATA_LOG_INTERVAL_SECONDS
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
    def _completed_bars(frame: pd.DataFrame, timeframe: str, now_et: datetime) -> pd.DataFrame:
        """Return only bars whose full interval has elapsed.

        Alpaca timestamps intraday bars at their start.  Evaluating the latest
        15-minute bar at 10:07, for example, leaks eight minutes of future data.
        Daily bars instead complete at the regular New York session close.
        """
        if frame.empty:
            return frame
        index = pd.DatetimeIndex(frame.index)
        if index.tz is None:
            index = index.tz_localize(UTC)
        session_closes = frame.attrs.get("session_closes", {})

        def session_close(session_date) -> datetime:
            raw = session_closes.get(session_date.isoformat())
            if raw:
                parsed = datetime.fromisoformat(str(raw))
                if parsed.tzinfo is None:
                    return parsed.replace(tzinfo=ET)
                return parsed.astimezone(ET)
            return datetime.combine(session_date, datetime_time(16, 0), tzinfo=ET)

        if timeframe == "1Day":
            local_index = index.tz_convert(ET)
            mask = [now_et >= session_close(timestamp.date()) for timestamp in local_index]
        elif timeframe == "1Hour":
            local_index = index.tz_convert(ET)
            now_utc = pd.Timestamp(now_et).tz_convert(UTC)
            mask = [
                pd.Timestamp(
                    min(
                        timestamp.to_pydatetime() + timedelta(hours=1),
                        session_close(timestamp.date()),
                    )
                ).tz_convert(UTC)
                <= now_utc
                for timestamp in local_index
            ]
        else:
            seconds = TIMEFRAME_SECONDS[timeframe]
            now_utc = pd.Timestamp(now_et).tz_convert(UTC)
            mask = index + pd.to_timedelta(seconds, unit="s") <= now_utc
        return frame.loc[mask]

    @classmethod
    def _definition_required_bars(cls, definition: RuleDefinition) -> int:
        return required_history(definition)

    async def _record_connection_failure(self, exc: Exception) -> None:
        now = datetime.now(UTC)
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
        alert_dispatcher.schedule_alert(
            self.user_id,
            severity="critical",
            category="broker_disconnect",
            message=f"券商连接异常，本轮全部策略已安全跳过：{exc}",
            details={"error_type": type(exc).__name__},
            dedup_key="broker_disconnect",
        )

    async def _record_connection_recovery(self) -> None:
        if not self._connection_failure_active:
            return
        self._connection_failure_active = False
        await self.log("info", "connection", "Alpaca 连接已恢复，策略评估自动继续")
        alert_dispatcher.schedule_alert(
            self.user_id,
            severity="info",
            category="broker_reconnect",
            message="券商连接已恢复，策略评估自动继续",
            dedup_key="broker_reconnect",
        )

    def _managed_cash_qty(self, db, settings, positions):
        if (
            not settings
            or not settings.cash_sweep_enabled
            or not getattr(self.alpaca, "paper", False)
        ):
            return 0.0
        return auxiliary.verified_cash(
            db,
            self.user_id,
            order_state.account_scope(self.alpaca),
            settings.cash_sweep_symbol.upper(),
            positions,
        )

    def _enrich_open_orders(
        self, orders: list[dict[str, Any]], positions: list[dict] | None = None
    ) -> list[dict[str, Any]]:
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
        notional_by_id = {record.id: record.notional for record in records if record.notional}
        for order in enriched:
            order["_estimated_notional"] = notional_by_id.get(str(order.get("id", "")))
        if positions is not None:
            self._reserve_unobserved_entries(enriched, positions)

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

    def _reserve_unobserved_entries(self, orders: list[dict], positions: list[dict]) -> None:
        """Carry pre-POST quantities across evaluations and restarts until the position catches up."""
        by_id = {str(row.get("id")): row for row in orders}
        scope = order_state.account_scope(self.alpaca)
        with SessionLocal() as db:
            rows = db.execute(
                select(OrderRecord, Signal)
                .join(Signal, Signal.id == OrderRecord.signal_id)
                .where(
                    OrderRecord.user_id == self.user_id,
                    Signal.user_id == self.user_id,
                    OrderRecord.account_scope == scope,
                    OrderRecord.purpose == execution_scope.ROLE_ENTRY,
                    Signal.payload["exposure_pending"].as_boolean().is_(True),
                )
                .order_by(OrderRecord.submitted_at, OrderRecord.id)
            ).all()
            expected: dict[str, float] = {}
            for record, signal in rows:
                data = signal.payload or {}
                direction = -1 if signal.action == "short" else 1
                symbol = record.symbol
                before = direction * as_float(data.get("broker_qty_before_submit"))
                position = direction * self._position_qty(positions, symbol)
                base = max(before, expected.get(symbol, before))
                row = by_id.get(record.id)
                filled = max(record.filled_qty, as_float((row or {}).get("filled_qty")))
                expected[symbol] = base + filled
                reflected = min(filled, max(0.0, position - base))
                terminal = record.status in TERMINAL_ORDER_STATUSES and record.status != "replaced"
                if terminal and (
                    reflected >= filled - 1e-6
                    or (
                        filled > 0
                        and not db.scalar(
                            select(StrategyPosition.id).where(
                                StrategyPosition.user_id == self.user_id,
                                StrategyPosition.symbol == symbol,
                                StrategyPosition.strategy_id == signal.strategy_id,
                                StrategyPosition.qty != 0,
                            )
                        )
                    )
                ):
                    signal.payload = {**data, "exposure_pending": False}
                    continue
                if row is None:
                    row = {
                        "id": record.id,
                        "client_order_id": record.client_order_id,
                        "symbol": symbol,
                        "side": record.side,
                        "qty": record.qty,
                        "status": "reserved",
                        "filled_qty": filled,
                        "_entry": True,
                        "_estimated_notional": record.notional or data.get("notional"),
                    }
                    orders.append(row)
                # Preserve actual order/fill fields for the safety audit. Only
                # risk valuation uses the amount not reflected in this snapshot.
                total = as_float(record.qty) or as_float(data.get("qty"))
                outstanding = max(0, (filled if terminal else total) - reflected)
                if total > 0:
                    row["_reserved_notional"] = (
                        as_float(record.notional or data.get("notional")) * outstanding / total
                    )
            if db.dirty:
                db.commit()

    def _has_pending_reconciliation(
        self,
        strategy_id: str,
        symbol: str,
        *,
        state: StrategyEvaluationState | None = None,
    ) -> bool:
        """Return whether any unresolved order intent blocks another signal.

        Option intents are stored under the contract symbol and block their underlying.
        """
        target = symbol.upper()
        if state is not None:
            return target in state.unresolved_symbols
        with SessionLocal() as db:
            symbols = db.scalars(
                select(Signal.symbol).where(
                    Signal.user_id == self.user_id,
                    Signal.strategy_id == strategy_id,
                    Signal.status.in_(UNRESOLVED_ORDER_STATUSES),
                )
            ).all()
        return any(
            str(item).upper() == target
            or (is_option_symbol(item) and underlying_of(item) == target)
            for item in symbols
        )

    def _entry_state(
        self,
        strategy_id: str,
        symbol: str,
        definition: RuleDefinition,
        *,
        include_fill: bool = False,
        state: StrategyEvaluationState | None = None,
    ):
        """Entries in the open position and the signal bar of the latest filled entry.

        Options are tracked per contract; the underlying aggregates its contracts.
        """
        target = symbol.upper()
        if state is not None:
            if definition.is_option:
                rows = state.option_positions_by_underlying.get(target, ())
            else:
                rows = state.positions_by_symbol.get(target, ())
        else:
            with SessionLocal() as db:
                rows = list(
                    db.scalars(
                        select(StrategyPosition).where(
                            StrategyPosition.user_id == self.user_id,
                            StrategyPosition.strategy_id == strategy_id,
                        )
                    ).all()
                )
            if definition.is_option:
                rows = [
                    row
                    for row in rows
                    if is_option_symbol(row.symbol) and underlying_of(row.symbol) == target
                ]
            else:
                rows = [row for row in rows if row.symbol.upper() == target]
        entries = sum(int(row.entry_count or 0) for row in rows if abs(row.qty or 0) > 1e-9)
        latest = max(
            (row for row in rows if row.last_entry_bar is not None),
            key=lambda row: (
                order_state.parse_time(row.last_entry_bar) or datetime.min.replace(tzinfo=UTC)
            ),
            default=None,
        )
        anchor = order_state.parse_time(latest.last_entry_bar) if latest else None
        if include_fill:
            return (
                entries,
                anchor,
                (order_state.parse_time(latest.last_entry_fill_at) if latest else None),
            )
        return entries, anchor

    def _entry_block(
        self,
        strategy_id: str,
        symbol: str,
        definition: RuleDefinition,
        frame: pd.DataFrame,
        has_position: bool,
        *,
        state: StrategyEvaluationState | None = None,
    ) -> str:
        """Shared pyramiding, max_additions and bar-counted cooldown rule (see entry_decision)."""
        entries, anchor, filled = self._entry_state(
            strategy_id,
            symbol,
            definition,
            include_fill=True,
            state=state,
        )
        if has_position and entries <= 0:
            entries = 1
        return entry_eligibility(
            definition,
            has_position=has_position,
            entries=entries,
            bars_since=bars_since_fill(frame.index, filled)
            if filled
            else bars_since_entry(frame.index, anchor),
        )

    @staticmethod
    def _entry_time_in_force(payload: dict[str, Any]) -> str:
        """Bracket legs inherit the entry's TIF; DAY legs expire at the close.

        A market entry fills at once, so GTC only keeps its stop/take legs alive
        overnight, matching the backtest where protection persists until exit.
        """
        if (
            str(payload.get("order_type") or "market") == "market"
            and payload.get("stop_price") is not None
            and payload.get("take_price") is not None
        ):
            return "gtc"
        return str(payload.get("time_in_force") or "day")

    def _fractionable(self, asset: dict[str, Any]) -> bool:
        """Fractional quantities need both the asset and the broker connection to allow them."""
        return bool(asset.get("fractionable", True)) and bool(
            getattr(self.alpaca, "supports_fractional", True)
        )

    def _validation_entry_reason(
        self, strategy_id, definition, *, signal_id=None, qty=None, notional=None
    ):
        validation = definition.paper_validation
        if validation is None:
            return ""
        if not getattr(self.alpaca, "paper", True):
            return "Paper验证规则不能在真实账户执行"
        if datetime.now(UTC) >= validation.expires_at:
            return "Paper验证已到截止时间"
        with SessionLocal() as db:
            statement = select(Signal.id).where(
                Signal.user_id == self.user_id,
                Signal.strategy_id == strategy_id,
                Signal.action.in_(ENTRY_ACTIONS),
            )
            if signal_id:
                statement = statement.where(Signal.id != signal_id)
            attempts = len(db.scalars(statement).all())
        if attempts >= validation.max_entries:
            return "Paper验证已达到最大买入次数"
        if qty is not None and qty > validation.max_quantity + 1e-9:
            return "Paper验证超过单次股数/张数上限"
        if notional is not None and notional > validation.max_notional + 0.01:
            return "Paper验证超过单次金额上限"
        return ""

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
    ) -> str | None:
        blocked = await asyncio.to_thread(self._entry_freeze, symbol, open_orders, positions)
        if blocked:
            await self._log_throttled(strategy, symbol, f"{strategy.name}/{symbol}：{blocked}")
            return "protection_blocked"
        if definition.order.trailing_stop and not getattr(
            self.alpaca, "supports_trailing_stop", True
        ):
            await self.log(
                "warning", "risk", f"{strategy.name}: 当前券商接入不支持移动止损，未创建买单"
            )
            return None
        short = definition.is_short
        price = float(frame.iloc[-1]["close"])
        equity = as_float(account.get("equity"))
        config = definition.position
        atr_value = latest_atr(
            frame, definition.order.stop_loss.atr_period if definition.order.stop_loss else 14
        )
        stop_price = self._guard_price(
            price, definition.order.stop_loss, atr_value, False, short=short
        )
        take_atr = (
            latest_atr(frame, definition.order.take_profit.atr_period)
            if definition.order.take_profit
            else None
        )
        take_price = self._guard_price(
            price, definition.order.take_profit, take_atr, True, short=short
        )
        # Same sizing rule as the backtester (entry_decision.requested_entry_qty).
        qty = requested_entry_qty(definition, equity, price, stop_price)
        if budget_cap is not None and price > 0:
            qty = min(qty, max(0.0, budget_cap) / price)
        requested_qty = qty
        if qty <= 0:
            await self.log(
                "warning",
                "risk",
                f"{symbol} 无法计算风险仓位"
                if config.mode == "risk_based"
                else f"{symbol} 仓位数量无效",
            )
            return None

        try:
            asset = await asyncio.to_thread(self.alpaca.get_asset, symbol)
        except Exception:
            # Tradability is mandatory for every entry. Stop fan-out for this
            # cycle, but allow the next cycle to make one controlled retry.
            self._abort_new_orders_for_cycle = True
            raise
        if short:
            blocked = await asyncio.to_thread(
                self._short_entry_block_reason, account, asset, positions, symbol
            )
            if blocked:
                await self.log("warning", "risk", f"{strategy.name}/{symbol}: {blocked}")
                return None
        qty = normalize_entry_qty(
            qty, definition, fractionable=self._fractionable(asset) and not short
        )
        desired_notional = qty * price
        decision_audit = {
            "requested_qty": requested_qty,
            "requested_notional": requested_qty * price,
            "approved_qty": qty,
            "approved_notional": desired_notional,
            "price": price,
            "equity": equity,
            "buying_power": as_float(account.get("buying_power")),
            **({"budget_cap": budget_cap} if budget_cap is not None else {}),
        }
        validation_reason = await asyncio.to_thread(
            self._validation_entry_reason,
            strategy.id,
            definition,
            qty=qty,
            notional=desired_notional,
        )
        if validation_reason:
            await self.log(
                "warning", "validation", f"{strategy.name}/{symbol}: {validation_reason}"
            )
            return None
        if qty <= 0:
            await self.log(
                "warning", "risk", f"{strategy.name}/{symbol}: 预算不足以购买符合保护单要求的整股"
            )
            return None

        def _check_entry_risk(db):
            risk_settings = db.scalar(
                select(RiskSettings).where(RiskSettings.user_id == self.user_id)
            )
            state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
            max_age = max(
                risk_settings.stale_data_seconds, TIMEFRAME_SECONDS[definition.timeframe] * 3
            )
            bar_timestamp = frame.index[-1].to_pydatetime()
            if bar_timestamp.tzinfo is None:
                bar_timestamp = bar_timestamp.replace(tzinfo=UTC)
            # Same rule as order revalidation and backtests: the previous
            # session's final completed bar is actionable at the next open.
            data_fresh = self._entry_intent_is_fresh(
                bar_timestamp,
                bar_timestamp,
                definition.timeframe,
                datetime.now(UTC),
                max_age,
                self._frame_session_close(frame, bar_timestamp),
            )
            decision = self.risk.check_entry(
                managed_cash_qty=self._managed_cash_qty(db, risk_settings, positions),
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
            return decision

        decision = await _run_db(_check_entry_risk)
        if not decision.allowed:
            await self.log(
                "warning",
                "risk",
                f"{strategy.name}/{symbol}: {decision.reason}",
                {
                    "decision": {
                        **decision_audit,
                        "allowed": False,
                        "reason": decision.reason,
                        "approved_qty": 0,
                        "approved_notional": 0,
                    },
                    "strategy_id": strategy.id,
                    "symbol": symbol,
                    "bar_timestamp": frame.index[-1].isoformat(),
                },
            )
            if decision.halt_engine:
                await self.halt_new_risk(decision.reason, kind="circuit_breaker")
            return "risk_rejected"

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
                **(
                    {
                        "direction": "short",
                        # Borrow and margin facts seen when the short was decided (audit trail).
                        "borrow": {
                            "shortable": asset.get("shortable"),
                            "easy_to_borrow": asset.get("easy_to_borrow"),
                            "marginable": asset.get("marginable"),
                            "locate_fee": 0.0,
                            "account_multiplier": account.get("multiplier"),
                            "shorting_enabled": account.get("shorting_enabled"),
                        },
                    }
                    if short
                    else {}
                ),
                "qty": qty,
                "notional": desired_notional,
                "original_qty": qty,
                "original_notional": desired_notional,
                "decision": {**decision_audit, "allowed": True, "reason": ""},
                "data_feed": frame.attrs.get("data_feed") or getattr(self.alpaca, "feed", None),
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
            return None
        await self._submit_pending_signal(
            signal.id,
            open_orders,
            account=account,
            positions=positions,
            clock=clock,
            reference_bars={(definition.timeframe, symbol.upper()): (timestamp, price, frame)},
            recover_existing=False,
        )

        def _signal_outcome(db) -> str:
            saved = db.get(Signal, signal.id)
            return "entry_signal" if saved.status == "submitted" else saved.status

        return await _run_db(_signal_outcome)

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
            f"{self.user_id}:{strategy_id}:{symbol.upper()}:{timestamp.isoformat()}:{action}"
        ).encode()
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
        async with self._control_lock:

            def _check_and_persist(db) -> Signal | None:
                state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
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

            return await _run_db(_check_and_persist)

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
            f"{self.user_id}:{strategy.id}:{symbol.upper()}:{timestamp.isoformat()}:{action}"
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
                payload={
                    **payload,
                    "paper": bool(getattr(self.alpaca, "paper", True)),
                    "broker": getattr(self.alpaca, "broker_name", "alpaca"),
                },
            )
            db.add(signal)
            try:
                db.commit()
                db.refresh(signal)
                return signal
            except IntegrityError:
                db.rollback()
                existing = db.scalar(select(Signal).where(Signal.unique_key == unique_key))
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
        reference_bars: dict[tuple[str, str], tuple[datetime, float, pd.DataFrame]] | None = None,
    ) -> None:
        signal_ids = await asyncio.to_thread(self._pending_submission_ids)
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
    def _remove_pending_reservation(open_orders: list[dict[str, Any]], signal_id: str) -> None:
        open_orders[:] = [
            order for order in open_orders if str(order.get("id", "")) != f"pending:{signal_id}"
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

    @staticmethod
    def _apply_retry_state(
        state: dict[str, Any],
        status: str,
        *,
        error: Exception | None = None,
        extra: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        updated = dict(state)
        if error is not None:
            attempt_time = now or datetime.now(UTC)
            attempts = int(updated.get("attempts") or 0) + 1
            updated["error"] = str(error)
            updated["attempts"] = attempts
            updated["last_attempt_at"] = attempt_time.isoformat()
            if status in UNRESOLVED_ORDER_STATUSES:
                delay = min(300, 15 * (2 ** min(attempts - 1, 4)))
                updated["next_attempt_at"] = (attempt_time + timedelta(seconds=delay)).isoformat()
        if status not in UNRESOLVED_ORDER_STATUSES:
            updated.pop("next_attempt_at", None)
        if extra:
            updated.update(extra)
        return updated

    def _upsert_signal_order_record(
        self,
        db: Any,
        signal: Signal,
        order: dict[str, Any],
        *,
        order_id: str,
        client_order_id: str,
        side: str,
        order_type: str,
        qty: float | None,
        purpose: str,
        notional: float | None = None,
    ) -> OrderRecord:
        record = db.scalar(
            select(OrderRecord).where(
                OrderRecord.user_id == self.user_id,
                ((OrderRecord.id == order_id) | (OrderRecord.client_order_id == client_order_id)),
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
                side=side,
                order_type=order_type,
                qty=qty,
                notional=notional,
                status=str(order.get("status", "accepted")),
                filled_qty=0.0,
                raw=order,
            )
            db.add(record)
            db.flush()
        record.purpose = purpose
        order_state.observe(record, order)
        self._apply_fill_delta(db, record, order)
        return record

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
            signal.payload = self._apply_retry_state(
                signal.payload or {}, status, error=error, extra=extra
            )
            signal.status = status
            db.commit()
            db.refresh(signal)
            return signal

    def _save_submitted_order(self, signal_id: str, order: dict[str, Any]) -> Signal:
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
            record = self._upsert_signal_order_record(
                db,
                signal,
                order,
                order_id=order_id,
                client_order_id=client_order_id,
                side=ORDER_SIDE_FOR_ACTION.get(signal.action, signal.action),
                order_type=str(order.get("type") or payload.get("order_type") or "market"),
                qty=as_float(order.get("qty") or payload.get("qty")) or None,
                notional=(
                    as_float(payload.get("notional")) or None
                    if signal.action in ENTRY_ACTIONS
                    else None
                ),
                purpose=(
                    execution_scope.ROLE_ENTRY
                    if signal.action in ENTRY_ACTIONS
                    else execution_scope.ROLE_EXIT
                ),
            )
            self._register_order_legs(db, record, order)
            remote_status = str(order.get("status", "accepted")).lower()
            signal.status = "rejected" if remote_status in {"rejected", "expired"} else "submitted"
            signal_payload = {
                **payload,
                "submitted_order_id": order_id,
                "submitted_at": datetime.now(UTC).isoformat(),
            }
            signal_payload.pop("next_attempt_at", None)
            # A retried submit that finally succeeded is not an error; keep the earlier reason as history.
            if signal_payload.get("error"):
                signal_payload["last_retry_error"] = signal_payload.pop("error")
            signal.payload = signal_payload
            db.commit()
            db.refresh(signal)
            return signal

    @staticmethod
    def _trailing_intent_status_expr():
        return func.json_extract(
            Signal.payload,
            literal_column("'$.trailing_stop_intent.status'"),
        )

    @staticmethod
    def _trailing_stop_config_expr():
        return func.json_extract(
            Signal.payload,
            literal_column("'$.trailing_stop'"),
        )

    def _apply_trailing_intent_to_signal(
        self,
        signal: Signal,
        strategy_id: str,
        symbol: str,
        qty: float,
        mode: str,
        value: float,
    ) -> bool:
        payload = dict(signal.payload or {})
        existing = payload.get("trailing_stop_intent") or {}
        if existing.get("status") in {
            "pending_submission",
            "pending_reconciliation",
            "submitted",
        }:
            return False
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
        return True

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
            if self._apply_trailing_intent_to_signal(
                signal,
                strategy_id,
                symbol,
                qty,
                mode,
                value,
            ):
                db.commit()

    def _pending_trailing_signal_ids_query(self):
        return select(Signal).where(
            Signal.user_id == self.user_id,
            self._trailing_intent_status_expr().in_(UNRESOLVED_ORDER_STATUSES),
        )

    def _pending_trailing_signal_ids_in_session(self, db) -> list[str]:
        now = datetime.now(UTC)
        signals = db.scalars(self._pending_trailing_signal_ids_query()).all()
        result: list[str] = []
        for signal in signals:
            intent = (signal.payload or {}).get("trailing_stop_intent") or {}
            if intent.get("status") in UNRESOLVED_ORDER_STATUSES and self._is_retry_due(
                intent, now
            ):
                result.append(signal.id)
        return result

    def _pending_trailing_signal_ids(self) -> list[str]:
        with SessionLocal() as db:
            return self._pending_trailing_signal_ids_in_session(db)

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
            intent = self._apply_retry_state(intent, status, error=error, extra=extra)
            payload["trailing_stop_intent"] = intent
            signal.payload = payload
            db.commit()
            return intent

    def _save_trailing_order(self, signal_id: str, order: dict[str, Any]) -> None:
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
            self._upsert_signal_order_record(
                db,
                signal,
                order,
                order_id=order_id,
                client_order_id=client_order_id,
                side="sell",
                order_type="trailing_stop",
                qty=as_float(order.get("qty") or intent.get("qty")) or None,
                purpose=execution_scope.ROLE_PROTECTIVE,
            )
            intent.update(
                {
                    "status": "submitted",
                    "order_id": order_id,
                    "submitted_at": datetime.now(UTC).isoformat(),
                }
            )
            intent.pop("next_attempt_at", None)
            payload["trailing_stop_intent"] = intent
            signal.payload = payload
            db.commit()

    async def _submit_pending_trailing_intent(
        self, signal_id: str, *, recover_existing: bool = True
    ) -> bool:
        def _load_intent(db):
            signal = db.get(Signal, signal_id)
            if signal is None:
                return None, None, None
            intent = dict((signal.payload or {}).get("trailing_stop_intent") or {})
            return signal.strategy_id, signal.symbol, intent

        strategy_id, symbol, intent = await _run_db(_load_intent)
        if intent is None:
            return True
        if intent.get("status") not in {
            "pending_submission",
            "pending_reconciliation",
        }:
            return True
        client_order_id = str(intent.get("client_order_id") or "")
        if not client_order_id:
            await asyncio.to_thread(
                self._update_trailing_intent,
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
                await asyncio.to_thread(
                    self._update_trailing_intent, signal_id, intent["status"], error=exc
                )
                return False
            if existing is not None:
                await asyncio.to_thread(self._save_trailing_order, signal_id, existing)
                return True

        def _check_running_and_owned(db) -> tuple[bool, float]:
            state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
            if state is None or state.status != "running":
                return False, 0.0
            return True, self._owned_qty(strategy_id, symbol)

        running, owned_qty = await _run_db(_check_running_and_owned)
        if not running:
            # Pausing the engine must be a hard no-new-POST boundary. We still
            # perform the lookup above so an order accepted before the pause is
            # never lost locally.
            return False

        qty = min(as_float(intent.get("qty")), owned_qty)
        if qty <= 0:
            await asyncio.to_thread(
                self._update_trailing_intent,
                signal_id,
                "cancelled",
                extra={"resolution": "no_strategy_owned_position"},
            )
            return True
        try:
            start_epoch = self._control_epoch
            expected_account = order_state.account_scope(self.alpaca)
            async with self._submission_freeze_lock, self._broker_post_lock:
                async with self._control_lock:
                    current_running = (
                        self._control_epoch == start_epoch
                        and order_state.account_scope(self.alpaca) == expected_account
                        and await _run_db(
                            lambda db: (
                                (
                                    state := db.scalar(
                                        select(EngineState).where(
                                            EngineState.user_id == self.user_id
                                        )
                                    )
                                )
                                is not None
                                and state.status == "running"
                            )
                        )
                    )
                if not current_running:
                    return False
                await self._verify_long_only_sell_capacity(
                    symbol,
                    qty,
                    client_order_id,
                    strategy_id=strategy_id,
                )
                async with self._control_lock:
                    still_allowed = (
                        self._control_epoch == start_epoch
                        and order_state.account_scope(self.alpaca) == expected_account
                        and await _run_db(
                            lambda db: (
                                (
                                    state := db.scalar(
                                        select(EngineState).where(
                                            EngineState.user_id == self.user_id
                                        )
                                    )
                                )
                                is not None
                                and state.status == "running"
                            )
                        )
                    )
                if not still_allowed:
                    return False
                order = await asyncio.to_thread(
                    self.alpaca.submit_trailing_stop,
                    symbol,
                    qty,
                    str(intent.get("mode") or "percent"),
                    as_float(intent.get("value")),
                    client_order_id,
                )
        except LongOnlyInvariantError as exc:
            await asyncio.to_thread(
                self._update_trailing_intent,
                signal_id,
                "cancelled",
                extra={"resolution": "long_only_quarantine", "error": str(exc)},
            )
            await self.log("critical", "risk", f"{symbol}: {exc}")
            return False
        except AlpacaAmbiguousOrderError as exc:
            await asyncio.to_thread(
                self._update_trailing_intent, signal_id, "pending_reconciliation", error=exc
            )
            return False
        except AlpacaTransientError as exc:
            await asyncio.to_thread(
                self._update_trailing_intent, signal_id, "pending_submission", error=exc
            )
            return False
        except Exception as exc:
            await asyncio.to_thread(self._update_trailing_intent, signal_id, "rejected", error=exc)
            await self.log("error", "order", f"{symbol} 创建移动止损失败: {exc}")
            return True
        await asyncio.to_thread(self._save_trailing_order, signal_id, order)
        return True

    async def _resume_pending_trailing_intents(self, signal_ids: list[str] | None = None) -> None:
        if signal_ids is None:
            signal_ids = await asyncio.to_thread(self._pending_trailing_signal_ids)
        if not signal_ids:
            return
        if not self._reconciliation_connection_ready(self._alpaca_connection_status()):
            await self._log_pending_connection_wait(
                len(signal_ids),
                str(self._alpaca_connection_status().get("state") or "unknown"),
            )
            return
        for signal_id in signal_ids:
            if not await self._submit_pending_trailing_intent(signal_id):
                break

    def _missing_trailing_intent_entries_query(self):
        trailing_order = aliased(OrderRecord)
        status_expr = self._trailing_intent_status_expr()
        has_trailing_order = exists(
            select(1).where(
                trailing_order.user_id == self.user_id,
                trailing_order.signal_id == OrderRecord.signal_id,
                trailing_order.order_type == "trailing_stop",
            )
        )
        return (
            select(OrderRecord, Signal)
            .join(Signal, Signal.id == OrderRecord.signal_id)
            .where(
                OrderRecord.user_id == self.user_id,
                OrderRecord.side == "buy",
                OrderRecord.filled_qty > 0,
                OrderRecord.strategy_id.is_not(None),
                OrderRecord.signal_id.is_not(None),
                Signal.user_id == self.user_id,
                self._trailing_stop_config_expr().is_not(None),
                or_(
                    status_expr.is_(None),
                    status_expr.not_in(
                        ("pending_submission", "pending_reconciliation", "submitted")
                    ),
                ),
                ~has_trailing_order,
            )
        )

    async def _ensure_trailing_intents_for_filled_entries(self) -> None:
        def _ensure_intents(db) -> list[str]:
            candidates = db.execute(self._missing_trailing_intent_entries_query()).all()
            dirty = False
            for record, signal in candidates:
                status = str(record.status or "").lower()
                requested_qty = as_float(record.qty)
                fill_is_complete = requested_qty > 0 and record.filled_qty + 1e-9 >= requested_qty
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
                trailing = (signal.payload or {}).get("trailing_stop")
                if trailing is None:
                    continue
                if self._apply_trailing_intent_to_signal(
                    signal,
                    str(record.strategy_id),
                    record.symbol,
                    record.filled_qty,
                    str(trailing.get("mode") or "percent"),
                    as_float(trailing.get("value")),
                ):
                    dirty = True
            if dirty:
                db.commit()
            return self._pending_trailing_signal_ids_in_session(db)

        pending_signal_ids = await _run_db(_ensure_intents)
        await self._resume_pending_trailing_intents(pending_signal_ids)

    @staticmethod
    def _preflight_entry_revalidation(
        strategy, payload, account, positions, clock, *, require_option: bool = False
    ):
        if account is None or positions is None or clock is None:
            return "wait", "缺少最新账户风险快照，订单意图继续等待", False, {}
        if not bool(clock.get("is_open")):
            return "wait", "当前不在美股常规交易时段", False, {}
        try:
            definition = RuleDefinition.model_validate(strategy.definition)
        except Exception:
            return "reject", "策略定义已失效", False, {}
        if require_option and not definition.is_option:
            return "reject", "策略已不再交易期权，旧期权意图已取消", False, {}
        intent_strategy_version = payload.get("strategy_version")
        if intent_strategy_version is not None and int(intent_strategy_version) != strategy.version:
            return "reject", "策略版本已变化，旧入场意图已安全取消", False, {}
        return definition

    async def _revalidate_entry_bar_freshness(
        self,
        signal,
        definition,
        payload,
        reference_bars,
        lookup_symbol: str,
        missing_bar_reason: str,
        now: datetime | None = None,
    ):
        bar_ts = signal.bar_timestamp
        bar_ts = bar_ts.replace(tzinfo=UTC) if bar_ts.tzinfo is None else bar_ts.astimezone(UTC)
        checked_at = datetime.now(UTC) if now is None else now

        def _load_stale_data_seconds(db) -> int | None:
            settings = db.scalar(select(RiskSettings).where(RiskSettings.user_id == self.user_id))
            state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
            return None if settings is None or state is None else settings.stale_data_seconds

        stale_data_seconds = await _run_db(_load_stale_data_seconds)
        if stale_data_seconds is None:
            return None, ("reject", "风险设置或引擎状态不存在", False, {})
        timeframe = str(payload.get("timeframe") or definition.timeframe)
        max_age = max(stale_data_seconds, TIMEFRAME_SECONDS[timeframe] * 3)
        latest_reference = (reference_bars or {}).get((timeframe, lookup_symbol.upper()))
        if latest_reference is None:
            return None, ("wait", missing_bar_reason, False, {})
        latest_bar_ts, _, latest_frame = latest_reference
        if latest_bar_ts.tzinfo is None:
            latest_bar_ts = latest_bar_ts.replace(tzinfo=UTC)
        if not self._entry_intent_is_fresh(
            bar_ts,
            latest_bar_ts.astimezone(UTC),
            timeframe,
            checked_at,
            max_age,
            self._frame_session_close(latest_frame, bar_ts),
        ):
            return None, ("reject", "入场信号对应K线或交易时段已过期", False, {})
        return (stale_data_seconds, max_age, latest_frame), None

    async def _revalidate_entry_risk(
        self,
        signal,
        definition,
        payload,
        open_orders,
        account,
        positions,
        asset,
        clock,
        desired_notional: float,
        quote_timestamp: datetime,
        max_age: int,
        reference_price: float,
    ):
        own_client_id = str(payload.get("client_order_id") or "")
        risk_open_orders = [
            order
            for order in open_orders
            if str(order.get("client_order_id") or "") != own_client_id
            and str(order.get("id") or "") != f"pending:{signal.id}"
        ]

        def _check_entry_risk(db):
            settings = db.scalar(select(RiskSettings).where(RiskSettings.user_id == self.user_id))
            state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
            decision = self.risk.check_entry(
                managed_cash_qty=self._managed_cash_qty(db, settings, positions),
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
                settings=settings,
                state=state,
                strategy_max_symbol_pct=definition.risk.max_symbol_pct,
                strategy_max_positions=definition.risk.max_positions,
                open_orders=risk_open_orders,
                reference_price=reference_price,
            )
            db.commit()
            return decision, self._risk_settings_snapshot(settings)

        return await _run_db(_check_entry_risk)

    async def _revalidate_pending_entry(
        self,
        signal: Signal,
        strategy: Strategy,
        payload: dict[str, Any],
        open_orders: list[dict[str, Any]],
        account: dict[str, Any] | None,
        positions: list[dict[str, Any]] | None,
        clock: dict[str, Any] | None,
        reference_bars: dict[tuple[str, str], tuple[datetime, float, pd.DataFrame]] | None,
    ) -> tuple[str, str, bool, dict[str, Any]]:
        definition = self._preflight_entry_revalidation(
            strategy, payload, account, positions, clock
        )
        if isinstance(definition, tuple):
            return definition
        assert account is not None and positions is not None
        freshness, err = await self._revalidate_entry_bar_freshness(
            signal,
            definition,
            payload,
            reference_bars,
            signal.symbol.upper(),
            "缺少最新已完成K线，无法确认信号有效期",
        )
        if err is not None:
            return err
        stale_data_seconds, max_age, latest_frame = freshness

        try:
            quotes = await asyncio.to_thread(self.alpaca.get_latest_quotes, [signal.symbol])
        except Exception:
            self._abort_new_orders_for_cycle = True
            return "wait", "最新报价暂不可用，订单意图继续等待", False, {}
        quote = quotes.get(signal.symbol) or quotes.get(signal.symbol.upper()) or {}
        quote_timestamp = self._payload_datetime(quote.get("timestamp") or quote.get("t"))
        if quote_timestamp is None:
            return "wait", "最新报价缺少时间戳，订单意图继续等待", False, {}
        quote_checked_at = datetime.now(UTC)
        if (quote_checked_at - quote_timestamp).total_seconds() < -2 or (
            quote_checked_at - quote_timestamp
        ).total_seconds() > stale_data_seconds:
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
            reference_price = as_float(quote.get("ask_price") or quote.get("ap"))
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
        stop_price = self._guard_price(reference_price, stop_guard, stop_atr, False, short=short)
        take_price = self._guard_price(reference_price, take_guard, take_atr, True, short=short)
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
        original_notional = as_float(payload.get("original_notional") or payload.get("notional"))
        if original_qty > 0:
            qty = min(qty, original_qty)
        # A fixed-quantity instruction caps shares, not the old quote's estimated
        # notional. Recheck the new notional against risk limits below instead of
        # turning a one-share protected entry into zero shares after a price tick.
        if original_notional > 0 and config.mode != "fixed_qty":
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
            blocked = await asyncio.to_thread(
                self._short_entry_block_reason, account, asset, positions, signal.symbol
            )
            if blocked:
                return "reject", blocked, False, {}
        elif self._position_qty(positions, signal.symbol) < -1e-6:
            return "reject", "该标的存在空头持仓，不能同时买入做多", False, {}
        qty = normalize_entry_qty(
            qty, definition, fractionable=self._fractionable(asset) and not short
        )
        desired_notional = qty * reference_price
        if qty <= 0:
            return (
                "reject",
                "预算不足以做空符合保护单要求的整股"
                if short
                else "预算不足以购买符合保护单要求的整股",
                False,
                {},
            )
        validation_reason = await asyncio.to_thread(
            self._validation_entry_reason,
            strategy.id,
            definition,
            signal_id=signal.id,
            qty=qty,
            notional=desired_notional,
        )
        if validation_reason:
            return "reject", validation_reason, False, {}
        decision, risk_snapshot = await self._revalidate_entry_risk(
            signal,
            definition,
            payload,
            open_orders,
            account,
            positions,
            asset,
            clock,
            desired_notional,
            quote_timestamp,
            max_age,
            reference_price,
        )
        return (
            "allow" if decision.allowed else "reject",
            decision.reason,
            decision.halt_engine,
            {
                "qty": qty,
                "notional": desired_notional,
                "risk_reference_price": reference_price,
                "quote_time": quote_timestamp.isoformat(),
                "stop_price": stop_price,
                "take_price": take_price,
                "risk_settings_snapshot": risk_snapshot,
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
    def _option_contracts_for_budget(
        definition: RuleDefinition, equity: float, premium: float
    ) -> int:
        cost = premium * 100
        if cost <= 0:
            return 0
        config = definition.position
        if config.mode == "fixed_qty":
            return int(math.floor(config.value))
        budget = config.value if config.mode == "fixed_notional" else equity * config.value / 100
        return int(math.floor(budget / cost + 1e-9))

    async def _create_option_entry_signal(
        self,
        strategy: Strategy,
        definition: RuleDefinition,
        underlying: str,
        frame: pd.DataFrame,
        result: RuleResult,
        snapshot: EvaluationSnapshot,
    ) -> None:
        """Choose one listed contract for the underlying signal and persist a buy-to-open intent."""
        config = definition.option
        if config is None:
            return
        price = float(frame.iloc[-1]["close"])
        today = datetime.now(ET).date()
        strike_room = max(0.25, config.strike_offset_pct / 100 + 0.15)
        try:
            contracts = await asyncio.to_thread(
                self.alpaca.get_option_contracts,
                underlying,
                right=config.right,
                expiration_gte=today + timedelta(days=config.min_dte),
                expiration_lte=today + timedelta(days=config.max_dte),
                strike_gte=price * (1 - strike_room),
                strike_lte=price * (1 + strike_room),
            )
        except Exception:
            self._abort_new_orders_for_cycle = True
            raise
        contract = choose_contract(contracts, price, config, today)
        if contract is None:
            await self.log(
                "warning",
                "strategy",
                f"{strategy.name}/{underlying}: 没有符合到期日和行权价条件的{'看涨' if config.right == 'call' else '看跌'}期权合约",
            )
            return
        symbol = str(contract["symbol"]).upper()
        try:
            quotes = await asyncio.to_thread(self.alpaca.get_option_quotes, [symbol])
        except Exception:
            self._abort_new_orders_for_cycle = True
            raise
        bid, ask, _quote_time = self._option_quote(quotes, symbol)
        if ask <= 0:
            await self.log(
                "warning", "strategy", f"{strategy.name}/{symbol}: 期权暂无有效卖价，未创建买单"
            )
            return
        qty = self._option_contracts_for_budget(
            definition, as_float(snapshot.account.get("equity")), ask
        )
        if qty < 1:
            await self.log(
                "warning",
                "risk",
                f"{strategy.name}/{symbol}: 预算不足以买入 1 张期权（每张约 ${ask * 100:,.2f}）",
            )
            return
        validation_reason = await asyncio.to_thread(
            self._validation_entry_reason,
            strategy.id,
            definition,
            qty=qty,
            notional=qty * ask * 100,
        )
        if validation_reason:
            await self.log(
                "warning", "validation", f"{strategy.name}/{symbol}: {validation_reason}"
            )
            return
        timestamp = frame.index[-1].to_pydatetime()
        client_id = self._client_order_id(strategy.id, symbol, timestamp, "buy")
        notional = qty * ask * 100
        signal = await self._persist_order_intent(
            strategy,
            symbol,
            timestamp,
            "buy",
            ask,
            "；".join(result.labels) or "入场条件成立",
            {
                "intent_version": 1,
                "strategy_version": strategy.version,
                "client_order_id": client_id,
                "side": "buy",
                "instrument": "option",
                "underlying": underlying.upper(),
                "underlying_price": price,
                "contract": {
                    key: contract.get(key)
                    for key in (
                        "symbol",
                        "expiration_date",
                        "strike_price",
                        "type",
                        "open_interest",
                        "status",
                        "tradable",
                    )
                },
                "qty": qty,
                "notional": notional,
                "original_qty": qty,
                "original_notional": notional,
                "order_type": definition.order.type,
                "time_in_force": "day",
                "limit_price": round_option_price(
                    ask * (1 + definition.order.limit_offset_bps / 10_000), "buy"
                ),
                "stop_price": None,
                "take_price": None,
                "timeframe": definition.timeframe,
                "trailing_stop": None,
            },
        )
        if signal is None:
            return
        await self._submit_pending_signal(
            signal.id,
            snapshot.open_orders,
            account=snapshot.account,
            positions=snapshot.positions,
            clock=snapshot.clock,
            reference_bars={(definition.timeframe, underlying.upper()): (timestamp, price, frame)},
            recover_existing=False,
        )

    async def _revalidate_option_entry(
        self,
        signal: Signal,
        strategy: Strategy,
        payload: dict[str, Any],
        open_orders: list[dict[str, Any]],
        account: dict[str, Any] | None,
        positions: list[dict[str, Any]] | None,
        clock: dict[str, Any] | None,
        reference_bars: dict[tuple[str, str], tuple[datetime, float, pd.DataFrame]] | None,
    ) -> tuple[str, str, bool, dict[str, Any]]:
        """Option counterpart of _revalidate_pending_entry: fresh signal, live quote, budget and risk."""
        definition = self._preflight_entry_revalidation(
            strategy, payload, account, positions, clock, require_option=True
        )
        if isinstance(definition, tuple):
            return definition
        assert account is not None and positions is not None
        unsupported = self._supports(definition)
        if unsupported:
            return "reject", unsupported, False, {}
        option_config = definition.option
        if option_config is None:
            return "reject", "策略缺少期权配置", False, {}
        parsed = parse_option_symbol(signal.symbol)
        if parsed is None:
            return "reject", "期权合约代码无效", False, {}
        now = datetime.now(UTC)
        if days_to_expiry(parsed.expiration, now.astimezone(ET)) <= option_config.close_dte:
            return "reject", "合约已临近到期，不再开仓", False, {}
        freshness, err = await self._revalidate_entry_bar_freshness(
            signal,
            definition,
            payload,
            reference_bars,
            str(payload.get("underlying") or parsed.root).upper(),
            "缺少标的最新已完成K线，无法确认信号有效期",
            now,
        )
        if err is not None:
            return err
        stale_data_seconds, max_age, _latest_frame = freshness
        try:
            quotes = await asyncio.to_thread(self.alpaca.get_option_quotes, [signal.symbol])
        except Exception:
            self._abort_new_orders_for_cycle = True
            return "wait", "期权报价暂不可用，订单意图继续等待", False, {}
        bid, ask, quote_time = self._option_quote(quotes, signal.symbol)
        if quote_time is None:
            return "wait", "期权报价缺少时间戳，订单意图继续等待", False, {}
        age = (datetime.now(UTC) - quote_time).total_seconds()
        if age < -2 or age > stale_data_seconds:
            return "wait", "期权报价已过期，订单意图继续等待", False, {}
        if ask <= 0 or bid <= 0:
            return "wait", "期权买卖价无效，订单意图继续等待", False, {}
        spread_pct = (ask - bid) / ((ask + bid) / 2) * 100
        if spread_pct > option_config.max_spread_pct:
            return (
                "reject",
                f"期权买卖价差 {spread_pct:.1f}% 超过上限 {option_config.max_spread_pct:.1f}%",
                False,
                {},
            )
        order_type = str(payload.get("order_type") or "market")
        limit_price = round_option_price(
            ask * (1 + definition.order.limit_offset_bps / 10_000), "buy"
        )
        premium = limit_price if order_type == "limit" else ask
        qty = self._option_contracts_for_budget(
            definition, as_float(account.get("equity")), premium
        )
        original_qty = as_float(payload.get("original_qty") or payload.get("qty"))
        if original_qty > 0:
            qty = min(qty, int(original_qty))
        if qty < 1:
            return "reject", "预算不足以买入 1 张期权", False, {}
        desired_notional = qty * premium * 100
        validation_reason = await asyncio.to_thread(
            self._validation_entry_reason,
            strategy.id,
            definition,
            signal_id=signal.id,
            qty=qty,
            notional=desired_notional,
        )
        if validation_reason:
            return "reject", validation_reason, False, {}
        try:
            contract = await asyncio.to_thread(self.alpaca.get_option_contract, signal.symbol)
        except Exception:
            self._abort_new_orders_for_cycle = True
            return "wait", "期权合约状态暂不可用，订单意图继续等待", False, {}
        asset = {
            "tradable": contract.get("tradable", False),
            "status": contract.get("status", "inactive"),
            "fractionable": False,
        }
        decision, risk_snapshot = await self._revalidate_entry_risk(
            signal,
            definition,
            payload,
            open_orders,
            account,
            positions,
            asset,
            clock,
            desired_notional,
            quote_time,
            max_age,
            premium * 100,
        )
        return (
            "allow" if decision.allowed else "reject",
            decision.reason,
            decision.halt_engine,
            {
                "qty": qty,
                "notional": desired_notional,
                "risk_reference_price": premium,
                "limit_price": limit_price,
                "option_bid": bid,
                "option_ask": ask,
                "quote_time": quote_time.isoformat(),
                "risk_settings_snapshot": risk_snapshot,
            },
        )

    async def _settle_expired_options(self) -> list[str]:
        """Close the ledger for contracts that expired while still owned.

        After expiration Alpaca removes the position (worthless expiry) or
        replaces it with shares (exercise/assignment). Without this step the
        audit would read "owned > actual" and quarantine a normal expiry. Only
        contracts past their expiration close with no broker position settle.
        """
        now_et = datetime.now(ET)

        def _load_expired_candidates(db) -> list[tuple[Any, str, float]]:
            return [
                (row.id, row.symbol, float(row.qty))
                for row in db.scalars(
                    select(StrategyPosition).where(
                        StrategyPosition.user_id == self.user_id, StrategyPosition.qty > 0
                    )
                ).all()
                if (parsed := parse_option_symbol(row.symbol)) is not None
                and (
                    parsed.expiration < now_et.date()
                    or (parsed.expiration == now_et.date() and now_et.hour >= 16)
                )
            ]

        rows = await _run_db(_load_expired_candidates)
        if not rows:
            return []
        positions = await self._fresh_positions()
        expired = [
            (row_id, symbol, qty)
            for row_id, symbol, qty in rows
            if abs(self._position_qty(positions, symbol)) <= 1e-9
        ]
        if not expired:
            return []
        activities: dict[str, dict[str, Any]] = {}
        reader = getattr(self.alpaca, "get_option_activities", None)
        if reader is not None:
            expirations = [
                parsed_sym.expiration
                for _id, symbol, _qty in expired
                if (parsed_sym := parse_option_symbol(symbol)) is not None
            ]
            if expirations:
                earliest = min(expirations) - timedelta(days=1)
                try:
                    for item in await asyncio.to_thread(reader, earliest):
                        activities[str(item.get("symbol") or "").upper()] = item
                except Exception as exc:
                    logger.warning("Option activities unavailable: %s", exc)
        intrinsic: dict[str, float] = {}
        for _id, symbol, _qty in expired:
            parsed = parse_option_symbol(symbol)
            if parsed is None:
                continue
            kind = (
                str((activities.get(symbol.upper()) or {}).get("activity_type") or "")
                .upper()
                .split(".")[-1]
            )
            if kind not in {"OPEXC", "OPASN"}:
                continue
            try:
                frames = await asyncio.to_thread(self.alpaca.recent_bars, [parsed.root], "1Day", 15)
                frame = frames.get(parsed.root)
                closes = (
                    frame[frame.index.tz_convert(ET).date == parsed.expiration]["close"]
                    if frame is not None
                    else None
                )
                if closes is not None and len(closes):
                    spot = float(closes.iloc[-1])
                    intrinsic[symbol] = max(
                        0.0,
                        spot - parsed.strike if parsed.right == "call" else parsed.strike - spot,
                    )
            except Exception as exc:
                logger.warning("Expiry close for %s unavailable: %s", symbol, exc)

        def _commit_settlement(db) -> list[str]:
            settled: list[str] = []
            for row_id, _symbol, held_qty in expired:
                row = db.get(StrategyPosition, row_id)
                if row is None:
                    continue
                parsed = parse_option_symbol(row.symbol)
                if parsed is None:
                    continue
                activity = activities.get(row.symbol.upper()) or {}
                kind = str(activity.get("activity_type") or "OPEXP").upper().split(".")[-1]
                exercised = kind in {"OPEXC", "OPASN"}
                record_id = f"expiry-{row.strategy_id[:12]}-{row.symbol}"
                if db.get(OrderRecord, record_id) is None:
                    db.add(
                        OrderRecord(
                            id=record_id,
                            user_id=self.user_id,
                            client_order_id=record_id,
                            strategy_id=row.strategy_id,
                            signal_id=None,
                            symbol=row.symbol,
                            side="sell",
                            order_type="option_exercise" if exercised else "option_expiration",
                            qty=row.qty,
                            notional=None,
                            status="filled",
                            filled_qty=row.qty,
                            # Worthless expiry closes at 0. Exercise/assignment closes at intrinsic value
                            # from the expiration-day close; the shares it creates are not strategy-owned.
                            filled_avg_price=intrinsic.get(row.symbol, 0.0) if exercised else 0.0,
                            raw={
                                "filled_at": datetime.combine(
                                    parsed.expiration, datetime_time(16, 0), tzinfo=ET
                                ).isoformat(),
                                "activity": activity,
                                "settlement": "exercise" if exercised else "worthless",
                                "settlement_price_source": (
                                    "expiration_close_intrinsic"
                                    if row.symbol in intrinsic
                                    else "unavailable"
                                )
                                if exercised
                                else "worthless",
                            },
                        )
                    )
                row.qty = 0.0
                settled.append(row.symbol)
                db.add(
                    EventLog(
                        user_id=self.user_id,
                        level="warning",
                        category="order",
                        message=(
                            f"{row.symbol} 到期被行权/指派，已结束策略期权归属；生成的{parsed.root}持仓需人工确认"
                            if exercised
                            else f"{row.symbol} 到期作废（价外），已结束策略期权归属"
                        ),
                        details={"activity": activity, "qty": held_qty},
                    )
                )
            db.commit()
            return settled

        return await _run_db(_commit_settlement)

    async def _manage_option_positions(
        self, items: list[PreparedStrategy], snapshot: EvaluationSnapshot
    ) -> None:
        """Premium stop/take-profit and pre-expiry exits for strategy-owned contracts."""
        now = datetime.now(UTC)
        today = now.astimezone(ET).date()
        supported_items = [item for item in items if not self._supports(item.definition)]

        def _load_held_and_stale(db) -> tuple[list[tuple[PreparedStrategy, str, float]], int]:
            held_items: list[tuple[PreparedStrategy, str, float]] = []
            for item in supported_items:
                rows = db.scalars(
                    select(StrategyPosition).where(
                        StrategyPosition.user_id == self.user_id,
                        StrategyPosition.strategy_id == item.strategy.id,
                        StrategyPosition.qty > 0,
                    )
                ).all()
                for row in rows:
                    symbol = row.symbol.upper()
                    if not is_option_symbol(symbol):
                        continue
                    qty = min(row.qty, as_float(snapshot.position_map.get(symbol, {}).get("qty")))
                    if qty > 0 and not self._has_pending_reconciliation(item.strategy.id, symbol):
                        held_items.append((item, symbol, qty))
            risk_settings = db.scalar(
                select(RiskSettings).where(RiskSettings.user_id == self.user_id)
            )
            stale_secs = getattr(risk_settings, "stale_data_seconds", None) or 300
            return held_items, stale_secs

        held, stale_seconds = await _run_db(_load_held_and_stale)
        if not held:
            return
        try:
            quotes = await asyncio.to_thread(
                self.alpaca.get_option_quotes, sorted({symbol for _i, symbol, _q in held})
            )
        except Exception as exc:
            quotes = {}
            await self._log_throttled(
                held[0][0].strategy, "options", f"期权持仓报价读取失败，止损止盈暂缓检查：{exc}"
            )
        minute = now.replace(second=0, microsecond=0)
        for item, symbol, qty in held:
            if self._abort_new_orders_for_cycle:
                return
            config = item.definition.option
            parsed = parse_option_symbol(symbol)
            if config is None or parsed is None:
                continue
            dte = days_to_expiry(parsed.expiration, today)
            reason = ""
            bid, _ask, quote_time = self._option_quote(quotes, symbol)
            entry = as_float(snapshot.position_map.get(symbol, {}).get("avg_entry_price"))
            # A stale quote must never trigger a premium stop or take-profit.
            quote_fresh = (
                quote_time is not None and -2 <= (now - quote_time).total_seconds() <= stale_seconds
            )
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
            await self._create_exit_signal(
                item.strategy,
                item.definition,
                symbol,
                frame,
                RuleResult(True, minute, [reason]),
                qty,
                snapshot.open_orders,
                snapshot.positions,
                timestamp=minute,
                price=bid or entry,
            )

    @staticmethod
    def _frame_session_close(frame: pd.DataFrame, timestamp: datetime) -> datetime | None:
        session_date = timestamp.astimezone(ET).date()
        raw = (frame.attrs.get("session_closes", {}) or {}).get(session_date.isoformat())
        if not raw:
            return None
        parsed = datetime.fromisoformat(str(raw))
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
            return 0 <= (now - bar_timestamp).total_seconds() <= max_age_seconds
        if now_et.date() < bar_et.date():
            return False
        if not ((now_et.hour, now_et.minute) >= (9, 30) and (now_et.hour, now_et.minute) < (10, 0)):
            return False
        from .sessions import previous_close

        previous = previous_close(now_et.date())
        if previous is None or previous.date() != bar_et.date():
            return False
        if timeframe == "1Day":
            return True
        bar_end = bar_et + timedelta(seconds=TIMEFRAME_SECONDS[timeframe])
        session_close_at = session_close_at or previous
        return bar_et < session_close_at <= bar_end and now_et <= now_et.replace(
            hour=9, minute=30, second=0, microsecond=0
        ) + timedelta(seconds=TIMEFRAME_SECONDS[timeframe] + 30)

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
            return min(
                self._owned_short_qty(signal.strategy_id, signal.symbol), max(0.0, -account_qty)
            )
        return min(self._owned_qty(signal.strategy_id, signal.symbol), account_qty)

    def _short_entry_block_reason(
        self,
        account: dict[str, Any],
        asset: dict[str, Any],
        positions: list[dict[str, Any]] | None,
        symbol: str,
    ) -> str:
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
            long_owned = db.scalar(
                select(StrategyPosition.id).where(
                    StrategyPosition.user_id == self.user_id,
                    StrategyPosition.symbol == symbol.upper(),
                    StrategyPosition.qty > 0,
                )
            )
        if long_owned is not None:
            return f"{symbol} 有策略持有多头，不能同时做空"
        return ""

    def _remember_cycle_entry(self, signal: Signal, order: dict, open_orders: list[dict]) -> None:
        if self._order_status_str(order) in {
            "expired",
            "canceled",
            "cancelled",
            "rejected",
        } and not as_float(order.get("filled_qty")):
            return
        reservation = {
            **order,
            "symbol": signal.symbol,
            "_entry": True,
            "_cycle_entry": True,
            "side": ORDER_SIDE_FOR_ACTION[signal.action],
            "_estimated_notional": signal.payload.get("notional"),
        }
        self._cycle_entries[signal.id] = reservation
        open_orders.append(reservation)

    async def _final_entry_check(
        self, signal, payload, definition, account, positions, orders, settings
    ) -> str:
        if not account or positions is None or not settings:
            return "缺少账户风控快照"
        if not self._accepting_new_orders(self._alpaca_connection_status()):
            return "交易依赖尚未恢复"
        current_orders = [
            order
            for order in orders
            if order.get("client_order_id") != payload.get("client_order_id")
            and order.get("id") != f"pending:{signal.id}"
        ]
        reserved_clients = {order.get("client_order_id") for order in current_orders}
        current_orders.extend(
            order
            for key, order in self._cycle_entries.items()
            if key != signal.id and order.get("client_order_id") not in reserved_clients
        )
        check_symbol = underlying_of(signal.symbol) if definition.is_option else signal.symbol
        reason = await asyncio.to_thread(
            self._entry_freeze, check_symbol, current_orders, positions
        )
        if reason:
            return reason
        if await asyncio.to_thread(self._audit_long_only_invariants, positions, current_orders):
            return "委托或持仓尚未反映最新成交，暂停新增风险"
        estimates = self.risk.pending_buy_exposure(
            current_orders, as_float(payload.get("risk_reference_price"))
        )
        notional = as_float(payload.get("notional"))
        if notional <= 0 or not math.isfinite(notional):
            return "委托申请金额无效"
        if sum(estimates.values()) + notional > as_float(account.get("buying_power")) + 0.01:
            return "扣除未结委托后购买力不足"
        reader = getattr(self.alpaca, "get_account_fresh", None)
        if reader is None:
            return ""
        try:
            latest_account = await asyncio.to_thread(reader)
            latest_positions = await self._fresh_positions()
            latest_orders = await self._fresh_open_orders()
            clock = await asyncio.to_thread(self.alpaca.get_clock)
        except Exception as exc:
            raise AlpacaTransientError("提交前账户快照无法确认") from exc
        if await asyncio.to_thread(
            self._audit_long_only_invariants, latest_positions, latest_orders
        ):
            return "提交前仓位与活动订单不一致"
        enriched_orders = await asyncio.to_thread(
            self._enrich_open_orders, latest_orders, latest_positions
        )
        latest_orders = [
            row
            for row in enriched_orders
            if row.get("client_order_id") != payload.get("client_order_id")
            and row.get("id") != f"pending:{signal.id}"
        ]
        if account.get("id") and latest_account.get("id") != account.get("id"):
            return "提交前券商账户已变化"
        from .portfolio import account_checks

        if account_checks(latest_account, latest_positions):
            self.account_snapshot_issue = "提交前账户净值与持仓无法核实，暂停新增风险"
            return self.account_snapshot_issue
        payload["broker_qty_before_submit"] = self._position_qty(latest_positions, signal.symbol)
        reason = await asyncio.to_thread(
            self._entry_freeze, check_symbol, latest_orders, latest_positions
        )
        if reason:
            return reason
        quote_time = self._payload_datetime(payload.get("quote_time"))
        if (
            not quote_time
            or not -2
            <= (datetime.now(UTC) - quote_time).total_seconds()
            <= settings.stale_data_seconds
        ):
            return "提交前行情过期"

        def _check_final_risk(db):
            state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
            risk = db.scalar(select(RiskSettings).where(RiskSettings.user_id == self.user_id))
            if (
                state is None
                or state.status != "running"
                or not risk
                or self._risk_settings_snapshot(risk) != self._risk_settings_snapshot(settings)
            ):
                return None
            decision = self.risk.check_entry(
                managed_cash_qty=self._managed_cash_qty(db, risk, latest_positions),
                symbol=signal.symbol,
                desired_notional=notional,
                account=latest_account,
                positions=latest_positions,
                asset={"tradable": True},
                clock=clock,
                bar_timestamp=quote_time,
                max_data_age_seconds=risk.stale_data_seconds,
                settings=risk,
                state=state,
                strategy_max_symbol_pct=definition.risk.max_symbol_pct,
                strategy_max_positions=definition.risk.max_positions,
                open_orders=latest_orders,
                reference_price=as_float(payload.get("risk_reference_price")),
            )
            db.commit()
            return decision

        refreshed = await _run_db(_check_final_risk)
        if refreshed is None:
            return "引擎或风控状态已变化"
        if not refreshed.allowed:
            if refreshed.halt_engine:
                self._abort_new_orders_for_cycle = True
                await self.halt_new_risk(refreshed.reason, kind="circuit_breaker")
            return refreshed.reason
        if not await asyncio.to_thread(
            self._control_allows, signal.strategy_id, payload.get("strategy_version")
        ):
            return "引擎或策略已停用"
        return ""

    async def _reject_if_validation_entry_blocked(
        self,
        signal: Signal,
        strategy: Strategy,
        payload: dict[str, Any],
        open_orders: list[dict[str, Any]],
    ) -> bool:
        current_definition = RuleDefinition.model_validate(strategy.definition)
        validation_reason = await asyncio.to_thread(
            self._validation_entry_reason,
            strategy.id,
            current_definition,
            signal_id=signal.id,
            qty=as_float(payload.get("qty")),
            notional=as_float(payload.get("notional")),
        )
        if not validation_reason:
            return False
        await asyncio.to_thread(
            self._update_signal_state,
            signal.id,
            "rejected",
            extra={"error": validation_reason},
        )
        self._remove_pending_reservation(open_orders, signal.id)
        return True

    async def _submit_entry_order(
        self,
        signal: Signal,
        payload: dict[str, Any],
        client_order_id: str,
        *,
        short: bool = False,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "symbol": signal.symbol,
            "qty": as_float(payload.get("qty")) or None,
            "notional": None,
            "order_type": str(payload.get("order_type") or "market"),
            "time_in_force": self._entry_time_in_force(payload),
            "client_order_id": client_order_id,
            "limit_price": payload.get("limit_price"),
            "stop_price": payload.get("stop_price"),
            "take_price": payload.get("take_price"),
        }
        if short:
            kwargs["side"] = "sell"
        return await asyncio.to_thread(self.alpaca.submit_entry_order, **kwargs)

    async def _submit_pending_signal(
        self,
        signal_id: str,
        open_orders: list[dict[str, Any]],
        *,
        account: dict[str, Any] | None = None,
        positions: list[dict[str, Any]] | None = None,
        clock: dict[str, Any] | None = None,
        reference_bars: dict[tuple[str, str], tuple[datetime, float, pd.DataFrame]] | None = None,
        recover_existing: bool = True,
    ) -> bool | None:
        def _load_pending_signal(db):
            sig = db.get(Signal, signal_id)
            if sig is None or sig.status != "pending_submission":
                return None
            p = dict(sig.payload or {})
            strat = db.get(Strategy, sig.strategy_id)
            st = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
            return sig, p, strat, st

        loaded = await _run_db(_load_pending_signal)
        if loaded is None:
            return True
        signal, payload, strategy, state = loaded

        client_order_id = str(payload.get("client_order_id") or "")
        if not client_order_id:
            await asyncio.to_thread(
                self._update_signal_state,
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
                    existing_order = await asyncio.to_thread(lookup, client_order_id)
                except Exception as exc:
                    saved = await asyncio.to_thread(
                        self._update_signal_state, signal.id, "pending_submission", error=exc
                    )
                    if saved is not None:
                        self._reserve_pending_buy(open_orders, saved, "pending_submission")
                    await self.log(
                        "warning",
                        "order",
                        f"{signal.symbol} 待提交订单查询失败，将在退避后重试",
                        {"client_order_id": client_order_id},
                    )
                    return False
                if existing_order is not None:
                    saved = await asyncio.to_thread(
                        self._save_submitted_order, signal.id, existing_order
                    )
                    self._remove_pending_reservation(open_orders, signal.id)
                    if saved.action in ENTRY_ACTIONS:
                        self._remember_cycle_entry(saved, existing_order, open_orders)
                    await self.log(
                        "info",
                        "order",
                        f"{signal.symbol} 待提交订单已按客户端订单号恢复",
                        {"client_order_id": client_order_id},
                    )
                    return True

        if payload.get("submission_started_at"):
            await asyncio.to_thread(
                self._update_signal_state,
                signal.id,
                "pending_reconciliation",
                extra={"resolution": "prior_submission_unconfirmed"},
            )
            return False

        # Recovery must precede local pause/disable checks: the POST may already
        # have succeeded before the process stopped.  Pausing blocks only a new
        # POST; it must never discard tracking of an existing Paper order.
        if state is None or state.status != "running":
            return False
        if strategy is None or not strategy.enabled:
            await asyncio.to_thread(
                self._update_signal_state,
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
            revalidate = (
                self._revalidate_option_entry
                if payload.get("instrument") == "option"
                else self._revalidate_pending_entry
            )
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
                saved = await asyncio.to_thread(
                    self._update_signal_state,
                    signal.id,
                    "pending_submission",
                    error=RuntimeError(reason),
                )
                if saved is not None:
                    self._reserve_pending_buy(open_orders, saved, "pending_submission")
                await self.log(
                    "warning",
                    "order",
                    f"{strategy.name}/{signal.symbol}: {reason}",
                )
                return False
            if disposition != "allow":
                await asyncio.to_thread(
                    self._update_signal_state,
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
            signal = (
                await asyncio.to_thread(
                    self._update_signal_state,
                    signal.id,
                    "pending_submission",
                    extra=intent_updates,
                )
                or signal
            )
        else:
            exit_qty = await asyncio.to_thread(self._revalidated_exit_qty, signal, positions)
            if exit_qty <= 0:
                await asyncio.to_thread(
                    self._update_signal_state,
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
            original_qty = as_float(payload.get("original_qty") or payload.get("qty"), exit_qty)
            exit_qty = min(original_qty, exit_qty)
            payload["qty"] = exit_qty
            signal = (
                await asyncio.to_thread(
                    self._update_signal_state,
                    signal.id,
                    "pending_submission",
                    extra={"qty": exit_qty, "original_qty": original_qty},
                )
                or signal
            )

        try:
            start_epoch = self._control_epoch
            expected_account = order_state.account_scope(self.alpaca)

            def _load_gate_state(db):
                cur_state = db.scalar(
                    select(EngineState).where(EngineState.user_id == self.user_id)
                )
                cur_strategy = db.get(Strategy, signal.strategy_id)
                cur_signal = db.get(Signal, signal.id)
                if (
                    not cur_signal
                    or cur_signal.user_id != self.user_id
                    or cur_signal.status != "pending_submission"
                    or (cur_signal.payload or {}).get("submission_started_at")
                ):
                    return None
                cur_risk = db.scalar(
                    select(RiskSettings).where(RiskSettings.user_id == self.user_id)
                )
                return cur_state, cur_strategy, cur_risk

            async def _validate_gate_locked() -> (
                tuple[EngineState, Strategy, RiskSettings | None] | None
            ):
                if (
                    self._control_epoch != start_epoch
                    or order_state.account_scope(self.alpaca) != expected_account
                ):
                    return None
                gate = await _run_db(_load_gate_state)
                if gate is None:
                    return None
                cur_state, cur_strategy, cur_risk = gate
                if cur_state is None or cur_state.status != "running":
                    return None
                if cur_strategy is None or not cur_strategy.enabled:
                    return None
                expected_risk = payload.get("risk_settings_snapshot")
                if expected_risk is not None and (
                    cur_risk is None or self._risk_settings_snapshot(cur_risk) != expected_risk
                ):
                    return None
                return cur_state, cur_strategy, cur_risk

            async with self._control_lock:
                initial_gate = await _validate_gate_locked()
            if initial_gate is None:
                return False
            current_state, current_strategy, current_risk_settings = initial_gate

            if signal.action in ENTRY_ACTIONS:
                reason = await self._final_entry_check(
                    signal,
                    payload,
                    RuleDefinition.model_validate(current_strategy.definition),
                    account,
                    positions,
                    open_orders,
                    current_risk_settings,
                )
                if reason:
                    if self._control_epoch != start_epoch and reason in {
                        "引擎或风控状态已变化",
                        "引擎或策略已停用",
                    }:
                        return False
                    await asyncio.to_thread(
                        self._update_signal_state,
                        signal.id,
                        "rejected",
                        extra={"error": reason, "resolution": "final_entry_check"},
                    )
                    self._remove_pending_reservation(open_orders, signal.id)
                    await self.log(
                        "warning",
                        "risk",
                        f"{strategy_name}/{signal.symbol}：{reason}",
                        {"signal_id": signal.id, "symbol": signal.symbol},
                    )
                    return True
                if self._control_epoch != start_epoch:
                    return False

            async def _commit_submission_marker_locked(*, ibkr_pending: bool = False) -> bool:
                async with self._control_lock:
                    if await _validate_gate_locked() is None:
                        return False
                    if ibkr_pending:
                        await asyncio.to_thread(
                            self._update_signal_state,
                            signal.id,
                            "pending_reconciliation",
                            extra={
                                "broker": "ibkr",
                                "broker_account_id": getattr(self.alpaca, "account_id", ""),
                                "ibkr_submission_started_at": datetime.now(UTC).isoformat(),
                            },
                        )
                    else:
                        markers: dict[str, Any] = {
                            "submission_started_at": datetime.now(UTC).isoformat()
                        }
                        if signal.action in ENTRY_ACTIONS:
                            markers.update(
                                exposure_pending=True,
                                broker_qty_before_submit=payload.get(
                                    "broker_qty_before_submit",
                                    self._position_qty(positions or [], signal.symbol),
                                ),
                            )
                        await asyncio.to_thread(
                            self._update_signal_state,
                            signal.id,
                            "pending_submission",
                            extra=markers,
                        )
                    return True

            async with self._submission_freeze_lock, self._broker_post_lock:
                async with self._control_lock:
                    refreshed_gate = await _validate_gate_locked()
                if refreshed_gate is None:
                    return False
                current_state, current_strategy, current_risk_settings = refreshed_gate

                if signal.action in ("sell", "cover"):
                    if payload.get("cancel_strategy_orders", True):
                        verified = await self._fresh_positions()
                        actual = self._position_qty(verified, signal.symbol)
                        longs, shorts = await asyncio.to_thread(
                            self._ledger_by_symbol, signal.symbol
                        )
                        if (
                            signal.symbol in self._uncertain_symbols
                            or longs.get(signal.symbol, 0) > max(0, actual) + 1e-6
                            or (
                                signal.action == "cover"
                                and abs(shorts.get(signal.symbol, 0) + actual) > 1e-6
                            )
                        ):
                            raise AlpacaTransientError("撤销保护前持仓归属尚未核实，暂缓平仓")
                        try:
                            await self._cancel_strategy_symbol_orders(
                                signal.strategy_id, signal.symbol, open_orders
                            )
                        except StrategyOrderCancellationError as exc:
                            await asyncio.to_thread(
                                self._update_signal_state,
                                signal.id,
                                "pending_submission",
                                error=exc,
                                extra={"cancel_failed_order_ids": exc.order_ids},
                            )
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
                    remaining = await asyncio.to_thread(
                        self._revalidated_exit_qty, signal, positions
                    )
                    qty = min(
                        remaining,
                        as_float(payload["qty"]),
                        as_float(signal.payload.get("original_qty"), remaining),
                    )
                    if qty <= 1e-9:
                        await asyncio.to_thread(
                            self._update_signal_state,
                            signal.id,
                            "cancelled",
                            extra={"resolution": "position_closed_during_cancel", "qty": 0},
                        )
                        return True
                    payload["qty"] = qty
                    await asyncio.to_thread(
                        self._update_signal_state,
                        signal.id,
                        "pending_submission",
                        extra={"qty": qty},
                    )

                if signal.action == "short":
                    if await self._reject_if_validation_entry_blocked(
                        signal, current_strategy, payload, open_orders
                    ):
                        return True
                    await self._verify_short_entry_capacity(
                        signal.symbol, as_float(payload.get("qty"))
                    )
                    if not await _commit_submission_marker_locked():
                        return False
                    order = await self._submit_entry_order(
                        signal, payload, client_order_id, short=True
                    )
                elif signal.action == "cover":
                    await self._verify_cover_capacity(
                        signal.symbol,
                        as_float(payload.get("qty")),
                        client_order_id,
                        strategy_id=signal.strategy_id,
                    )
                    if not await _commit_submission_marker_locked():
                        return False
                    order = await asyncio.to_thread(
                        self.alpaca.submit_exit_order,
                        signal.symbol,
                        as_float(payload.get("qty")),
                        client_order_id,
                        "buy",
                    )
                elif signal.action == "buy":
                    if await self._reject_if_validation_entry_blocked(
                        signal, current_strategy, payload, open_orders
                    ):
                        return True
                    if current_risk_settings and getattr(
                        current_risk_settings, "cash_sweep_enabled", False
                    ):
                        estimated_cost = (
                            as_float(payload.get("notional"))
                            if payload.get("instrument") == "option"
                            else as_float(payload.get("qty")) * as_float(signal.price)
                        )
                        available = await self._execute_cash_sweep_liquidation_if_needed(
                            current_risk_settings,
                            signal.symbol,
                            max(estimated_cost, as_float(payload.get("notional"))),
                            signal.id,
                        )
                        if not available or not await asyncio.to_thread(
                            self._control_allows, signal.strategy_id, strategy.version
                        ):
                            await asyncio.to_thread(
                                self._update_signal_state,
                                signal.id,
                                "pending_submission",
                                error=RuntimeError("等待现金管理赎回和余额确认，尚未提交买单"),
                            )
                            return False
                    # IBKR's recent-order list cannot establish a permanent
                    # 404 by cOID. Persist the attempt before a possible POST;
                    # after a crash, absence remains unknown and is never replayed.
                    is_ibkr = getattr(self.alpaca, "broker_name", "alpaca") == "ibkr"
                    if not await _commit_submission_marker_locked(ibkr_pending=is_ibkr):
                        return False
                    order = await self._submit_entry_order(signal, payload, client_order_id)
                else:
                    await self._verify_long_only_sell_capacity(
                        signal.symbol,
                        as_float(payload.get("qty")),
                        client_order_id,
                        strategy_id=signal.strategy_id,
                    )
                    is_ibkr = getattr(self.alpaca, "broker_name", "alpaca") == "ibkr"
                    if not await _commit_submission_marker_locked(ibkr_pending=is_ibkr):
                        return False
                    order = await asyncio.to_thread(
                        self.alpaca.submit_exit_order,
                        signal.symbol,
                        as_float(payload.get("qty")),
                        client_order_id,
                    )
        except LongOnlyInvariantError as exc:
            await asyncio.to_thread(
                self._update_signal_state,
                signal.id,
                "cancelled",
                extra={"resolution": "long_only_quarantine", "error": str(exc)},
            )
            self._remove_pending_reservation(open_orders, signal.id)
            await self.log("critical", "risk", f"{signal.symbol}: {exc}")
            return False
        except AlpacaAmbiguousOrderError as exc:
            self._abort_new_orders_for_cycle = True
            saved = await asyncio.to_thread(
                self._update_signal_state, signal.id, "pending_reconciliation", error=exc
            )
            if saved is not None:
                self._reserve_pending_buy(open_orders, saved, "pending_reconciliation")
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
            saved = await asyncio.to_thread(
                self._update_signal_state,
                signal.id,
                "pending_submission",
                error=exc,
                extra={"submission_started_at": None},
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
            await asyncio.to_thread(self._update_signal_state, signal.id, "rejected", error=exc)
            self._remove_pending_reservation(open_orders, signal.id)
            await self.log("error", "order", f"{signal.symbol} 下单失败: {exc}")
            return True

        try:
            saved = await asyncio.to_thread(self._save_submitted_order, signal.id, order)
        except Exception as exc:
            # The remote order is known to exist but local persistence failed.
            # Reconciliation, not a second POST, is the only safe next action.
            saved = await asyncio.to_thread(
                self._update_signal_state,
                signal.id,
                "pending_reconciliation",
                error=exc,
                extra={"known_remote_order": order},
            )
            if saved is not None:
                self._reserve_pending_buy(open_orders, saved, "pending_reconciliation")
            await self.log(
                "warning",
                "order",
                f"{signal.symbol} 订单已被券商接收，本地记录等待自动对账",
                {"client_order_id": client_order_id},
            )
            return True

        self._remove_pending_reservation(open_orders, signal.id)
        if saved.action in ENTRY_ACTIONS:
            self._remember_cycle_entry(saved, order, open_orders)
        environment_label = "模拟" if getattr(self.alpaca, "paper", True) else "真实"
        action_label = environment_label + {
            "buy": "买单",
            "short": "做空卖单",
            "cover": "平空买单",
        }.get(saved.action, "平仓")
        await self.log("info", "order", f"{strategy_name}: 已提交 {signal.symbol} {action_label}")
        await websocket_manager.broadcast(
            self.user_id,
            "signal",
            {
                "action": saved.action,
                "symbol": saved.symbol,
                "strategy": strategy_name,
            },
        )
        return None

    @staticmethod
    def _guard_price(
        price: float, guard, atr_value: float | None, is_take: bool, short: bool = False
    ) -> float | None:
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
                if (as_float(current.get("filled_qty")), cls._order_is_terminal(current)) > (
                    as_float(previous.get("filled_qty")),
                    cls._order_is_terminal(previous),
                ):
                    flattened[index] = {**previous, **current}
                elif current.get("parent_order_id") and not previous.get("parent_order_id"):
                    previous["parent_order_id"] = current["parent_order_id"]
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

    def _reconcile_orders_db(
        self,
        orders: list[dict[str, Any]],
        confirmed_missing: set[str],
        lookup_failures: dict[str, Exception],
        reconciliation_now: datetime,
    ) -> tuple[list[tuple[str, str]], list[tuple[str, str]], list[tuple[str, str]]]:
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

            order_ids_to_load: set[str] = set()
            for order in orders:
                order_id = str(order.get("id") or "")
                if order_id and order_id != "None":
                    order_ids_to_load.add(order_id)
                parent_id = str(order.get("parent_order_id") or "")
                if parent_id and parent_id != "None":
                    order_ids_to_load.add(parent_id)
                for leg_id in self._extract_leg_ids(order):
                    if leg_id != "None":
                        order_ids_to_load.add(leg_id)

            records_by_id = self._preload_order_records(db, order_ids_to_load)
            intents_by_client_id = self._preload_auxiliary_intents(db, records_by_id)

            leg_to_parent: dict[str, OrderRecord] = {}
            for preloaded in records_by_id.values():
                if preloaded.strategy_id:
                    for leg_id in self._extract_leg_ids(preloaded.raw):
                        leg_to_parent.setdefault(leg_id, preloaded)
            for order in orders:
                order_id = str(order.get("id") or "")
                if not order_id or order_id == "None":
                    continue
                parent_record = records_by_id.get(order_id)
                if parent_record is not None and parent_record.strategy_id:
                    for leg_id in self._extract_leg_ids(order):
                        leg_to_parent.setdefault(leg_id, parent_record)

            scanned_leg_symbols: set[str] = set()
            unlinked_symbols: set[str] = set()
            for order in orders:
                order_id = str(order.get("id") or "")
                if not order_id or order_id == "None":
                    continue
                record = records_by_id.get(order_id)
                if record is None:
                    client_order_id = str(order.get("client_order_id") or "")
                    if client_order_id and client_order_id in pending_by_client_id:
                        continue
                if record is None or record.strategy_id is None:
                    parent_id = str(order.get("parent_order_id") or "")
                    parent = records_by_id.get(parent_id) if parent_id else None
                    if parent is None:
                        parent = leg_to_parent.get(order_id)
                    if parent is None:
                        symbol = str(order.get("symbol") or "").upper()
                        if symbol:
                            unlinked_symbols.add(symbol)

            if unlinked_symbols:
                sorted_symbols = sorted(unlinked_symbols)
                scanned_leg_symbols.update(sorted_symbols)
                for candidate in self._historical_parents_with_legs(db, sorted_symbols):
                    records_by_id.setdefault(candidate.id, candidate)
                    for leg_id in self._extract_leg_ids(candidate.raw):
                        leg_to_parent.setdefault(leg_id, candidate)

            for order in orders:
                order_id = str(order.get("id"))
                if not order_id or order_id == "None":
                    continue
                record = records_by_id.get(order_id)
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
                            purpose=execution_scope.ROLE_ENTRY
                            if pending_signal.action in ENTRY_ACTIONS
                            else execution_scope.ROLE_EXIT,
                            symbol=str(order.get("symbol") or pending_signal.symbol).upper(),
                            side=self._order_side(order),
                            order_type=str(order.get("type") or "market"),
                            qty=as_float(order.get("qty") or payload.get("qty")) or None,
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
                        records_by_id[record.id] = record
                        if record.strategy_id:
                            for leg_id in self._extract_leg_ids(order):
                                leg_to_parent.setdefault(leg_id, record)
                        remote_status = str(order.get("status", "accepted")).lower()
                        pending_signal.status = (
                            "rejected" if remote_status in {"rejected", "expired"} else "submitted"
                        )
                        reconciled_payload = {
                            **payload,
                            "reconciled_order_id": order_id,
                        }
                        reconciled_payload.pop("next_attempt_at", None)
                        pending_signal.payload = reconciled_payload
                        recovered_pending.append((pending_signal.symbol, client_order_id))
                        pending_by_client_id.pop(client_order_id, None)

                parent = None
                if record is None or record.strategy_id is None:
                    parent_id = str(order.get("parent_order_id") or "")
                    parent = records_by_id.get(parent_id) if parent_id else None
                    if parent is None:
                        parent = leg_to_parent.get(order_id)
                    if parent is None:
                        symbol = str(order.get("symbol") or "").upper()
                        if symbol and symbol not in scanned_leg_symbols:
                            scanned_leg_symbols.add(symbol)
                            for candidate in self._historical_parents_with_legs(db, [symbol]):
                                records_by_id.setdefault(candidate.id, candidate)
                                for leg_id in self._extract_leg_ids(candidate.raw):
                                    leg_to_parent.setdefault(leg_id, candidate)
                            parent = leg_to_parent.get(order_id)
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
                        records_by_id[record.id] = record
                if record is None:
                    client_order_id = str(order.get("client_order_id") or "")
                    if not client_order_id.startswith("qp-") or (
                        self._new_external_execution(order)
                        and not self._has_local_client_intent(db, client_order_id)
                    ):
                        record = OrderRecord(
                            user_id=self.user_id,
                            id=order_id,
                            client_order_id=(client_order_id or f"external-{order_id}"),
                            strategy_id=None,
                            signal_id=None,
                            symbol=str(order.get("symbol") or "").upper(),
                            side=self._order_side(order),
                            order_type=str(order.get("type") or "external"),
                            qty=as_float(order.get("qty")) or None,
                            notional=None,
                            status=str(order.get("status", "unknown")),
                            filled_qty=0.0
                            if self._new_external_execution(order)
                            else as_float(order.get("filled_qty")),
                            filled_avg_price=(as_float(order.get("filled_avg_price")) or None),
                            raw=order,
                        )
                        db.add(record)
                        db.flush()
                        records_by_id[record.id] = record
                if record:
                    previous_filled_qty = record.filled_qty
                    order_state.observe(record, order, parent=parent.id if parent else None)
                    self._apply_fill_delta(
                        db,
                        record,
                        order,
                        intents_by_client_id=intents_by_client_id,
                    )
                    self._register_order_legs(
                        db,
                        record,
                        order,
                        records_by_id=records_by_id,
                        intents_by_client_id=intents_by_client_id,
                    )
                    is_sweep = record.purpose == execution_scope.ROLE_CASH_EXIT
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
                    pending_signal.payload = self._apply_retry_state(
                        payload,
                        pending_signal.status,
                        error=lookup_error,
                        now=reconciliation_now,
                    )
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
                    created_at = created_at.replace(tzinfo=UTC)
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
        return recovered_pending, expired_pending, external_sell_fills

    async def reconcile_orders(self) -> None:
        if not self.alpaca.configured:
            return
        connection = self._alpaca_connection_status()
        if not self._reconciliation_connection_ready(connection):

            def _count_pending(db):
                return len(
                    db.scalars(
                        select(Signal.id).where(
                            Signal.user_id == self.user_id,
                            Signal.status.in_(UNRESOLVED_ORDER_STATUSES),
                        )
                    ).all()
                )

            pending_count = await _run_db(_count_pending)
            if pending_count:
                await self._log_pending_connection_wait(
                    pending_count, str(connection.get("state") or "unknown")
                )
            return
        try:
            orders = self._flatten_orders(await asyncio.to_thread(self.alpaca.get_orders, "all"))
            async with self._submission_freeze_lock:
                await self._recover_auxiliary(orders)
            all_orders_observed_at = datetime.now(UTC).isoformat()

            def _load_pending_snapshot(db):
                return db.scalars(
                    select(Signal).where(
                        Signal.user_id == self.user_id,
                        Signal.status.in_(UNRESOLVED_ORDER_STATUSES),
                    )
                ).all()

            pending_snapshot = await _run_db(_load_pending_snapshot)

            order_client_ids = {str(order.get("client_order_id") or "") for order in orders}
            confirmed_missing: set[str] = set()
            lookup_failures: dict[str, Exception] = {}
            lookup = getattr(self.alpaca, "get_order_by_client_id", None)
            reconciliation_now = datetime.now(UTC)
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
                if not self._is_retry_due(payload, reconciliation_now):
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

            recovered_pending, expired_pending, external_sell_fills = await asyncio.to_thread(
                self._reconcile_orders_db,
                orders,
                confirmed_missing,
                lookup_failures,
                reconciliation_now,
            )
            newly_quarantined: set[str] = set()
            for symbol, order_id in external_sell_fills:
                async with self._control_lock:
                    activated = await asyncio.to_thread(
                        self._activate_execution_incident,
                        symbol,
                        "REST 对账检测到未由 QuantPilot 跟踪的卖出增量",
                        trigger_order_id=order_id,
                        details={"source": "rest_reconciliation"},
                    )
                    if activated:
                        self._bump_control_epoch()
                        newly_quarantined.add(symbol)
            # Historical/all-order snapshots can retain canceled legs. They are
            # for fill accounting, not a current executable-sell inventory.
            async with self._submission_freeze_lock:
                await self._settle_expired_options()
                violations, snapshots = await self._audit_reconciliation_snapshot(
                    orders, all_orders_observed_at
                )
                already_held = {row.symbol for row in await asyncio.to_thread(self._hold_incidents)}
                for symbol, reason in violations.items():
                    kind = snapshots[symbol].get("kind")
                    lag = kind in {"entry_fill_lag", "snapshot_uncertain"}
                    if symbol in already_held and (lag or reason == OWNED_EXCEEDS_REASON):
                        continue
                    hold_reason = OWNERSHIP_LAG_REASON if kind == "entry_fill_lag" else reason
                    async with self._control_lock:
                        activated = await asyncio.to_thread(
                            self._activate_execution_incident,
                            symbol,
                            hold_reason,
                            trigger_order_id=snapshots[symbol].get("external_order_id"),
                            details={"source": "long_only_invariant", **snapshots[symbol]},
                            destructive=not lag,
                        )
                        if activated:
                            self._bump_control_epoch()
                    if activated:
                        if lag:
                            await self.log(
                                "warning", "risk", f"{symbol} {hold_reason}，系统将自动复核"
                            )
                        else:
                            newly_quarantined.add(symbol)
                await self._resolve_ownership_lag_holds()
            for symbol in sorted(newly_quarantined):
                await self.log(
                    "critical",
                    "risk",
                    f"{symbol} 违反只做多执行约束，已暂停引擎并进入安全隔离",
                )
                alert_dispatcher.schedule_alert(
                    self.user_id,
                    severity="critical",
                    category="quarantine",
                    symbol=symbol,
                    message=f"{symbol} 违反执行安全约束，已暂停引擎并进入安全隔离",
                    dedup_key=f"quarantine:{symbol}",
                )
            had_incidents = bool(await asyncio.to_thread(self._active_incident_symbols))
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
                alert_dispatcher.schedule_alert(
                    self.user_id,
                    severity="warning",
                    category="order_timeout",
                    symbol=symbol,
                    message=f"{symbol} 不确定订单经多次对账确认超时未找到，已解除交易阻塞",
                    details={"client_order_id": client_order_id},
                    dedup_key=f"order_timeout:{symbol}:{client_order_id}",
                )
            self.last_reconciled_at = datetime.now(UTC)
            self.last_reconciliation_error = None
        except Exception as exc:  # pragma: no cover - network dependent
            self.last_reconciliation_error = type(exc).__name__
            await self.log("warning", "connection", f"订单对账失败: {exc}")

    def _new_external_execution(self, order: dict) -> bool:
        if self._order_side(order) != "sell" or not as_float(order.get("filled_qty")):
            return False
        stamp = self._payload_datetime(order.get("filled_at") or order.get("updated_at"))
        since = self.last_reconciled_at or datetime.now(UTC) - timedelta(minutes=5)
        return bool(stamp and stamp >= since - timedelta(seconds=RECONCILE_INTERVAL_SECONDS))

    @asynccontextmanager
    async def connection_reconfiguration(self, reason: str) -> AsyncIterator[None]:
        """Freeze intent creation and POSTs while broker/account configuration is replaced."""
        completed = False
        async with self._account_op_lock:

            def _pause_for_reconfig(db):
                active_incident = db.scalar(
                    select(ExecutionIncident.id).where(
                        ExecutionIncident.user_id == self.user_id,
                        ExecutionIncident.status == "active",
                    )
                )
                if (
                    active_incident is not None
                    or self._unsettled_action(db)
                    or user_has_unresolved_execution(db, self.user_id)
                ):
                    raise ConnectionReconfigurationBlockedError()
                state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
                state.status = "paused"
                state.reason = reason
                state.day_start_equity = None
                state.daily_high_equity = None
                state.session_date = None
                db.commit()

            async with self._control_lock:
                await _run_db(_pause_for_reconfig)
                self._bump_control_epoch()
            async with self._broker_post_lock:
                yield
            async with self._control_lock:
                self._bump_control_epoch()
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
        async with self._account_op_lock:
            if not self.alpaca.configured:
                raise ExecutionQuarantineError()
            open_orders = await self._fresh_open_orders()
            positions = await self._fresh_positions()
            violations = await asyncio.to_thread(
                self._audit_long_only_invariants, positions, open_orders
            )

            def _clear_incidents(db):
                cleared_syms: list[str] = []
                stmt = select(ExecutionIncident).where(
                    ExecutionIncident.user_id == self.user_id,
                    ExecutionIncident.status == "active",
                )
                if symbol:
                    stmt = stmt.where(ExecutionIncident.symbol == symbol.upper())
                incidents = db.scalars(stmt).all()
                for inc in incidents:
                    signal_rows = db.scalars(
                        select(Signal).where(
                            Signal.user_id == self.user_id,
                            Signal.symbol == inc.symbol,
                        )
                    ).all()
                    pending = any(
                        signal.status in UNRESOLVED_ORDER_STATUSES
                        or ((signal.payload or {}).get("trailing_stop_intent") or {}).get("status")
                        in UNRESOLVED_ORDER_STATUSES
                        for signal in signal_rows
                    )
                    has_open_order = any(
                        str(order.get("symbol", "")).upper() == inc.symbol
                        and not self._order_is_terminal(order)
                        for order in open_orders
                    )
                    if (
                        inc.symbol in violations
                        or has_open_order
                        or pending
                        or self._unsettled_action(db)
                    ):
                        raise ExecutionQuarantineError()
                now = datetime.now(UTC)
                for inc in incidents:
                    inc.status = "contained"
                    inc.resolved_at = now
                    inc.details = {
                        **(inc.details or {}),
                        "resolution": "manual_fresh_snapshot_safe",
                        "verified_at": now.isoformat(),
                        "verified_by_user_id": self.user_id,
                        "recovery_actual_qty": self._position_qty(positions, inc.symbol),
                    }
                    cleared_syms.append(inc.symbol)
                db.commit()
                return cleared_syms

            async with self._control_lock:
                cleared = await _run_db(_clear_incidents)
                if cleared:
                    self._bump_control_epoch()
        for sym in cleared:
            await self.log("info", "risk", f"{sym} 执行安全隔离已由用户手动解除")
        return cleared

    def _unsettled_action(self, db) -> bool:
        if auxiliary.pending(db, self.user_id) or db.scalar(
            select(Signal.id).where(
                Signal.user_id == self.user_id,
                (Signal.status == "pending_reconciliation")
                | (
                    Signal.payload["trailing_stop_intent"]["status"].as_string()
                    == "pending_reconciliation"
                ),
            )
        ):
            return True
        return any(
            action.kind == "emergency_liquidate"
            or (action.details or {}).get("still_open")
            or (action.details or {}).get("unconfirmed")
            or (action.details or {}).get("errors")
            for action in db.scalars(
                select(RiskAction).where(
                    RiskAction.user_id == self.user_id,
                    RiskAction.status == "pending_reconciliation",
                )
            )
        )

    async def resume(self, reason: str = "用户开启") -> None:
        if not self.alpaca.configured:
            raise BrokerNotConfiguredError()
        async with self._account_op_lock:
            start_epoch = self._control_epoch

            def _check_resume_gate(db):
                active_incident = db.scalar(
                    select(ExecutionIncident.id).where(
                        ExecutionIncident.user_id == self.user_id,
                        ExecutionIncident.status == "active",
                    )
                )
                if active_incident is not None or self._unsettled_action(db):
                    raise ExecutionQuarantineError()

            await _run_db(_check_resume_gate)
            try:
                open_orders = await self._fresh_open_orders()
                positions = await self._fresh_positions()
                if (
                    await asyncio.to_thread(
                        self._audit_long_only_invariants, positions, open_orders
                    )
                    or self._uncertain_symbols
                ):
                    raise ExecutionQuarantineError()
                self._protection_snapshot = await asyncio.to_thread(
                    self.protection_status, open_orders, positions
                )
            except Exception as exc:
                raise ExecutionQuarantineError() from exc

            def _mark_running(db):
                if self._unsettled_action(db) or db.scalar(
                    select(ExecutionIncident.id).where(
                        ExecutionIncident.user_id == self.user_id,
                        ExecutionIncident.status == "active",
                    )
                ):
                    raise ExecutionQuarantineError()
                state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
                state.status = "running"
                state.reason = reason
                db.commit()

            async with self._control_lock:
                if self._control_epoch != start_epoch:
                    raise ExecutionQuarantineError()
                await _run_db(_mark_running)
                self._bump_control_epoch()
        await self.log("info", "engine", "交易引擎已开启")
        await websocket_manager.broadcast(self.user_id, "engine", {"status": "running"})

    async def disable_strategy(self, strategy_id: str) -> None:
        """Disable only at the same control gate used by automatic order submissions."""
        async with self._control_lock:

            def _disable(db):
                strategy = db.scalar(
                    select(Strategy).where(
                        Strategy.id == strategy_id,
                        Strategy.owner_user_id == self.user_id,
                    )
                )
                if strategy is None:
                    raise KeyError(strategy_id)
                if strategy_has_unresolved_execution(db, self.user_id, strategy_id):
                    raise StrategyExecutionActiveError()
                strategy.enabled = False
                db.commit()

            await _run_db(_disable)
            self._bump_control_epoch()

    async def update_risk_settings(self, values: dict[str, Any]) -> None:
        """Apply global risk changes at the same control boundary as order POSTs."""
        async with self._control_lock:

            def _update(db):
                settings = db.scalar(
                    select(RiskSettings).where(RiskSettings.user_id == self.user_id)
                )
                if settings is None:
                    raise RuntimeError("风险设置不存在")
                for key, value in values.items():
                    setattr(settings, key, value)
                db.commit()

            await _run_db(_update)
            self._bump_control_epoch()

    # ----- scoped halts (checklist 01) ------------------------------------
    def _known_order_roles(
        self, orders: list[dict] | None = None
    ) -> tuple[dict[str, str], dict[str, str], dict[str, bool]]:
        """Only load the current order groups when a snapshot is available."""
        roles: dict[str, str] = {}
        owners: dict[str, str] = {}
        with SessionLocal() as db:
            statement = select(OrderRecord).where(
                OrderRecord.user_id == self.user_id,
                (OrderRecord.account_scope == order_state.account_scope(self.alpaca))
                | OrderRecord.account_scope.is_(None),
            )
            if orders is not None:
                keys = {
                    str(row[field])
                    for row in orders
                    for field in ("id", "parent_order_id")
                    if row.get(field)
                }
                statement = statement.where(OrderRecord.id.in_(keys))
            records = db.scalars(statement).all()
            signal_ids = {item.signal_id for item in records if item.signal_id}
            signals = (
                dict(
                    db.execute(
                        select(Signal.id, Signal.action).where(
                            Signal.user_id == self.user_id, Signal.id.in_(signal_ids)
                        )
                    ).all()
                )
                if signal_ids
                else {}
            )
            strategies = db.scalars(
                select(Strategy).where(Strategy.owner_user_id == self.user_id)
            ).all()
        for record in records:
            signal_row = signals.get(record.signal_id) if record.signal_id is not None else None
            role = order_state.role_for_record(record, signal_row)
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
            rows = db.scalars(
                select(StrategyPosition).where(StrategyPosition.user_id == self.user_id)
            ).all()
        return {
            (row.strategy_id, row.symbol.upper()): float(row.qty or 0)
            for row in rows
            if abs(row.qty or 0) > 1e-9
        }

    async def _confirmed_terminals(
        self, requested: set[str], current: list[dict], expected: dict[str, dict]
    ) -> tuple[list[dict], set[str]]:
        """After cancellation, settle each target by id. Absence is not a terminal state."""
        if not requested:
            return [], set()
        observations = {str(order.get("id")): order for order in current}
        lookup = getattr(self.alpaca, "get_order_by_id", None)
        if not lookup and hasattr(self.alpaca, "get_orders"):
            try:
                history = self._flatten_orders(
                    await asyncio.to_thread(self.alpaca.get_orders, "all")
                )
                observations.update({str(row.get("id")): row for row in history})
            except Exception:
                pass
        confirmed: list[dict[str, Any]] = []
        unknown: set[str] = set()
        for key in sorted(requested):
            observed = observations.get(key)
            if not order_state.terminal_observation(observed, key, expected.get(key)) and lookup:
                try:
                    observed = await asyncio.to_thread(lookup, key)
                except Exception:
                    observed = None
            if observed is None or not order_state.terminal_observation(
                observed, key, expected.get(key)
            ):
                unknown.add(key)
            else:
                confirmed.append(observed)
        if confirmed:

            def _record_confirmed():
                external = self._sync_audit_fills(confirmed)
                for symbol, key in external.items():
                    self._activate_execution_incident(
                        symbol,
                        "撤单期间检测到外部卖出成交",
                        trigger_order_id=key,
                        details={"source": "cancel_verification"},
                    )

            await asyncio.to_thread(_record_confirmed)
        return confirmed, unknown

    async def _scoped_cancel(
        self,
        scope: str,
        strategy_id: str | None = None,
        only_ids: set[str] | None = None,
        *,
        action_id: int | None = None,
    ) -> dict[str, Any]:
        """Cancel the orders of ``scope`` and verify the result against fresh broker state.

        Cancellation is idempotent: only orders still open at the broker are
        targeted, and a lost cancel response is settled by checking the exact
        order.  No order is ever submitted here.
        """
        roles, owners, configured = await asyncio.to_thread(self._known_order_roles)
        strategy_orders = {order_id for order_id, owner in owners.items() if owner == strategy_id}
        current = self._flatten_orders(await self._fresh_open_orders())
        plan = execution_scope.halt_plan(
            current, roles, scope=scope, strategy_orders=strategy_orders
        )
        if only_ids is not None:
            # Rechecks retry the original targets only; later orders are never touched.
            plan["keep"] += [item for item in plan["cancel"] if item["order_id"] not in only_ids]
            plan["cancel"] = [item for item in plan["cancel"] if item["order_id"] in only_ids]
        expected = {item["order_id"]: item for item in plan["cancel"]}
        requested = set(expected) if only_ids is None else set(only_ids)
        if action_id is not None:
            # Make the original target set durable before the first broker mutation.
            def _record_targets(db):
                action = db.get(RiskAction, action_id)
                if not action or action.user_id != self.user_id:
                    raise ExecutionQuarantineError()
                requested.update((action.details or {}).get("targets") or [])
                action.details = {
                    **action.details,
                    "targets": sorted(requested),
                    "cancel_requested": plan["cancel"],
                }
                db.commit()

            await _run_db(_record_targets)
        errors: dict[str, str] = {}
        if scope == "account" and only_ids is None:
            try:
                await asyncio.to_thread(self.alpaca.cancel_all_orders)
            except Exception as exc:
                errors["*"] = type(exc).__name__
        for _attempt in range(2):
            targets = [
                order
                for order in current
                if execution_scope.is_open(order) and str(order.get("id") or "") in requested
            ]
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
                        errors[order_id] = type(exc).__name__
            current = self._flatten_orders(await self._fresh_open_orders())
        terminals, unknown = await self._confirmed_terminals(requested, current, expected)
        if not unknown:
            errors.clear()
        else:
            errors.update({key: "尚未核实撤单终态" for key in unknown})
        final = [
            execution_scope.summarize(row, execution_scope.order_role(row, roles))
            for row in terminals
        ]
        cancelled = {"canceled", "cancelled"}
        still_open = [
            execution_scope.summarize(order, execution_scope.order_role(order, roles))
            for order in current
            if execution_scope.is_open(order) and str(order.get("id") or "") in requested
        ]
        positions = await self._fresh_positions()
        position_qty = {
            str(item.get("symbol", "")).upper(): as_float(item.get("qty")) for item in positions
        }
        ledger_snapshot = await asyncio.to_thread(self._ledger_snapshot)
        coverage = execution_scope.protection_coverage(
            ledger_snapshot, current, roles, owners, configured, positions=position_qty
        )
        problems = [row for row in coverage if row["status"] in execution_scope.COVERAGE_PROBLEMS]
        kept = [
            execution_scope.summarize(order, execution_scope.order_role(order, roles))
            for order in current
            if execution_scope.is_open(order)
        ]
        return {
            "observed_at": datetime.now(UTC).isoformat(),
            "cancel_requested": plan["cancel"],
            "cancelled": [item for item in final if item["status"] in cancelled],
            "other_terminal": [item for item in final if item["status"] not in cancelled],
            "unconfirmed": sorted(unknown),
            "still_open": still_open,
            "kept": kept,
            "protection": coverage,
            "protection_problems": problems,
            "errors": errors,
        }

    async def _with_held_sibling_legs(self, orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Resolve omitted legs by persisted child identity and fresh parent details."""
        flat = self._flatten_orders(orders)
        if not flat:
            return []
        known = {str(order["id"]) for order in flat if order.get("id")}

        def _load_groups_and_clients(db):
            records = db.scalars(
                select(OrderRecord).where(
                    OrderRecord.user_id == self.user_id, OrderRecord.id.in_(known)
                )
            ).all()
            parent_ids = {record.id: order_state.parent_id(record) for record in records}
            grps = defaultdict(list)
            for order in flat:
                order_id = str(order.get("id") or "")
                parent = order.get("parent_order_id") or parent_ids.get(order_id)
                if parent:
                    order["parent_order_id"] = str(parent)
                    grps[str(parent)].append(order)
                elif (
                    order_id
                    and str(order.get("order_class") or "").lower().split(".")[-1] == "oco"
                    and not order.get("legs")
                ):
                    grps[order_id].append(order)
            if not grps:
                return grps, {}
            cl = dict(
                db.execute(
                    select(OrderRecord.id, OrderRecord.client_order_id).where(
                        OrderRecord.user_id == self.user_id,
                        OrderRecord.id.in_(list(grps)),
                        OrderRecord.strategy_id.is_not(None),
                    )
                ).all()
            )
            return grps, cl

        groups, clients = await _run_db(_load_groups_and_clients)
        if not groups:
            return flat
        read_id = getattr(self.alpaca, "get_order_by_id", None)
        read_client = getattr(self.alpaca, "get_order_by_client_id", None)
        observed_parents = {
            str(row["id"]): row for row in flat if row.get("id") and row.get("legs")
        }
        for parent_id, children in groups.items():
            observed = observed_parents.get(parent_id)
            if (
                observed
                and self._order_side(observed) == self._order_side(children[0])
                and str(observed.get("order_class", "")).lower().split(".")[-1] == "oco"
            ):
                # OCO has a take-profit parent plus a single stop child.
                children = [observed, *children]
            if len(children) >= 2:
                original = max(as_float(child.get("qty")) for child in children)
                remaining = original - sum(as_float(child.get("filled_qty")) for child in children)
                if (
                    len(children) != 2
                    or len({child.get("symbol") for child in children}) != 1
                    or len({self._order_side(child) for child in children}) != 1
                    or any(
                        execution_scope.is_open(child)
                        and execution_scope.remaining_qty(child) > remaining + 1e-6
                        for child in children
                    )
                ):
                    for child in children:
                        child["_group_unknown"] = True
                continue
            if parent_id not in clients:
                for child in children:
                    child["_group_unknown"] = True
                continue
            try:
                parent = None
                if read_id is not None:
                    parent = await asyncio.to_thread(read_id, parent_id)
                elif read_client is not None:
                    parent = await asyncio.to_thread(read_client, clients[parent_id])
            except Exception:
                parent = None
            if (
                not parent
                or str(parent.get("id")) != parent_id
                or str(parent.get("symbol", "")).upper()
                != str(children[0].get("symbol", "")).upper()
                or not parent.get("legs")
                or not all(
                    str(child.get("id"))
                    in {parent_id, *(str(leg.get("id")) for leg in parent["legs"])}
                    for child in children
                )
            ):
                for child in children:
                    child["_group_unknown"] = True
                continue
            for leg in self._flatten_orders([parent]):
                leg_id = str(leg.get("id") or "")
                if not leg_id or (
                    leg_id == parent_id
                    and self._order_side(parent) != self._order_side(children[0])
                ):
                    continue
                if (
                    leg_id in known
                    or execution_scope.is_open(leg)
                    or as_float(leg.get("filled_qty"))
                ):
                    flat.append(leg)
                    known.add(leg_id)
            if (
                str(parent.get("order_class") or "").lower().split(".")[-1] == "bracket"
                and len({str(item.get("id")) for item in parent["legs"]}) < 2
            ):
                for child in children:
                    child["_group_unknown"] = True
            if (
                self._order_side(parent) != self._order_side(children[0])
                and self._order_status_str(parent) != "filled"
            ):
                for child in flat:
                    if child.get("parent_order_id") == parent_id:
                        flag = (
                            "_group_unknown"
                            if self._order_is_terminal(parent)
                            else "_unfilled_parent"
                        )
                        child[flag] = True
        return self._flatten_orders(flat)

    def _prepare_halt(self, db, kind: str, reason: str) -> RiskAction:
        """Include unresolved local entries even when the first broker read times out."""
        account = order_state.account_scope(self.alpaca)
        working = db.scalars(
            select(OrderRecord).where(
                OrderRecord.user_id == self.user_id,
                (OrderRecord.account_scope == account) | OrderRecord.account_scope.is_(None),
                OrderRecord.status.not_in(TERMINAL_ORDER_STATUSES),
            )
        ).all()
        actions = dict(
            db.execute(
                select(Signal.id, Signal.action).where(
                    Signal.user_id == self.user_id,
                    Signal.id.in_([row.signal_id for row in working if row.signal_id]),
                )
            ).all()
        )
        targets = [
            row.id
            for row in working
            if execution_scope.cancel_on_halt(
                order_state.role_for_record(row, actions.get(row.signal_id))
            )
        ]
        action = RiskAction(
            user_id=self.user_id,
            kind=kind,
            reason=reason,
            scope="entries",
            status="pending_reconciliation",
            details={
                "observed_at": datetime.now(UTC).isoformat(),
                "targets": targets,
                "account_scope": account,
                "errors": {"snapshot": "等待券商核对"},
            },
        )
        db.add(action)
        return action

    def _save_risk_action(
        self,
        kind: str,
        scope: str,
        reason: str,
        details: dict[str, Any],
        action_id: int | None = None,
    ) -> int:
        status = (
            "pending_reconciliation"
            if details.get("still_open")
            or details.get("protection_problems")
            or details.get("errors")
            else "completed"
        )
        with SessionLocal() as db:
            row = db.get(RiskAction, action_id) if action_id else None
            if row is None:
                row = RiskAction(user_id=self.user_id, kind=kind, scope=scope, reason=reason)
                db.add(row)
                details = {
                    **details,
                    "initial_snapshot": dict(details),
                    "targets": [item["order_id"] for item in details.get("cancel_requested") or []],
                    "initial_cancelled": details.get("cancelled") or [],
                }
            else:
                previous = row.details or {}
                details = {
                    **details,
                    "initial_snapshot": previous.get("initial_snapshot") or dict(details),
                    "targets": previous.get("targets", []),
                    "initial_cancelled": previous.get(
                        "initial_cancelled", details.get("cancelled") or []
                    ),
                }
                history = list(previous.get("checks", []))[-9:]
                details["checks"] = history
            details.setdefault("checks", [])
            details["checks"] = [
                *details["checks"],
                {
                    "observed_at": details.get("observed_at"),
                    "status": status,
                    "still_open": len(details.get("still_open") or []),
                    "protection_problems": len(details.get("protection_problems") or []),
                },
            ]
            if row.status and (
                row.status != status
                or (row.details or {}).get("protection") != details.get("protection")
            ):
                db.add(
                    EventLog(
                        user_id=self.user_id,
                        category="risk",
                        level="info",
                        message=f"处置 #{row.id} 重新核对：{status}",
                        details={
                            "action_id": row.id,
                            "protection": details.get("protection"),
                            "observed_at": details.get("observed_at"),
                        },
                    )
                )
            row.details = {**details, "account_scope": order_state.account_scope(self.alpaca)}
            row.status = status
            db.commit()
            return row.id

    async def halt_new_risk(self, reason: str, *, kind: str = "circuit_breaker") -> int | None:
        """Stop new risk: pause the engine and cancel only unfilled QuantPilot entries.

        Exits, stop-loss/take-profit/trailing legs and manual orders stay active.
        """
        async with self._control_lock:

            def _pause_and_prepare(db):
                state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
                state.status = "paused"
                state.reason = reason
                action = self._prepare_halt(db, kind, reason) if self.alpaca.configured else None
                db.commit()
                return action.id if action else None

            action_id = await _run_db(_pause_and_prepare)
            self._bump_control_epoch()
        if action_id is not None:
            try:
                details = await self._scoped_cancel("entries", action_id=action_id)
            except Exception as exc:
                details = {
                    "observed_at": datetime.now(UTC).isoformat(),
                    "errors": {"snapshot": type(exc).__name__},
                }
            await asyncio.to_thread(
                self._save_risk_action, kind, "entries", reason, details, action_id
            )
        await self.log(
            "warning",
            "risk",
            f"已停止新增风险：{reason}（只撤销策略未成交入场单，保护单与手工单保留）",
            {"risk_action_id": action_id},
        )
        await websocket_manager.broadcast(
            self.user_id, "engine", {"status": "paused", "reason": reason}
        )
        alert_dispatcher.schedule_alert(
            self.user_id,
            severity="critical" if kind == "circuit_breaker" else "info",
            category="circuit_breaker" if kind == "circuit_breaker" else "engine_pause",
            message=f"已停止新增风险：{reason}",
            details={"risk_action_id": action_id, "kind": kind},
            dedup_key=f"{kind}:{reason}",
        )
        return action_id

    async def _halt_locked(self, reason: str, kind: str) -> int | None:
        return await self.halt_new_risk(reason, kind=kind)

    async def cancel_strategy_entries(
        self, strategy_id: str, reason: str, *, expected: str | None = None
    ) -> int | None:
        """Cancel one strategy's unfilled entries; its protections stay active."""
        async with self._account_op_lock, self._broker_post_lock:
            self._check_control_context(expected)
            details = await self._scoped_cancel("strategy", strategy_id)
        return await asyncio.to_thread(
            self._save_risk_action,
            "strategy_entries",
            "strategy",
            reason,
            {**details, "strategy_id": strategy_id},
        )

    def _check_control_context(self, expected: str | None) -> None:
        if expected is not None and (
            not expected or not secrets.compare_digest(self.control_context, expected)
        ):
            raise ValueError("账户连接已变化，请刷新后重新确认处置范围")

    async def cancel_all_orders(
        self, reason: str = "用户账户级紧急撤单", *, expected: str | None = None
    ) -> dict[str, Any]:
        """Explicit user emergency: cancel every open order, manual and protective included."""
        async with self._account_op_lock:
            async with self._control_lock:
                self._check_control_context(expected)
                self._bump_control_epoch()
            async with self._broker_post_lock:
                details = await self._scoped_cancel("account")
            action_id = await asyncio.to_thread(
                self._save_risk_action, "account_cancel", "account", reason, details
            )
        await self.log(
            "critical",
            "risk",
            f"{reason}：已请求撤销账户全部开放订单（含手工单与保护单）",
            {"risk_action_id": action_id},
        )
        return {"risk_action_id": action_id, **details}

    async def cancel_single_order(
        self,
        order_id: str,
        reason: str = "用户手动撤单",
        *,
        expected: str | None = None,
    ) -> dict[str, Any]:
        """Cancel one specific open order without touching any other orders."""
        target_id = order_id.strip()
        async with self._account_op_lock, self._submission_freeze_lock:
            self._check_control_context(expected)
            details = await self._scoped_cancel("account", only_ids={target_id})
            action_id = await asyncio.to_thread(
                self._save_risk_action,
                "single_order_cancel",
                "order",
                reason,
                {**details, "order_id": target_id},
            )
        await self.log(
            "warning",
            "risk",
            f"{reason}：已请求撤销订单 {target_id}",
            {"risk_action_id": action_id, "order_id": target_id},
        )
        return {"risk_action_id": action_id, "order_id": target_id, **details}

    async def close_single_position(
        self,
        symbol: str,
        reason: str = "用户手动平仓",
        *,
        expected: str | None = None,
    ) -> dict[str, Any]:
        """Close one open position and cancel open orders for that symbol only."""
        target_symbol = symbol.strip().upper()
        async with self._account_op_lock, self._submission_freeze_lock:
            self._check_control_context(expected)
            try:
                outcome = await asyncio.to_thread(self.alpaca.close_position, target_symbol)
            except Exception as exc:
                await self.log(
                    "error",
                    "risk",
                    f"{target_symbol} 平仓请求异常，请核实持仓与保护单后再操作",
                    {"symbol": target_symbol, "error_type": type(exc).__name__},
                )
                raise
            action_id = await asyncio.to_thread(
                self._save_risk_action,
                "single_position_close",
                "position",
                reason,
                {
                    "observed_at": datetime.now(UTC).isoformat(),
                    "symbol": target_symbol,
                    "order": outcome if isinstance(outcome, dict) else {"result": outcome},
                    "note": f"已提交 {target_symbol} 单标的平仓请求（仅撤销该标的开放订单）",
                },
            )
        await self.log(
            "warning",
            "risk",
            f"{reason}：已提交 {target_symbol} 平仓指令",
            {"risk_action_id": action_id, "symbol": target_symbol},
        )
        return {"risk_action_id": action_id, "symbol": target_symbol, "order": outcome}

    async def pause(self, reason: str = "用户暂停", cancel_orders: bool = True) -> None:
        """User pause: stop new signals; with ``cancel_orders`` also cancel unfilled entries.

        Protective legs, exits and manual orders are never cancelled by a pause;
        use :meth:`cancel_all_orders` for an account-level emergency.
        """
        if cancel_orders:
            await self.halt_new_risk(reason, kind="user_pause")
            return
        async with self._control_lock:

            def _mark_paused(db):
                state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
                state.status = "paused"
                state.reason = reason
                db.commit()

            await _run_db(_mark_paused)
            self._bump_control_epoch()
        await self.log("warning", "engine", f"交易引擎已暂停：{reason}")
        await websocket_manager.broadcast(
            self.user_id, "engine", {"status": "paused", "reason": reason}
        )

    async def recheck_risk_actions(self) -> None:
        """Settle actions left pending (lost cancel responses, restarts, protection gaps).

        Re-reads broker state, retries cancelling the same entries if they are
        still open, and recomputes protection.  It never submits an order.
        """

        def _load_pending_actions(db):
            pending = db.scalars(
                select(RiskAction)
                .where(
                    RiskAction.user_id == self.user_id,
                    RiskAction.status == "pending_reconciliation",
                )
                .order_by(RiskAction.id)
            ).all()
            return [
                (
                    row.id,
                    row.kind,
                    row.scope,
                    row.reason,
                    (row.details or {}).get("strategy_id"),
                    set((row.details or {}).get("targets") or []),
                    (row.details or {}).get("account_scope"),
                )
                for row in pending
            ]

        items = await _run_db(_load_pending_actions)
        if not items:
            return
        for action_id, kind, scope, reason, strategy_id, targets, account in items:
            if account and account != order_state.account_scope(self.alpaca):
                continue
            try:
                if kind == "emergency_liquidate":
                    await self._settle_liquidation(action_id)
                    continue
                if kind == "single_position_close":
                    continue
                details = await self._scoped_cancel(
                    "account"
                    if scope == "order"
                    else scope
                    if scope in {"strategy", "account"}
                    else "entries",
                    strategy_id,
                    only_ids=targets,
                )
            except Exception as exc:
                logger.warning("Risk action %s recheck failed: %s", action_id, exc)
                continue
            await asyncio.to_thread(
                self._save_risk_action,
                kind,
                scope,
                reason,
                {**details, **({"strategy_id": strategy_id} if strategy_id else {})},
                action_id,
            )

    async def emergency_liquidate(
        self, reason: str = "用户紧急平仓", *, expected: str | None = None
    ) -> list[Any]:
        # Keep the account-operation barrier from the pause boundary through the
        # cancel-and-close request so resume or credential replacement cannot
        # redirect any part of the emergency action to another account.
        async with self._account_op_lock:

            def _pause_and_reserve_emergency(db):
                state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
                state.status = "paused"
                state.reason = reason
                db.commit()
                if db.scalar(
                    select(RiskAction.id).where(
                        RiskAction.user_id == self.user_id,
                        RiskAction.kind == "emergency_liquidate",
                        RiskAction.status == "pending_reconciliation",
                    )
                ):
                    raise ExecutionQuarantineError()
                action = RiskAction(
                    user_id=self.user_id,
                    kind="emergency_liquidate",
                    scope="account",
                    reason=reason,
                    status="pending_reconciliation",
                    details={
                        "observed_at": datetime.now(UTC).isoformat(),
                        "account_scope": order_state.account_scope(self.alpaca),
                        "note": "紧急平仓请求待核实，禁止重复提交",
                    },
                )
                db.add(action)
                db.commit()
                return action.id

            async with self._control_lock:
                self._check_control_context(expected)
                action_id = await _run_db(_pause_and_reserve_emergency)
                self._bump_control_epoch()
            # Drain any POST which passed its final gate before the pause.
            async with self._broker_post_lock:
                result = await asyncio.to_thread(self.alpaca.close_all_positions)
            requests = []
            for item in result or []:
                body = item.get("body", item) if isinstance(item, dict) else None
                if isinstance(body, dict) and body.get("id"):
                    requests.append(
                        {k: str(body.get(k) or "") for k in ("id", "symbol", "side", "qty")}
                    )

            def _record_emergency_requests(db):
                action = db.get(RiskAction, action_id)
                action.details = {
                    **action.details,
                    "requests": requests,
                    "note": "已发出紧急平仓请求，等待成交、持仓及委托核实",
                }
                db.commit()

            await _run_db(_record_emergency_requests)
            await self._settle_liquidation(action_id)
        await self.log("critical", "risk", "已向当前券商账户发送全部平仓指令")
        await websocket_manager.broadcast(self.user_id, "engine", {"status": "liquidating"})
        return result

    async def _settle_liquidation(self, action_id: int) -> None:
        """An accepted close request is not proof of execution. Never re-post it here."""

        def _load_liquidation(db):
            action = db.get(RiskAction, action_id)
            if (
                not action
                or action.user_id != self.user_id
                or action.status != "pending_reconciliation"
                or (action.details or {}).get("account_scope")
                != order_state.account_scope(self.alpaca)
            ):
                return None
            return (action.details or {}).get("requests")

        requests = await _run_db(_load_liquidation)
        if requests is None:
            return
        try:
            positions = await self._fresh_positions()
            if any(abs(as_float(row["qty"])) > 1e-9 for row in positions):
                return
            if any(execution_scope.is_open(row) for row in await self._fresh_open_orders()):
                return
            closed: defaultdict[str, float] = defaultdict(float)
            for request in requests:
                order = await asyncio.to_thread(self.alpaca.get_order_by_id, request["id"])
                if (
                    order is None
                    or not order_state.terminal_observation(order, request["id"], request)
                    or self._order_status_str(order) != "filled"
                ):
                    return
                symbol = str(order["symbol"]).upper()
                closed[symbol] += float(order["filled_qty"]) * (
                    1 if self._order_side(order) == "sell" else -1
                )
            ledger = await asyncio.to_thread(self._ledger_snapshot)
            required: defaultdict[str, float] = defaultdict(float)
            for (_, symbol), qty in ledger.items():
                required[symbol] += qty
            for symbol, qty in required.items():
                if abs(qty) <= 1e-9 or closed[symbol] * qty < qty * qty - 1e-9:
                    return
                lookup = getattr(self.alpaca, "get_position_qty", None)
                if lookup and not abs(float(await asyncio.to_thread(lookup, symbol))) <= 1e-9:
                    return
            if any(abs(as_float(row["qty"])) > 1e-9 for row in await self._fresh_positions()):
                return
        except Exception as exc:
            await self.log(
                "warning",
                "risk",
                "紧急平仓结果仍待核对",
                {"action_id": action_id, "error": type(exc).__name__},
            )
            return

        def _complete_liquidation(db):
            action = db.get(RiskAction, action_id)
            rows = db.scalars(
                select(StrategyPosition).where(
                    StrategyPosition.user_id == self.user_id, StrategyPosition.qty != 0
                )
            ).all()
            if ledger != {(row.strategy_id, row.symbol.upper()): row.qty for row in rows}:
                return
            for row in rows:
                row.qty, row.entry_count = 0, 0
            action.status = "completed"
            action.details = {
                **action.details,
                "verified_at": datetime.now(UTC).isoformat(),
                "closed_qty": dict(closed),
                "note": "已核实平仓成交、空仓及无开放委托",
            }
            db.commit()

        await _run_db(_complete_liquidation)

    async def log(
        self, level: str, category: str, message: str, details: dict | None = None
    ) -> None:
        def _insert_log(db):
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

        await _run_db(_insert_log)
        await websocket_manager.broadcast(
            self.user_id,
            "log",
            {
                "level": level,
                "category": category,
                "message": message,
                "timestamp": datetime.now(UTC).isoformat(),
            },
        )

    async def _cash_snapshot(self) -> tuple[dict, float]:
        reader = getattr(self.alpaca, "get_account_fresh", None) or self.alpaca.get_account
        account = await asyncio.to_thread(reader)
        cash = as_float(account.get("cash"), math.nan)
        if not math.isfinite(cash) or account.get("trading_blocked"):
            raise AlpacaTransientError("现金余额不可核实或账户被限制")
        return account, cash

    async def _sweep_quote(self, symbol: str, side: str, settings: RiskSettings) -> float:
        quotes = await asyncio.to_thread(self.alpaca.get_latest_quotes, [symbol])
        quote = quotes.get(symbol) or {}
        price = as_float(quote.get(f"{side}_price") or quote.get("bp" if side == "bid" else "ap"))
        stamp = self._payload_datetime(quote.get("timestamp") or quote.get("t"))
        if (
            not stamp
            or not math.isfinite(price)
            or price <= 0
            or not -2 <= (datetime.now(UTC) - stamp).total_seconds() <= settings.stale_data_seconds
        ):
            raise AlpacaTransientError("现金管理最新报价无效或过期")
        return price

    def _sweep_working(self, db, symbol: str) -> bool:
        return bool(
            auxiliary.pending(db, self.user_id)
            or db.scalar(
                select(OrderRecord.id).where(
                    OrderRecord.user_id == self.user_id,
                    OrderRecord.symbol == symbol,
                    OrderRecord.purpose.in_(
                        [execution_scope.ROLE_CASH_ENTRY, execution_scope.ROLE_CASH_EXIT]
                    ),
                    OrderRecord.status.not_in(TERMINAL_ORDER_STATUSES),
                )
            )
        )

    async def _execute_cash_sweep_liquidation_if_needed(
        self, risk_settings: RiskSettings, target_symbol: str, estimated_cost: float, signal_id: str
    ) -> bool:
        symbol = risk_settings.cash_sweep_symbol.upper()
        if target_symbol.upper() == symbol:
            return True
        if (
            not risk_settings.cash_sweep_enabled
            or not math.isfinite(estimated_cost)
            or estimated_cost <= 0
            or not getattr(self.alpaca, "paper", False)
            or getattr(self.alpaca, "broker_name", "alpaca") != "alpaca"
        ):
            return False
        account = order_state.account_scope(self.alpaca)
        start_epoch = self._control_epoch
        key = auxiliary.client_key("qp-sweep-sell-", account, self.user_id, signal_id)
        try:
            snapshot, cash = await self._cash_snapshot()
            positions = await self._fresh_positions()
            from .portfolio import account_checks

            if account_checks(snapshot, positions):
                self.account_snapshot_issue = "赎回前现金与持仓快照不一致，暂停新增风险"
                return False
            cash -= sum(
                abs(as_float(row.get("market_value")))
                for row in positions
                if as_float(row.get("qty")) < 0
            )
            cost = estimated_cost - cash

            def _check_sweep_state(db):
                owned_qty = self._managed_cash_qty(db, risk_settings, positions)
                prior = db.get(AuxiliaryIntent, key)
                if self._sweep_working(db, symbol):
                    return ("stop", False, owned_qty)
                if prior:
                    order = db.get(OrderRecord, prior.order_id) if prior.order_id else None
                    if not order or order.status != "filled" or order.filled_qty < prior.qty:
                        return ("stop", False, owned_qty)
                    return ("stop", cost <= 0 and self._control_allows(), owned_qty)
                return ("continue", False, owned_qty)

            sweep_action, sweep_result, owned = await _run_db(_check_sweep_state)
            if sweep_action == "stop":
                return sweep_result
            if cost <= 0:
                return await asyncio.to_thread(self._control_allows)
            if owned <= 0:
                return False
            bid = await self._sweep_quote(symbol, "bid", risk_settings)
            qty = math.ceil(cost * (1 + risk_settings.cash_sweep_buffer_pct / 100) / bid)
            if (
                qty > owned
                or qty > self._position_qty(positions, symbol)
                or not (await asyncio.to_thread(self.alpaca.get_clock)).get("is_open")
            ):
                return False
            await self._verify_long_only_sell_capacity(symbol, qty, key)

            def _reserve_sweep_exit(db):
                current = db.scalar(
                    select(RiskSettings).where(RiskSettings.user_id == self.user_id)
                )
                if (
                    not current
                    or not current.cash_sweep_enabled
                    or current.cash_sweep_symbol != symbol
                    or self._sweep_working(db, symbol)
                    or self._managed_cash_qty(db, current, positions) < qty
                ):
                    return None
                return auxiliary.reserve(
                    db,
                    client_id=key,
                    user_id=self.user_id,
                    account=account,
                    symbol=symbol,
                    qty=qty,
                    purpose=execution_scope.ROLE_CASH_EXIT,
                    details={
                        "target_symbol": target_symbol,
                        "signal_id": signal_id,
                        "shortfall": cost,
                    },
                )

            async with self._control_lock:
                if (
                    self._control_epoch != start_epoch
                    or account != order_state.account_scope(self.alpaca)
                    or not await asyncio.to_thread(self._control_allows)
                ):
                    return False
                intent = await _run_db(_reserve_sweep_exit)
            if intent is None:
                return False
            order = await self._post_auxiliary(
                intent, self.alpaca.submit_exit_order, symbol, qty, key
            )
            if not order:
                return False
            await self.log(
                "info",
                "order",
                f"[现金管理] 买入 {target_symbol} 自动市价卖出 {qty} 股 {symbol} 释放资金",
                {
                    "target_symbol": target_symbol,
                    "sweep_symbol": symbol,
                    "qty": qty,
                    "order_id": order["id"],
                    "status": self._order_status_str(order),
                },
            )
            return False
        except Exception as exc:
            await self.log(
                "warning",
                "risk",
                f"[现金管理] 自动赎回 {symbol} 未确认，暂停关联买单",
                {"signal_id": signal_id, "error": type(exc).__name__},
            )
            return False

    def last_cash_rotation_at(self) -> datetime | None:
        """Last strategy buy or SGOV redemption; reinvestment waits after either."""
        with SessionLocal() as db:
            values = [
                db.scalar(
                    select(func.max(AuxiliaryIntent.created_at)).where(
                        AuxiliaryIntent.user_id == self.user_id,
                        AuxiliaryIntent.purpose.in_(
                            [execution_scope.ROLE_CASH_ENTRY, execution_scope.ROLE_CASH_EXIT]
                        ),
                    )
                ),
                db.scalar(
                    select(func.max(EventLog.created_at)).where(
                        EventLog.user_id == self.user_id,
                        EventLog.message.like("[现金管理] 买入 %自动市价卖出%"),
                    )
                ),
                db.scalar(
                    select(func.max(OrderRecord.submitted_at)).where(
                        OrderRecord.user_id == self.user_id,
                        OrderRecord.strategy_id.is_not(None),
                        OrderRecord.side == "buy",
                    )
                ),
            ]
        stamps = [
            value.replace(tzinfo=UTC) if value.tzinfo is None else value
            for value in values
            if value is not None
        ]
        return max(stamps) if stamps else None

    def cash_sweep_status(
        self, risk_settings: RiskSettings, now: datetime | None = None
    ) -> dict[str, Any]:
        now = now or datetime.now(UTC)
        paused_until = getattr(risk_settings, "cash_sweep_paused_until", None)
        if paused_until is not None and paused_until.tzinfo is None:
            paused_until = paused_until.replace(tzinfo=UTC)
        last = self.last_cash_rotation_at()
        cooldown_until = (
            last
            + timedelta(minutes=int(getattr(risk_settings, "cash_sweep_cooldown_minutes", 0) or 0))
            if last
            else None
        )
        if not getattr(risk_settings, "cash_sweep_enabled", False):
            state, reason, until = "disabled", "自动现金管理未启用", None
        elif paused_until and paused_until > now:
            state, reason, until = (
                "paused",
                "自动买入已暂停（赎回仍可为策略买单释放资金）",
                paused_until,
            )
        elif cooldown_until and cooldown_until > now:
            state, reason, until = (
                "cooldown",
                "最近发生策略买入或赎回，冷却期内不再买入",
                cooldown_until,
            )
        else:
            state, reason, until = "ready", "满足条件时可自动买入", None
        return {
            "state": state,
            "reason": reason,
            "until": until,
            "last_rotation_at": last,
            "min_trade_usd": float(getattr(risk_settings, "cash_sweep_min_trade_usd", 0) or 0),
        }

    def recent_cash_orders(self, db, limit: int = 12) -> list[dict]:
        scope = order_state.account_scope(self.alpaca)
        purposes = [execution_scope.ROLE_CASH_ENTRY, execution_scope.ROLE_CASH_EXIT]
        records = db.scalars(
            select(OrderRecord)
            .where(
                OrderRecord.user_id == self.user_id,
                OrderRecord.account_scope == scope,
                OrderRecord.purpose.in_(purposes),
            )
            .order_by(OrderRecord.submitted_at.desc())
            .limit(limit)
        ).all()
        items = [
            {
                "reference": record.id[:12],
                "created_at": record.submitted_at,
                "symbol": record.symbol,
                "side": record.side,
                "qty": record.qty,
                "status": record.status,
                "filled_qty": record.filled_qty,
                "reason": order_state.order_data(record).get("reject_reason"),
            }
            for record in records
        ]
        for intent in db.scalars(
            select(AuxiliaryIntent)
            .where(
                AuxiliaryIntent.user_id == self.user_id,
                AuxiliaryIntent.account_scope == scope,
                AuxiliaryIntent.order_id.is_(None),
                AuxiliaryIntent.purpose.in_(purposes),
            )
            .order_by(AuxiliaryIntent.created_at.desc())
            .limit(limit)
        ):
            items.append(
                {
                    "reference": intent.client_order_id[-12:],
                    "created_at": intent.created_at,
                    "symbol": intent.symbol,
                    "side": "buy" if intent.purpose == purposes[0] else "sell",
                    "qty": intent.qty,
                    "status": intent.status,
                    "reason": (intent.details or {}).get("last_error"),
                }
            )
        return sorted(
            items,
            key=lambda row: (
                order_state.parse_time(row["created_at"]) or datetime.min.replace(tzinfo=UTC)
            ),
            reverse=True,
        )[:limit]

    def cash_sweep_block_reason(self, risk_settings: RiskSettings) -> str:
        status = self.cash_sweep_status(risk_settings)
        return "" if status["state"] == "ready" else status["reason"]

    async def _execute_cash_sweep_investment(self, risk_settings: RiskSettings) -> None:
        if (
            not getattr(self.alpaca, "supports_cash_sweep", True)
            or not getattr(self.alpaca, "paper", False)
            or getattr(self.alpaca, "broker_name", "alpaca") != "alpaca"
            or await asyncio.to_thread(self.cash_sweep_block_reason, risk_settings)
            or self.last_reconciliation_error
            or self.account_snapshot_issue
        ):
            return
        symbol = risk_settings.cash_sweep_symbol.upper()
        scope = order_state.account_scope(self.alpaca)
        start_epoch = self._control_epoch
        try:
            if not (await asyncio.to_thread(self.alpaca.get_clock)).get("is_open"):
                return
            if not await asyncio.to_thread(self._control_allows) or self._uncertain_symbols:
                return

            def _check_investment_gate(db):
                state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
                return bool(
                    self._unsettled_action(db)
                    or (
                        self._task is not None
                        and self.reconciliation_gate(state, datetime.now(UTC))
                    )
                )

            if await _run_db(_check_investment_gate):
                return
            snapshot, cash = await self._cash_snapshot()
            positions = await self._fresh_positions()
            from .portfolio import account_checks

            if account_checks(snapshot, positions):
                self.account_snapshot_issue = "现金管理账户净值与持仓无法核实，暂停新增风险"
                return
            cash -= sum(
                abs(as_float(row.get("market_value")))
                for row in positions
                if as_float(row.get("qty")) < 0
            )
            if cash <= 50 or not math.isfinite(cash):
                return
            orders = await self._fresh_open_orders()
            if any(
                self._order_side(order) == "buy" and not self._order_is_terminal(order)
                for order in orders
            ):
                return
            if await asyncio.to_thread(self._audit_long_only_invariants, positions, orders):
                return
            if any(
                row["status"] in execution_scope.COVERAGE_PROBLEMS
                for row in await asyncio.to_thread(self.protection_status, orders, positions)
            ):
                return
            price = await self._sweep_quote(symbol, "ask", risk_settings)
            equity = as_float(snapshot.get("equity"))
            power = as_float(snapshot.get("buying_power"))
            current_value = abs(self._position_qty(positions, symbol)) * price
            if (
                not math.isfinite(power)
                or not math.isfinite(equity)
                or power <= 0
                or equity <= 0
                or any(
                    not math.isfinite(as_float(row.get("market_value"), math.nan))
                    for row in positions
                )
            ):
                return
            gross = sum(abs(as_float(row.get("market_value"))) for row in positions)
            free = min(
                cash - 50,
                power,
                equity * risk_settings.max_symbol_pct / 100 - current_value,
                equity * risk_settings.max_total_exposure_pct / 100 - gross,
            )
            qty = math.floor(free / (price * (1 + risk_settings.cash_sweep_buffer_pct / 100)))
            if qty < 1 or qty * price < risk_settings.cash_sweep_min_trade_usd:
                return

            def _reserve_sweep_buy(db):
                state = db.scalar(select(EngineState).where(EngineState.user_id == self.user_id))
                current = db.scalar(
                    select(RiskSettings).where(RiskSettings.user_id == self.user_id)
                )
                pending = db.scalar(
                    select(Signal.id).where(
                        Signal.user_id == self.user_id,
                        Signal.status.in_(UNRESOLVED_ORDER_STATUSES),
                    )
                )
                if (
                    not current
                    or self.cash_sweep_block_reason(current)
                    or current.cash_sweep_symbol != symbol
                    or self._risk_settings_snapshot(current)
                    != self._risk_settings_snapshot(risk_settings)
                    or current.cash_sweep_buffer_pct != risk_settings.cash_sweep_buffer_pct
                    or qty * price < current.cash_sweep_min_trade_usd
                    or self._sweep_working(db, symbol)
                    or pending
                    or not self._control_allows()
                    or scope != order_state.account_scope(self.alpaca)
                ):
                    return None, None, None
                decision = self.risk.check_session_limits(snapshot, current, state)
                db.commit()
                if not decision.allowed:
                    return decision, None, None
                client_key = auxiliary.client_key(
                    "qp-sweep-buy-",
                    scope,
                    self.user_id,
                    symbol,
                    datetime.now(ET).date().isoformat(),
                    cash,
                    self._position_qty(positions, symbol),
                )
                if db.get(AuxiliaryIntent, client_key):
                    return None, None, None
                reserved = auxiliary.reserve(
                    db,
                    client_id=client_key,
                    user_id=self.user_id,
                    account=scope,
                    symbol=symbol,
                    purpose=execution_scope.ROLE_CASH_ENTRY,
                    qty=qty,
                    details={"cash": cash, "price": price},
                )
                return decision, client_key, reserved

            async with self._submission_freeze_lock, self._broker_post_lock:
                async with self._control_lock:
                    if (
                        self._control_epoch != start_epoch
                        or self._uncertain_symbols
                        or scope != order_state.account_scope(self.alpaca)
                    ):
                        return
                    risk, key, intent = await _run_db(_reserve_sweep_buy)
                if risk is None:
                    return
                if not risk.allowed:
                    if risk.halt_engine:
                        await self.halt_new_risk(risk.reason, kind="circuit_breaker")
                    return
                order = await self._post_auxiliary(
                    intent,
                    self.alpaca.submit_entry_order,
                    symbol=symbol,
                    qty=qty,
                    notional=None,
                    order_type="market",
                    time_in_force="day",
                    client_order_id=key,
                )
                if order:
                    await self.log(
                        "info",
                        "order",
                        f"[现金管理] 已请求买入 {qty} 股 {symbol}",
                        {
                            "sweep_symbol": symbol,
                            "qty": qty,
                            "order_id": order["id"],
                            "status": self._order_status_str(order),
                        },
                    )
        except Exception as exc:
            await self.log(
                "warning",
                "risk",
                f"[现金管理] 暂缓自动买入 {symbol}，数据或订单未确认",
                {"error": type(exc).__name__},
            )
