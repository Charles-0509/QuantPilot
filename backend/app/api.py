from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
import time
from collections.abc import Iterable
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from zoneinfo import ZoneInfo

import pandas as pd
from fastapi import (
    APIRouter,
    BackgroundTasks,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import Response
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, defer

from . import __version__ as APP_VERSION
from . import database
from .config import get_settings
from .database import SessionLocal
from .database import get_db as get_db
from .dependencies import (
    ActiveEngine,
    ActiveRuntime,
    AlpacaClient,
    CurrentUserId,
    DbSession,
    OptionalActiveEngine,
    OptionalActiveRuntime,
    OptionalAlpacaClient,
    OptionalCurrentUserId,
)
from .dependencies import current_user_id as current_user_id
from .dependencies import get_alpaca as get_alpaca
from .dependencies import get_engine as get_engine
from .dependencies import get_runtime as get_runtime
from .dependencies import require_session as require_session
from .models import (
    AlertChannel,
    AlertDelivery,
    AuxiliaryIntent,
    BacktestArtifact,
    BacktestRun,
    BrokerSettings,
    ConnectionConfig,
    EngineState,
    EventLog,
    ExecutionIncident,
    LlmSettings,
    OrderRecord,
    ResearchArtifact,
    ResearchStudy,
    RiskAction,
    RiskSettings,
    Signal,
    Strategy,
    StrategyPosition,
    StrategyVersion,
    WatchlistGroup,
    WatchlistItem,
    utcnow,
)
from .schemas import (
    AccountCancelAction,
    ActiveAlertItem,
    ActiveAlertsRead,
    AlertChannelCreate,
    AlertChannelRead,
    AlertChannelUpdate,
    AlertDeliveryRead,
    AlertTestResult,
    BacktestRead,
    BacktestRequest,
    BacktestSummaryRead,
    ConnectionConfigRead,
    ConnectionConfigUpdate,
    DraftBacktestRead,
    DraftBacktestRequest,
    EngineAction,
    LlmSettingsUpdate,
    OrderCancelAction,
    PositionCloseAction,
    ResearchFreezeRequest,
    ResearchStudyCreate,
    ResearchTrialRequest,
    RiskSettingsRead,
    RiskSettingsUpdate,
    RuleDefinition,
    StrategyCreate,
    StrategyDraftRequest,
    StrategyRead,
    StrategyVersionRead,
    WatchlistGroupCreate,
    WatchlistGroupUpdate,
    WatchlistItemCreate,
    WatchlistItemUpdate,
    WatchlistUpdate,
)
from .services import execution_scope, order_state, research
from .services.alerts import (
    WebhookUrlError,
    alert_dispatcher,
    mask_webhook_url,
    validate_webhook_url,
)
from .services.alpaca_service import AlpacaService
from .services.backtest_artifacts import pack_experiment, run_stock_backtest
from .services.backtest_bars import extract_artifact_bars
from .services.backtest_compare import compare_feeds, compare_with_paper
from .services.broker_service import BrokerService
from .services.credentials import CredentialDecryptionError, decrypt_credential, encrypt_credential
from .services.draft_backtest import DraftBacktestConcurrencyError, draft_backtest_store
from .services.engine import (
    BrokerNotConfiguredError,
    ConnectionReconfigurationBlockedError,
    ExecutionQuarantineError,
    StrategyExecutionActiveError,
    TradingEngine,
)
from .services.instruments import is_option_symbol
from .services.market_cache import TIMEFRAMES as CACHE_TIMEFRAMES
from .services.market_cache import MarketCache
from .services.option_backtest import OPTION_DATA_START, RecordingOptionHistory, run_option_backtest
from .services.performance import EXIT_LABELS, _fee, exit_kind, strategy_performance
from .services.performance import _fill_time as fill_time
from .services.portfolio import enabled_strategy_count
from .services.quotes import market_quotes
from .services.rules import required_history
from .services.runtime import UserRuntime, build_alpaca, build_ibkr, with_market_data
from .services.strategy_ai import StrategyAIError, draft_strategy, test_connection
from .services.strategy_safety import strategy_has_unresolved_execution
from .services.websocket import websocket_manager

_DEFAULT_SESSION_LOCAL = SessionLocal


def _session_local():
    return SessionLocal if SessionLocal is not _DEFAULT_SESSION_LOCAL else database.SessionLocal


logger = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")
router = APIRouter(prefix="/api")
backtest_semaphore = asyncio.Semaphore(2)
MAX_SUBSCRIBED_SYMBOLS = 30
SUBSCRIPTION_LIMIT_DETAIL = f"自选股与已启用策略合计最多订阅{MAX_SUBSCRIBED_SYMBOLS}个股票代码"


def service_error(exc: Exception) -> HTTPException:
    user_message = getattr(exc, "user_message", None)
    return HTTPException(
        status_code=503,
        detail=user_message or "券商连接暂时不可用，系统将自动重试",
    )


def ensure_strategy_definition_is_mutable(db: Session, user_id: int, strategy_id: str) -> None:
    if strategy_has_unresolved_execution(db, user_id, strategy_id):
        raise HTTPException(
            status_code=409,
            detail="该策略仍有持仓、待对账信号或未结订单，暂不能修改或删除",
        )


def engine_connection_state(connection: dict[str, Any]) -> str:
    state = str(connection.get("state", "unknown"))
    if state == "degraded" and TradingEngine._accepting_new_orders(connection):
        return "connected"
    return state


def operational_engine_status(
    desired_status: str, connection: dict[str, Any]
) -> tuple[str, bool, str]:
    if desired_status != "running":
        return "paused", False, "交易引擎已暂停"
    connection_state = engine_connection_state(connection)
    if connection_state == "connected":
        return "active", True, "交易链路正常"
    if connection_state == "circuit_open":
        return "circuit_open", False, "券商连接保护已开启，等待自动恢复"
    return "degraded", False, "券商连接不稳定，暂缓策略评估与新订单"


@router.get("/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "default_mode": "paper",
        "brokers": ["alpaca", "ibkr"],
        "version": APP_VERSION,
        "release": os.environ.get("QUANTPILOT_RELEASE") or "dev",
    }


@router.get("/metadata")
def metadata() -> dict[str, Any]:
    return {
        "timeframes": ["5Min", "15Min", "30Min", "1Hour", "1Day"],
        "operators": [">", ">=", "<", "<=", "==", "crosses_above", "crosses_below"],
        "indicators": {
            "SMA": {"period": 20},
            "EMA": {"period": 20},
            "RSI": {"period": 14},
            "MACD": {"fast": 12, "slow": 26, "signal": 9},
            "BOLLINGER": {"period": 20, "std": 2},
            "ATR": {"period": 14},
            "ROC": {"period": 12},
            "HIGHEST": {"period": 20, "exclude_current": True},
            "LOWEST": {"period": 20, "exclude_current": True},
            "VOLUME_SMA": {"period": 20, "multiplier": 1.5},
            "DEVIATION": {"period": 20},
        },
        "paper_only": False,
        "default_mode": "paper",
        "alpaca_paper_only": True,
        "max_iex_symbols": 30,
    }


def _build_connection_payload(raw_status: dict[str, Any]) -> dict[str, Any]:
    snapshot = dict(raw_status)
    failures = (snapshot.get("health") or {}).get("failed_operations") or []
    snapshot["execution_dependencies_ready"] = TradingEngine._accepting_new_orders(snapshot)
    snapshot["operation_issues"] = [
        {key: item.get(key) for key in ("operation", "channel", "category", "at")}
        for item in failures
    ]
    if (
        snapshot.get("state") == "degraded"
        and snapshot["execution_dependencies_ready"]
        and failures
    ):
        snapshot["message"] = "交易所需的基础接口可用，部分功能仍有待复核的错误"
    return snapshot


@router.get("/connection")
def connection(alpaca: AlpacaClient) -> dict[str, Any]:
    # This endpoint is polled by the UI. It must only read the in-memory health
    # snapshot and must never generate another Alpaca request by itself.
    return _build_connection_payload(alpaca.connection_status())


def data_keys_client(alpaca: Any, user_id: int) -> AlpacaService:
    """The Alpaca client holding this user's keys (the broker itself, or the data source)."""
    if getattr(alpaca, "broker_name", "alpaca") == "alpaca":
        return alpaca
    return getattr(alpaca, "data", None) or build_alpaca(alpaca.settings, user_id)


@router.get("/connection/config", response_model=ConnectionConfigRead)
def connection_config(alpaca: AlpacaClient, user_id: CurrentUserId) -> dict[str, Any]:
    """Return connection metadata only; API secrets are never returned."""
    return data_keys_client(alpaca, user_id).connection_config()


async def rebuild_market_data(runtime: UserRuntime, user_id: int) -> None:
    def _build_client():
        with _session_local()() as db:
            broker_settings = db.get(BrokerSettings, user_id)
        return with_market_data(
            runtime.alpaca.settings,
            user_id,
            broker_settings,
            build_ibkr(runtime.alpaca.settings, broker_settings),
        )

    client = await asyncio.to_thread(_build_client)
    await runtime.replace_broker(client)


@router.put("/connection/config", response_model=ConnectionConfigRead)
async def update_connection_config(
    payload: ConnectionConfigUpdate,
    alpaca: AlpacaClient,
    engine: ActiveEngine,
    runtime: OptionalActiveRuntime = None,
    user_id: OptionalCurrentUserId = None,
) -> dict[str, Any]:
    data_only = getattr(alpaca, "broker_name", "alpaca") != "alpaca"
    api_key_id = payload.api_key_id.strip()
    api_secret_key = payload.api_secret_key.strip()
    if not AlpacaService._credentials_valid(api_key_id, api_secret_key):
        raise HTTPException(status_code=422, detail="请填写有效的 Alpaca Paper API Key 和 Secret")

    try:
        await asyncio.to_thread(AlpacaService.validate_credentials, api_key_id, api_secret_key)
    except Exception:
        # Do not return SDK exception text: it can include request details and is
        # not useful enough to justify any chance of exposing credential data.
        raise HTTPException(
            status_code=422, detail="Alpaca Paper 验证失败，请检查 API Key、Secret 和网络"
        ) from None

    try:
        api_key_cipher = encrypt_credential(api_key_id, alpaca.settings)
        api_secret_cipher = encrypt_credential(api_secret_key, alpaca.settings)
    except Exception as exc:
        raise HTTPException(status_code=500, detail="无法安全保存本机 Alpaca 配置") from exc

    def _save_connection_config():
        with _session_local()() as db:
            saved = db.scalar(select(ConnectionConfig).where(ConnectionConfig.user_id == user_id))
            if saved is None:
                saved = ConnectionConfig(
                    user_id=user_id,
                    api_key_cipher=api_key_cipher,
                    api_secret_cipher=api_secret_cipher,
                    data_feed="iex",
                )
                db.add(saved)
            else:
                saved.api_key_cipher = api_key_cipher
                saved.api_secret_cipher = api_secret_cipher
                saved.data_feed = "iex"
            db.commit()
            db.refresh(saved)
            return saved.updated_at

    if data_only:
        if runtime is None or user_id is None:
            raise HTTPException(status_code=500, detail="缺少运行上下文")
        # IBKR executes; these keys only feed bars/quotes, so trading is not paused.
        await asyncio.to_thread(_save_connection_config)
        await rebuild_market_data(runtime, user_id)
        return await asyncio.to_thread(
            lambda: data_keys_client(runtime.alpaca, user_id).connection_config()
        )

    reason = "Alpaca 连接配置已更新，请检查后重新启动引擎"
    alpaca_client: Any = alpaca
    try:
        async with engine.connection_reconfiguration(reason):
            updated_at = await asyncio.to_thread(_save_connection_config)
            await asyncio.to_thread(
                alpaca_client.configure,
                api_key_id,
                api_secret_key,
                feed="iex",
                source="web",
                updated_at=updated_at,
            )
            engine.reset_connection()
    except ConnectionReconfigurationBlockedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return alpaca.connection_config()


@router.delete("/connection/config", response_model=ConnectionConfigRead)
async def delete_connection_config(
    alpaca: AlpacaClient,
    engine: ActiveEngine,
    runtime: ActiveRuntime,
    user_id: CurrentUserId,
) -> dict[str, Any]:
    def _delete_connection_config() -> None:
        with _session_local()() as db:
            saved = db.scalar(select(ConnectionConfig).where(ConnectionConfig.user_id == user_id))
            if saved is not None:
                db.delete(saved)
                db.commit()

    if getattr(alpaca, "broker_name", "alpaca") != "alpaca":
        await asyncio.to_thread(_delete_connection_config)
        await rebuild_market_data(runtime, user_id)
        return await asyncio.to_thread(
            lambda: data_keys_client(runtime.alpaca, user_id).connection_config()
        )
    reason = "已移除网页 Alpaca 配置，请检查后重新启动引擎"
    alpaca_client: Any = alpaca
    try:
        async with engine.connection_reconfiguration(reason):
            await asyncio.to_thread(_delete_connection_config)
            if user_id == 1:
                await asyncio.to_thread(alpaca_client.configure_from_env)
            else:
                await asyncio.to_thread(alpaca_client.clear_configuration)
            engine.reset_connection()
    except ConnectionReconfigurationBlockedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return alpaca.connection_config()


@router.get("/account")
async def account(alpaca: AlpacaClient) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(alpaca.get_account)
    except Exception as exc:
        raise service_error(exc) from exc


@router.get("/positions")
async def positions(alpaca: AlpacaClient) -> list[dict[str, Any]]:
    try:
        return await asyncio.to_thread(alpaca.get_positions)
    except Exception as exc:
        raise service_error(exc) from exc


@router.get("/orders")
async def orders(
    alpaca: AlpacaClient,
    status: Annotated[str, Query(pattern="^(all|open)$")] = "all",
) -> list[dict[str, Any]]:
    try:
        return await asyncio.to_thread(alpaca.get_orders, status)
    except Exception as exc:
        raise service_error(exc) from exc


@router.get("/market/clock")
async def market_clock(alpaca: AlpacaClient) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(alpaca.get_clock)
    except Exception as exc:
        raise service_error(exc) from exc


@router.get("/market/quotes")
async def latest_quotes(
    symbols: str,
    alpaca: AlpacaClient,
) -> dict[str, Any]:
    parsed = [symbol.strip().upper() for symbol in symbols.split(",") if symbol.strip()][:30]
    try:
        return await asyncio.to_thread(alpaca.get_latest_quotes, parsed)
    except Exception as exc:
        raise service_error(exc) from exc


def market_cache_for(request: Request, client: Any) -> MarketCache | None:
    """The shared server cache, when this user's market data comes from Alpaca."""
    cache = getattr(request.app.state, "market_cache", None)
    source = getattr(client, "market_data_source", None) or getattr(client, "broker_name", "alpaca")
    if cache is None or source != "alpaca" or not getattr(client, "configured", False):
        return None
    return cache if cache.available else None


@router.get("/market/bars")
async def market_bars(
    request: Request,
    symbol: str,
    alpaca: AlpacaClient,
    timeframe: str = "15Min",
    limit: Annotated[int, Query(ge=20, le=1000)] = 200,
) -> dict[str, Any]:
    if not alpaca.configured:
        raise HTTPException(status_code=409, detail="券商未配置")
    normalized_symbol = symbol.upper()
    try:
        cache = (
            await asyncio.to_thread(market_cache_for, request, alpaca)
            if timeframe in CACHE_TIMEFRAMES
            else None
        )
        if cache is not None:
            frame = await asyncio.to_thread(cache.bars, normalized_symbol, timeframe, limit)
        else:
            frames = await asyncio.to_thread(
                alpaca.recent_bars, [normalized_symbol], timeframe, limit
            )
            frame = frames.get(normalized_symbol)
        attrs = frame.attrs if frame is not None else {}
        feed = attrs.get("data_feed") or getattr(alpaca, "feed", "")
        fetched_at = attrs.get("fetched_at")
        stale = bool(attrs.get("stale"))
        bars = (
            []
            if frame is None or frame.empty
            else [
                {
                    "timestamp": index.isoformat(),
                    "open": float(row["open"]),
                    "high": float(row["high"]),
                    "low": float(row["low"]),
                    "close": float(row["close"]),
                    "volume": float(row["volume"]),
                }
                for index, row in frame.tail(limit).iterrows()
            ]
        )
        return {
            "symbol": normalized_symbol,
            "timeframe": timeframe,
            "feed": feed,
            "fetched_at": fetched_at,
            "stale": stale,
            "bars": bars,
        }
    except Exception as exc:
        raise service_error(exc) from exc


@router.get("/watchlist")
def get_watchlist(db: DbSession, user_id: CurrentUserId) -> list[str]:
    return list(
        db.scalars(
            select(WatchlistItem.symbol)
            .where(WatchlistItem.user_id == user_id)
            .order_by(WatchlistItem.symbol)
        ).all()
    )


@router.put("/watchlist")
def update_watchlist(
    payload: WatchlistUpdate,
    db: DbSession,
    user_id: CurrentUserId,
) -> list[str]:
    ensure_subscription_limit(db, user_id, watchlist_symbols=payload.symbols)
    group_id = default_group(db, user_id).id
    existing = {
        row.symbol: row
        for row in db.scalars(select(WatchlistItem).where(WatchlistItem.user_id == user_id)).all()
    }
    for symbol, row in existing.items():
        if symbol not in payload.symbols:
            db.delete(row)
    for position, symbol in enumerate(payload.symbols):
        if symbol not in existing:
            db.add(
                WatchlistItem(
                    user_id=user_id, symbol=symbol, group_id=group_id, position=1000 + position
                )
            )
    db.commit()
    return payload.symbols


def default_group(db: Session, user_id: int) -> WatchlistGroup:
    group = db.scalar(
        select(WatchlistGroup)
        .where(WatchlistGroup.user_id == user_id)
        .order_by(WatchlistGroup.position, WatchlistGroup.id)
    )
    if group is None:
        group = WatchlistGroup(user_id=user_id, name="自选", position=0)
        db.add(group)
        db.flush()
    return group


def watchlist_groups_view(db: Session, user_id: int) -> list[dict[str, Any]]:
    fallback = default_group(db, user_id)
    groups = db.scalars(
        select(WatchlistGroup)
        .where(WatchlistGroup.user_id == user_id)
        .order_by(WatchlistGroup.position, WatchlistGroup.id)
    ).all()
    items = db.scalars(
        select(WatchlistItem)
        .where(WatchlistItem.user_id == user_id)
        .order_by(WatchlistItem.position, WatchlistItem.symbol)
    ).all()
    known = {group.id for group in groups}
    for item in items:
        if item.group_id not in known:
            item.group_id = fallback.id
    db.commit()
    return [
        {
            "id": group.id,
            "name": group.name,
            "position": group.position,
            "symbols": [item.symbol for item in items if item.group_id == group.id],
        }
        for group in groups
    ]


def owned_group(db: Session, user_id: int, group_id: int) -> WatchlistGroup:
    group = db.get(WatchlistGroup, group_id)
    if group is None or group.user_id != user_id:
        raise HTTPException(status_code=404, detail="分组不存在")
    return group


def subscribed_symbol_count(
    db: Session,
    user_id: int,
    extra: str | None = None,
    *,
    extra_symbols: Iterable[str] | None = None,
    watchlist_symbols: Iterable[str] | None = None,
    exclude_strategy_id: str | None = None,
) -> int:
    if watchlist_symbols is None:
        symbols = set(
            db.scalars(select(WatchlistItem.symbol).where(WatchlistItem.user_id == user_id)).all()
        )
    else:
        symbols = set(watchlist_symbols)
    strategy_query = select(Strategy).where(
        Strategy.enabled.is_(True), Strategy.owner_user_id == user_id
    )
    if exclude_strategy_id is not None:
        strategy_query = strategy_query.where(Strategy.id != exclude_strategy_id)
    for strategy in db.scalars(strategy_query).all():
        symbols.update(strategy.definition.get("symbols", []))
    if extra:
        symbols.add(extra)
    if extra_symbols:
        symbols.update(extra_symbols)
    return len(symbols)


def ensure_subscription_limit(
    db: Session,
    user_id: int,
    *,
    extra: str | None = None,
    extra_symbols: Iterable[str] | None = None,
    watchlist_symbols: Iterable[str] | None = None,
    exclude_strategy_id: str | None = None,
) -> None:
    if (
        subscribed_symbol_count(
            db,
            user_id,
            extra,
            extra_symbols=extra_symbols,
            watchlist_symbols=watchlist_symbols,
            exclude_strategy_id=exclude_strategy_id,
        )
        > MAX_SUBSCRIBED_SYMBOLS
    ):
        raise HTTPException(
            status_code=409,
            detail=SUBSCRIPTION_LIMIT_DETAIL,
        )


@router.get("/watchlist/groups")
def list_watchlist_groups(db: DbSession, user_id: CurrentUserId) -> list[dict[str, Any]]:
    return watchlist_groups_view(db, user_id)


@router.post("/watchlist/groups")
def create_watchlist_group(
    payload: WatchlistGroupCreate, db: DbSession, user_id: CurrentUserId
) -> list[dict[str, Any]]:
    count = (
        db.scalar(
            select(func.count())
            .select_from(WatchlistGroup)
            .where(WatchlistGroup.user_id == user_id)
        )
        or 0
    )
    if count >= 20:
        raise HTTPException(status_code=409, detail="最多 20 个分组")
    db.add(WatchlistGroup(user_id=user_id, name=payload.name.strip(), position=count))
    db.commit()
    return watchlist_groups_view(db, user_id)


@router.patch("/watchlist/groups/{group_id}")
def update_watchlist_group(
    group_id: int, payload: WatchlistGroupUpdate, db: DbSession, user_id: CurrentUserId
) -> list[dict[str, Any]]:
    group = owned_group(db, user_id, group_id)
    if payload.name is not None:
        group.name = payload.name.strip()
    if payload.position is not None:
        groups = [
            row
            for row in db.scalars(
                select(WatchlistGroup)
                .where(WatchlistGroup.user_id == user_id)
                .order_by(WatchlistGroup.position, WatchlistGroup.id)
            ).all()
            if row.id != group.id
        ]
        groups.insert(min(payload.position, len(groups)), group)
        for position, row in enumerate(groups):
            row.position = position
    db.commit()
    return watchlist_groups_view(db, user_id)


@router.delete("/watchlist/groups/{group_id}")
def delete_watchlist_group(
    group_id: int, db: DbSession, user_id: CurrentUserId
) -> list[dict[str, Any]]:
    group = owned_group(db, user_id, group_id)
    others = db.scalars(
        select(WatchlistGroup)
        .where(WatchlistGroup.user_id == user_id, WatchlistGroup.id != group.id)
        .order_by(WatchlistGroup.position, WatchlistGroup.id)
    ).all()
    if not others:
        raise HTTPException(status_code=409, detail="至少保留一个分组")
    target = others[0]
    offset = len(
        db.scalars(select(WatchlistItem.symbol).where(WatchlistItem.group_id == target.id)).all()
    )
    for index, item in enumerate(
        db.scalars(
            select(WatchlistItem)
            .where(WatchlistItem.user_id == user_id, WatchlistItem.group_id == group.id)
            .order_by(WatchlistItem.position)
        ).all()
    ):
        item.group_id, item.position = target.id, offset + index
    db.delete(group)
    db.commit()
    return watchlist_groups_view(db, user_id)


@router.post("/watchlist/items")
async def add_watchlist_item(
    payload: WatchlistItemCreate, alpaca: AlpacaClient, user_id: CurrentUserId
) -> list[dict[str, Any]]:
    def _validate_target() -> int:
        with _session_local()() as db:
            group = owned_group(db, user_id, payload.group_id)
            if db.get(WatchlistItem, (user_id, payload.symbol)) is not None:
                raise HTTPException(status_code=409, detail=f"{payload.symbol} 已在自选列表中")
            ensure_subscription_limit(db, user_id, extra=payload.symbol)
            return group.id

    group_id = await asyncio.to_thread(_validate_target)
    if alpaca.configured:
        try:
            asset = await asyncio.to_thread(alpaca.get_asset, payload.symbol)
        except Exception as exc:
            raise HTTPException(
                status_code=422, detail=f"无法确认股票代码 {payload.symbol}，请检查拼写或稍后重试"
            ) from exc
        if not asset.get("tradable", True):
            raise HTTPException(status_code=422, detail=f"{payload.symbol} 当前不可交易")

    def _insert_item() -> list[dict[str, Any]]:
        with _session_local()() as db:
            count = len(
                db.scalars(
                    select(WatchlistItem.symbol).where(WatchlistItem.group_id == group_id)
                ).all()
            )
            db.add(
                WatchlistItem(
                    user_id=user_id, symbol=payload.symbol, group_id=group_id, position=count
                )
            )
            db.commit()
            return watchlist_groups_view(db, user_id)

    return await asyncio.to_thread(_insert_item)


@router.patch("/watchlist/items/{symbol}")
def update_watchlist_item(
    symbol: str, payload: WatchlistItemUpdate, db: DbSession, user_id: CurrentUserId
) -> list[dict[str, Any]]:
    item = db.get(WatchlistItem, (user_id, symbol.upper()))
    if item is None:
        raise HTTPException(status_code=404, detail="该股票不在自选列表中")
    group_id = payload.group_id if payload.group_id is not None else item.group_id
    if group_id is None:
        raise HTTPException(status_code=404, detail="自选分组不存在")
    target = owned_group(db, user_id, group_id)
    rows = [
        row
        for row in db.scalars(
            select(WatchlistItem)
            .where(WatchlistItem.user_id == user_id, WatchlistItem.group_id == target.id)
            .order_by(WatchlistItem.position, WatchlistItem.symbol)
        ).all()
        if row.symbol != item.symbol
    ]
    rows.insert(len(rows) if payload.position is None else min(payload.position, len(rows)), item)
    item.group_id = target.id
    for position, row in enumerate(rows):
        row.position = position
    db.commit()
    return watchlist_groups_view(db, user_id)


@router.delete("/watchlist/items/{symbol}")
def delete_watchlist_item(
    symbol: str, db: DbSession, user_id: CurrentUserId
) -> list[dict[str, Any]]:
    item = db.get(WatchlistItem, (user_id, symbol.upper()))
    if item is not None:
        db.delete(item)
        db.commit()
    return watchlist_groups_view(db, user_id)


@router.get("/market/watch-quotes")
async def get_market_quotes(
    request: Request,
    alpaca: AlpacaClient,
    symbols: Annotated[str, Query(max_length=600)] = "",
) -> dict[str, Any]:
    requested = [item.strip().upper() for item in symbols.split(",") if item.strip()][:40]
    if any(not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", item) for item in requested):
        raise HTTPException(status_code=422, detail="股票代码格式不正确")
    if not alpaca.configured:
        return {"as_of": datetime.now(UTC), "errors": ["券商未配置"], "quotes": []}
    cache = await asyncio.to_thread(market_cache_for, request, alpaca)
    if cache is not None:
        return await asyncio.to_thread(cache.quotes, requested)
    return await asyncio.to_thread(market_quotes, alpaca, requested)


ASSET_METADATA_TTL_SECONDS = 24 * 60 * 60.0
ASSET_METADATA_MAX_ENTRIES = 2000


class AssetMetadataCache:
    """Thread-safe in-memory TTL cache for static broker asset metadata."""

    def __init__(
        self,
        ttl_seconds: float = ASSET_METADATA_TTL_SECONDS,
        max_entries: int = ASSET_METADATA_MAX_ENTRIES,
        monotonic: Any = time.monotonic,
    ) -> None:
        self._ttl = ttl_seconds
        self._max_entries = max_entries
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._entries: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}

    def get(self, source: str, symbol: str) -> dict[str, Any] | None:
        key = (source, symbol)
        now = self._monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            expires_at, data = entry
            if now >= expires_at:
                self._entries.pop(key, None)
                return None
            return dict(data)

    def set(self, source: str, symbol: str, data: dict[str, Any]) -> None:
        key = (source, symbol)
        now = self._monotonic()
        with self._lock:
            if len(self._entries) >= self._max_entries and key not in self._entries:
                expired = [k for k, (exp, _) in self._entries.items() if now >= exp]
                for k in expired:
                    self._entries.pop(k, None)
                if len(self._entries) >= self._max_entries:
                    oldest = min(self._entries.items(), key=lambda item: item[1][0])[0]
                    self._entries.pop(oldest, None)
            self._entries[key] = (now + self._ttl, dict(data))


def _asset_metadata_cache_for(request: Request) -> AssetMetadataCache:
    cache = getattr(request.app.state, "asset_metadata_cache", None)
    if cache is None:
        cache = AssetMetadataCache()
        request.app.state.asset_metadata_cache = cache
    return cache


def _asset_broker_source(client: Any) -> str:
    return str(
        getattr(client, "market_data_source", None)
        or getattr(client, "broker_name", None)
        or "alpaca"
    )


@router.get("/market/detail")
async def get_market_detail(request: Request, symbol: str, alpaca: AlpacaClient) -> dict[str, Any]:
    symbol = symbol.strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", symbol):
        raise HTTPException(status_code=422, detail="股票代码格式不正确")
    if not alpaca.configured:
        raise HTTPException(status_code=409, detail="券商未配置")
    cache = await asyncio.to_thread(market_cache_for, request, alpaca)
    reader = cache.quotes if cache is not None else (lambda items: market_quotes(alpaca, items))
    quote = (await asyncio.to_thread(reader, [symbol]))["quotes"][0]
    asset_cache = _asset_metadata_cache_for(request)
    broker_source = _asset_broker_source(alpaca)
    asset = asset_cache.get(broker_source, symbol)
    if asset is None:
        try:
            fetched = await asyncio.to_thread(alpaca.get_asset, symbol)
            asset = fetched if isinstance(fetched, dict) else {}
            if asset:
                asset_cache.set(broker_source, symbol, asset)
        except Exception:
            asset = {}
    return {
        **quote,
        "name": asset.get("name"),
        "exchange": str(asset.get("exchange") or "").split(".")[-1] or None,
        "asset_class": str(asset.get("class") or asset.get("asset_class") or "").split(".")[-1]
        or None,
        "fractionable": asset.get("fractionable"),
        "shortable": asset.get("shortable"),
    }


@router.get("/strategies", response_model=list[StrategyRead])
def list_strategies(db: DbSession, user_id: CurrentUserId) -> list[Strategy]:
    return list(
        db.scalars(
            select(Strategy)
            .where((Strategy.is_template.is_(True)) | (Strategy.owner_user_id == user_id))
            .order_by(Strategy.is_template.desc(), Strategy.updated_at.desc())
        ).all()
    )


@router.get("/strategies/{strategy_id}", response_model=StrategyRead)
def get_strategy(
    strategy_id: str,
    db: DbSession,
    user_id: CurrentUserId,
) -> Strategy:
    strategy = db.scalar(
        select(Strategy).where(
            Strategy.id == strategy_id,
            (Strategy.is_template.is_(True)) | (Strategy.owner_user_id == user_id),
        )
    )
    if strategy is None:
        raise HTTPException(status_code=404, detail="策略不存在")
    return strategy


@router.post("/strategies/validate")
def validate_strategy(definition: RuleDefinition) -> dict[str, Any]:
    return {"valid": True, "definition": definition.model_dump(mode="json")}


@router.post("/strategies", response_model=StrategyRead, status_code=201)
def create_strategy(
    payload: StrategyCreate,
    db: DbSession,
    user_id: CurrentUserId,
) -> Strategy:
    definition = payload.definition.model_dump(mode="json")
    strategy = Strategy(
        owner_user_id=user_id,
        name=payload.definition.name,
        description=payload.definition.description,
        definition=definition,
        is_template=False,
        enabled=False,
        version=1,
    )
    db.add(strategy)
    db.flush()
    db.add(StrategyVersion(strategy_id=strategy.id, version=1, definition=definition))
    db.commit()
    db.refresh(strategy)
    return strategy


@router.put("/strategies/{strategy_id}", response_model=StrategyRead)
def update_strategy(
    strategy_id: str,
    payload: StrategyCreate,
    db: DbSession,
    user_id: CurrentUserId,
) -> Strategy:
    strategy = db.scalar(
        select(Strategy).where(Strategy.id == strategy_id, Strategy.owner_user_id == user_id)
    )
    if strategy is None:
        raise HTTPException(status_code=404, detail="策略不存在")
    if strategy.is_template:
        raise HTTPException(status_code=409, detail="模板不可直接修改，请先复制")
    ensure_strategy_definition_is_mutable(db, user_id, strategy_id)
    definition = payload.definition.model_dump(mode="json")
    if strategy.enabled:
        ensure_subscription_limit(
            db,
            user_id,
            extra_symbols=definition["symbols"],
            exclude_strategy_id=strategy.id,
        )
    strategy.version += 1
    strategy.name = payload.definition.name
    strategy.description = payload.definition.description
    strategy.definition = definition
    strategy.updated_at = utcnow()
    db.add(
        StrategyVersion(strategy_id=strategy.id, version=strategy.version, definition=definition)
    )
    db.commit()
    db.refresh(strategy)
    return strategy


@router.post("/strategies/{strategy_id}/clone", response_model=StrategyRead, status_code=201)
def clone_strategy(
    strategy_id: str,
    db: DbSession,
    user_id: CurrentUserId,
) -> Strategy:
    source = db.scalar(
        select(Strategy).where(
            Strategy.id == strategy_id,
            (Strategy.is_template.is_(True)) | (Strategy.owner_user_id == user_id),
        )
    )
    if source is None:
        raise HTTPException(status_code=404, detail="策略不存在")
    definition = deepcopy(source.definition)
    definition["name"] = f"{source.name} - 副本"
    clone = Strategy(
        owner_user_id=user_id,
        name=definition["name"],
        description=source.description,
        definition=definition,
        is_template=False,
        enabled=False,
        version=1,
    )
    db.add(clone)
    db.flush()
    db.add(StrategyVersion(strategy_id=clone.id, version=1, definition=definition))
    db.commit()
    db.refresh(clone)
    return clone


@router.delete("/strategies/{strategy_id}", status_code=204)
def delete_strategy(
    strategy_id: str,
    db: DbSession,
    user_id: CurrentUserId,
) -> None:
    strategy = db.scalar(
        select(Strategy).where(Strategy.id == strategy_id, Strategy.owner_user_id == user_id)
    )
    if strategy is None:
        raise HTTPException(status_code=404, detail="策略不存在")
    if strategy.is_template:
        raise HTTPException(status_code=409, detail="内置模板不能删除")
    ensure_strategy_definition_is_mutable(db, user_id, strategy_id)
    db.add(
        EventLog(
            user_id=user_id,
            level="warning",
            category="strategy",
            message=f"策略已删除：{strategy.name}（{'、'.join((strategy.definition or {}).get('symbols', []))}）",
            details={
                "strategy_id": strategy.id,
                "enabled": strategy.enabled,
                "version": strategy.version,
            },
        )
    )
    db.delete(strategy)
    db.commit()


@router.post("/strategies/{strategy_id}/enable", response_model=StrategyRead)
def enable_strategy(
    strategy_id: str,
    db: DbSession,
    alpaca: AlpacaClient,
    user_id: CurrentUserId,
) -> Strategy:
    strategy = db.scalar(
        select(Strategy).where(Strategy.id == strategy_id, Strategy.owner_user_id == user_id)
    )
    if strategy is None:
        raise HTTPException(status_code=404, detail="策略不存在")
    if strategy.is_template:
        raise HTTPException(status_code=409, detail="请复制模板后再启用")
    if not alpaca.configured:
        raise HTTPException(status_code=503, detail="请先配置当前券商账户")
    definition = RuleDefinition.model_validate(strategy.definition)
    if definition.order.trailing_stop and not getattr(alpaca, "supports_trailing_stop", True):
        raise HTTPException(
            status_code=422, detail="当前券商接入尚不支持移动止损，请改用规则离场或Bracket"
        )
    if definition.paper_validation and not getattr(alpaca, "paper", True):
        raise HTTPException(status_code=422, detail="Paper验证策略不能在真实账户启用")
    if definition.is_short and not getattr(alpaca, "supports_short", False):
        raise HTTPException(
            status_code=422, detail="当前券商接入不支持做空，请切换到 Alpaca 后再启用"
        )
    if definition.is_option and not getattr(alpaca, "supports_options", False):
        raise HTTPException(
            status_code=422, detail="当前券商接入不支持期权，请切换到 Alpaca 后再启用"
        )
    ensure_subscription_limit(
        db,
        user_id,
        extra_symbols=strategy.definition["symbols"],
    )
    strategy.enabled = True
    db.commit()
    db.refresh(strategy)
    return strategy


@router.post("/strategies/{strategy_id}/disable", response_model=StrategyRead)
async def disable_strategy(
    strategy_id: str,
    engine: ActiveEngine,
    user_id: CurrentUserId,
) -> StrategyRead:
    try:
        await engine.disable_strategy(strategy_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="策略不存在") from exc
    except StrategyExecutionActiveError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    def _read_strategy() -> StrategyRead:
        with _session_local()() as db:
            strategy = db.scalar(
                select(Strategy).where(
                    Strategy.id == strategy_id, Strategy.owner_user_id == user_id
                )
            )
            if strategy is None:  # pragma: no cover - protected by the engine gate
                raise HTTPException(status_code=404, detail="策略不存在")
            return StrategyRead.model_validate(strategy)

    return await asyncio.to_thread(_read_strategy)


@router.get("/strategies/{strategy_id}/versions", response_model=list[StrategyVersionRead])
def strategy_versions(
    strategy_id: str,
    db: DbSession,
    user_id: CurrentUserId,
) -> list[StrategyVersion]:
    strategy = db.scalar(
        select(Strategy.id).where(
            Strategy.id == strategy_id,
            (Strategy.is_template.is_(True)) | (Strategy.owner_user_id == user_id),
        )
    )
    if strategy is None:
        raise HTTPException(status_code=404, detail="策略不存在")
    return list(
        db.scalars(
            select(StrategyVersion)
            .where(StrategyVersion.strategy_id == strategy_id)
            .order_by(StrategyVersion.version.desc())
        ).all()
    )


@router.post("/strategies/{strategy_id}/restore/{version}", response_model=StrategyRead)
def restore_strategy(
    strategy_id: str,
    version: int,
    db: DbSession,
    user_id: CurrentUserId,
) -> Strategy:
    strategy = db.scalar(
        select(Strategy).where(Strategy.id == strategy_id, Strategy.owner_user_id == user_id)
    )
    saved = db.scalar(
        select(StrategyVersion).where(
            StrategyVersion.strategy_id == strategy_id,
            StrategyVersion.version == version,
        )
    )
    if strategy is None or saved is None:
        raise HTTPException(status_code=404, detail="策略版本不存在")
    if strategy.is_template:
        raise HTTPException(status_code=409, detail="模板不能恢复版本")
    ensure_strategy_definition_is_mutable(db, user_id, strategy_id)
    definition = RuleDefinition.model_validate(saved.definition).model_dump(mode="json")
    if strategy.enabled:
        ensure_subscription_limit(
            db,
            user_id,
            extra_symbols=definition["symbols"],
            exclude_strategy_id=strategy.id,
        )
    strategy.version += 1
    strategy.definition = definition
    strategy.name = definition["name"]
    strategy.description = definition["description"]
    db.add(
        StrategyVersion(strategy_id=strategy.id, version=strategy.version, definition=definition)
    )
    db.commit()
    db.refresh(strategy)
    return strategy


@router.get("/backtests", response_model=list[BacktestSummaryRead])
def list_backtests(db: DbSession, user_id: CurrentUserId) -> list[BacktestRun]:
    return list(
        db.scalars(
            select(BacktestRun)
            .where(BacktestRun.user_id == user_id)
            .options(
                defer(BacktestRun.equity_curve),
                defer(BacktestRun.benchmark_curve),
                defer(BacktestRun.trades),
                defer(BacktestRun.decisions),
            )
            .order_by(BacktestRun.created_at.desc())
            .limit(50)
        ).all()
    )


async def execute_draft_backtest_job(
    user_id: int,
    draft_id: str,
    definition_data: dict[str, Any],
    payload_data: dict[str, Any],
    frozen_risk: dict[str, Any],
    alpaca: BrokerService,
) -> None:
    async with backtest_semaphore:
        if not draft_backtest_store.mark_running(user_id, draft_id):
            return
        await websocket_manager.broadcast(
            user_id, "draft_backtest", {"id": draft_id, "status": "running"}
        )

        definition = RuleDefinition.model_validate(definition_data)
        payload = DraftBacktestRequest.model_validate(
            {**payload_data, "definition": definition_data}
        )

        def execute():
            requested = list(dict.fromkeys([*definition.symbols, payload.benchmark]))
            history_bars = max(definition.warmup_bars, required_history(definition))
            history_start = payload.start - timedelta(
                days=AlpacaService._recent_window_days(definition.timeframe, history_bars)
            )
            feed_kwargs = (
                {"feed": payload.data_feed}
                if hasattr(getattr(alpaca, "data", alpaca), "_sip_history_available")
                else {}
            )
            frames = alpaca.get_bars(
                requested,
                definition.timeframe,
                history_start,
                payload.end,
                use_cache=True,
                **feed_kwargs,
            )
            for symbol in requested:
                if symbol not in frames or frames[symbol].empty:
                    raise ValueError(f"{symbol} 缺少回测行情，无法生成可信结果")
            warnings = [
                f"{symbol} 在区间开始时预热不足（需要 {history_bars} 根）；数据满足前不会生成信号"
                for symbol in definition.symbols
                if frames[symbol].index.searchsorted(pd.Timestamp(payload.start), side="right")
                < history_bars
            ]
            if definition.is_option:
                history = RecordingOptionHistory(alpaca, definition.timeframe)
                result = run_option_backtest(
                    definition,
                    {symbol: frames.get(symbol, pd.DataFrame()) for symbol in definition.symbols},
                    history,
                    initial_cash=payload.initial_cash,
                    slippage_bps=payload.slippage_bps,
                    commission=payload.commission,
                    benchmark=frames[payload.benchmark].loc[
                        frames[payload.benchmark].index >= payload.start
                    ],
                    start=payload.start,
                    end=payload.end,
                    risk_settings=frozen_risk,
                )
                return (
                    result.metrics,
                    result.equity_curve,
                    result.benchmark_curve,
                    len(result.trades),
                    warnings,
                )
            fractionable = bool(getattr(alpaca, "supports_fractional", True))

            def fetch_minutes_batch(symbols, start, end):
                return alpaca.get_bars(
                    symbols,
                    "1Min",
                    start.to_pydatetime(),
                    end.to_pydatetime(),
                    use_cache=False,
                    **feed_kwargs,
                )

            symbol_frames = {
                symbol: frames.get(symbol, pd.DataFrame()) for symbol in definition.symbols
            }
            result, _minute_frames, _fill_model = run_stock_backtest(
                definition,
                symbol_frames,
                fetch_minutes_batch=fetch_minutes_batch,
                initial_cash=payload.initial_cash,
                slippage_bps=payload.slippage_bps,
                commission=payload.commission,
                benchmark=frames[payload.benchmark].loc[
                    frames[payload.benchmark].index >= payload.start
                ],
                start=payload.start,
                risk_settings=frozen_risk,
                fractionable=fractionable,
            )
            return (
                result.metrics,
                result.equity_curve,
                result.benchmark_curve,
                len(result.trades),
                warnings,
            )

        try:
            metrics, equity, benchmark, trade_count, warnings = await asyncio.to_thread(execute)
            draft_backtest_store.mark_completed(
                user_id,
                draft_id,
                metrics=metrics,
                equity_curve=equity,
                benchmark_curve=benchmark,
                trade_count=trade_count,
                warnings=warnings,
            )
            await websocket_manager.broadcast(
                user_id, "draft_backtest", {"id": draft_id, "status": "completed"}
            )
        except Exception as exc:
            draft_backtest_store.mark_failed(user_id, draft_id, str(exc))
            await websocket_manager.broadcast(
                user_id, "draft_backtest", {"id": draft_id, "status": "failed"}
            )


@router.post("/backtests/draft", response_model=DraftBacktestRead, status_code=202)
def create_draft_backtest(
    payload: DraftBacktestRequest,
    background_tasks: BackgroundTasks,
    db: DbSession,
    alpaca: AlpacaClient,
    user_id: CurrentUserId,
) -> dict[str, Any]:
    if not alpaca.configured:
        exc = BrokerNotConfiguredError(
            "回测需要配置当前券商账户以获取历史行情，请先在设置页完成配置"
        )
        raise HTTPException(status_code=400, detail=exc.user_message) from exc
    definition = payload.definition
    max_days = {
        "5Min": 730,
        "15Min": 1825,
        "30Min": 3650,
        "1Hour": 5475,
        "1Day": 10950,
    }[definition.timeframe]
    if (payload.end - payload.start).days > max_days:
        raise HTTPException(
            status_code=422,
            detail=f"{definition.timeframe} 回测区间最多支持 {max_days} 天，请缩短日期范围",
        )
    if definition.is_option:
        start_utc = payload.start if payload.start.tzinfo else payload.start.replace(tzinfo=UTC)
        if start_utc < OPTION_DATA_START.to_pydatetime():
            raise HTTPException(
                status_code=422,
                detail="期权历史数据从 2024 年 2 月开始，请把回测开始日期设在 2024-02-01 之后",
            )
        if not getattr(alpaca, "supports_options", False) or not hasattr(
            alpaca, "get_option_contracts"
        ):
            raise HTTPException(
                status_code=409,
                detail="期权回测需要 Alpaca 账户（当前券商接入不提供期权数据）",
            )
    risk = db.scalar(select(RiskSettings).where(RiskSettings.user_id == user_id))
    frozen_risk = TradingEngine._risk_settings_snapshot(risk) if risk is not None else {}
    parameters = {
        "start": payload.start.isoformat(),
        "end": payload.end.isoformat(),
        "initial_cash": payload.initial_cash,
        "slippage_bps": payload.slippage_bps,
        "commission": payload.commission,
        "benchmark": payload.benchmark,
        "data_feed": payload.data_feed,
        "symbols": definition.symbols,
        "timeframe": definition.timeframe,
    }
    try:
        job = draft_backtest_store.create_job(user_id, parameters)
    except DraftBacktestConcurrencyError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    db.close()
    background_tasks.add_task(
        execute_draft_backtest_job,
        user_id,
        job["id"],
        definition.model_dump(mode="json"),
        {
            "start": payload.start.isoformat(),
            "end": payload.end.isoformat(),
            "initial_cash": payload.initial_cash,
            "slippage_bps": payload.slippage_bps,
            "commission": payload.commission,
            "benchmark": payload.benchmark,
            "data_feed": payload.data_feed,
        },
        frozen_risk,
        alpaca,
    )
    return job


@router.get("/backtests/draft/{draft_id}", response_model=DraftBacktestRead)
def get_draft_backtest(
    draft_id: str,
    user_id: CurrentUserId,
) -> dict[str, Any]:
    job = draft_backtest_store.get_job(user_id, draft_id)
    if job is None:
        raise HTTPException(status_code=404, detail="草稿回测不存在或已过期")
    return job


@router.get("/backtests/{run_id}", response_model=BacktestRead)
def get_backtest(
    run_id: str,
    db: DbSession,
    user_id: CurrentUserId,
) -> BacktestRun:
    run = db.scalar(
        select(BacktestRun).where(BacktestRun.id == run_id, BacktestRun.user_id == user_id)
    )
    if run is None:
        raise HTTPException(status_code=404, detail="回测记录不存在")
    return run


async def execute_backtest_job(
    user_id: int,
    run_id: str,
    definition_data: dict[str, Any],
    payload_data: dict[str, Any],
    alpaca: BrokerService,
) -> None:
    async with backtest_semaphore:

        def _mark_running() -> tuple[dict[str, Any], dict[str, Any]] | None:
            with _session_local()() as db:
                run = db.scalar(
                    select(BacktestRun).where(
                        BacktestRun.id == run_id, BacktestRun.user_id == user_id
                    )
                )
                if run is None:
                    return None
                run.status = "running"
                frozen_parameters = deepcopy(run.parameters)
                frozen_risk = frozen_parameters.get("risk_settings", {})
                db.commit()
                return frozen_parameters, frozen_risk

        started = await asyncio.to_thread(_mark_running)
        if started is None:
            return
        frozen_parameters, frozen_risk = started
        await websocket_manager.broadcast(user_id, "backtest", {"id": run_id, "status": "running"})

        definition = RuleDefinition.model_validate(definition_data)
        payload = BacktestRequest.model_validate(payload_data)

        def execute():
            requested = list(dict.fromkeys([*definition.symbols, payload.benchmark]))
            history_bars = max(definition.warmup_bars, required_history(definition))
            history_start = payload.start - timedelta(
                days=AlpacaService._recent_window_days(definition.timeframe, history_bars)
            )
            feed_kwargs = (
                {"feed": payload.data_feed}
                if hasattr(getattr(alpaca, "data", alpaca), "_sip_history_available")
                else {}
            )
            frames = alpaca.get_bars(
                requested,
                definition.timeframe,
                history_start,
                payload.end,
                use_cache=True,
                **feed_kwargs,
            )
            for symbol in requested:
                if symbol not in frames or frames[symbol].empty:
                    raise ValueError(f"{symbol} 缺少回测行情，无法生成可信结果")
            warnings = [
                f"{symbol} 在区间开始时预热不足（需要 {history_bars} 根）；数据满足前不会生成信号"
                for symbol in definition.symbols
                if frames[symbol].index.searchsorted(pd.Timestamp(payload.start), side="right")
                < history_bars
            ]
            if definition.is_option:
                history = RecordingOptionHistory(alpaca, definition.timeframe)
                result = run_option_backtest(
                    definition,
                    {symbol: frames.get(symbol, pd.DataFrame()) for symbol in definition.symbols},
                    history,
                    initial_cash=payload.initial_cash,
                    slippage_bps=payload.slippage_bps,
                    commission=payload.commission,
                    benchmark=frames[payload.benchmark].loc[
                        frames[payload.benchmark].index >= payload.start
                    ],
                    start=payload.start,
                    end=payload.end,
                    risk_settings=frozen_risk,
                )
                artifact, metadata = pack_experiment(
                    definition_data,
                    payload_data,
                    {**frames, **history.frames},
                    frozen_risk,
                    data_feed=frames[requested[0]].attrs.get("data_feed")
                    or getattr(alpaca, "feed", "iex"),
                    adjustment=getattr(alpaca, "history_adjustment", "all"),
                    option_chains=history.chains,
                )
                if result.metrics.get("skipped_option_entries"):
                    warnings.append(
                        "期权入场未执行。"
                        + "，".join(
                            f"{reason} {count} 次"
                            for reason, count in result.metrics["skipped_option_entries"].items()
                        )
                    )
                warnings.append(
                    "期权价格来自 Alpaca 免费 indicative 数据（非交易所实际报价），成交为估算；"
                    "历史数据从 2024 年 2 月开始，历史持仓量不可用，合约只按到期日和行权价规则选择。"
                )
                metadata["warnings"] = warnings
                return (
                    result.metrics,
                    result.equity_curve,
                    result.benchmark_curve,
                    result.trades,
                    artifact,
                    metadata,
                )
            fractionable = bool(getattr(alpaca, "supports_fractional", True))
            run_kwargs = dict(
                initial_cash=payload.initial_cash,
                slippage_bps=payload.slippage_bps,
                commission=payload.commission,
                benchmark=frames[payload.benchmark].loc[
                    frames[payload.benchmark].index >= payload.start
                ],
                start=payload.start,
                risk_settings=frozen_risk,
                fractionable=fractionable,
            )

            def fetch_minutes_batch(symbols, start, end):
                return alpaca.get_bars(
                    symbols,
                    "1Min",
                    start.to_pydatetime(),
                    end.to_pydatetime(),
                    use_cache=False,
                    **feed_kwargs,
                )

            symbol_frames = {
                symbol: frames.get(symbol, pd.DataFrame()) for symbol in definition.symbols
            }
            result, minute_frames, fill_model = run_stock_backtest(
                definition,
                symbol_frames,
                fetch_minutes_batch=fetch_minutes_batch,
                **run_kwargs,
            )
            feed_by_symbol = {
                symbol: frames[symbol].attrs.get("data_feed") or getattr(alpaca, "feed", "iex")
                for symbol in requested
            }
            fallbacks = sorted(
                symbol for symbol, feed in feed_by_symbol.items() if feed != payload.data_feed
            )
            if fallbacks:
                warnings.append(
                    f"{'、'.join(fallbacks)} 请求 {payload.data_feed.upper()} 行情但实际使用 "
                    f"{feed_by_symbol[fallbacks[0]].upper()}（订阅不含该行情源时自动回退）"
                )
            comparison = None
            if fill_model["ambiguous_bars"] > fill_model["resolved_bars"]:
                warnings.append(
                    f"{fill_model['ambiguous_bars'] - fill_model['resolved_bars']} 根K线内止损/止盈顺序无法确定，"
                    "结果按保守顺序计算，另列乐观情景供对比"
                )
            if payload.compare_feed and feed_kwargs:
                other = "iex" if payload.data_feed == "sip" else "sip"
                other_frames = alpaca.get_bars(
                    requested,
                    definition.timeframe,
                    history_start,
                    payload.end,
                    use_cache=True,
                    feed=other,
                )
                if any(
                    symbol not in other_frames or other_frames[symbol].empty for symbol in requested
                ):
                    raise ValueError("对照行情缺少标的或基准，不能生成可信对照")

                def other_minutes_batch(symbols, start, end):
                    return alpaca.get_bars(
                        symbols,
                        "1Min",
                        start.to_pydatetime(),
                        end.to_pydatetime(),
                        use_cache=False,
                        feed=other,
                    )

                other_kwargs = {
                    **run_kwargs,
                    "benchmark": other_frames[payload.benchmark].loc[
                        other_frames[payload.benchmark].index >= payload.start
                    ],
                }
                other_result, other_minutes_data, other_model = run_stock_backtest(
                    definition,
                    {symbol: other_frames[symbol] for symbol in definition.symbols},
                    fetch_minutes_batch=other_minutes_batch,
                    **other_kwargs,
                )
                other_feeds = {
                    symbol: other_frames[symbol].attrs.get("data_feed") or "unknown"
                    for symbol in requested
                }
                comparison, _ = pack_experiment(
                    definition_data,
                    {**payload_data, "data_feed": other, "compare_feed": False},
                    other_frames,
                    frozen_risk,
                    data_feed=other_feeds[requested[0]],
                    adjustment=getattr(alpaca, "history_adjustment", "all"),
                    minute_frames=other_minutes_data,
                    fill_model=other_model,
                    feed_by_symbol=other_feeds,
                )
                result.metrics["feed_comparison"] = compare_feeds(
                    payload.data_feed,
                    {symbol: feed_by_symbol[symbol] for symbol in definition.symbols},
                    result,
                    other,
                    {symbol: other_feeds[symbol] for symbol in definition.symbols},
                    other_result,
                )
            elif payload.compare_feed:
                warnings.append("该行情接入无法执行 SIP / IEX 双源对照")
            artifact, metadata = pack_experiment(
                definition_data,
                payload_data,
                frames,
                frozen_risk,
                data_feed=feed_by_symbol[requested[0]],
                adjustment=getattr(alpaca, "history_adjustment", "all"),
                minute_frames=minute_frames,
                fill_model=fill_model,
                feed_by_symbol=feed_by_symbol,
                comparison=comparison,
            )
            metadata["warnings"] = warnings
            metadata["requested_feed"] = payload.data_feed
            return (
                result.metrics,
                result.equity_curve,
                result.benchmark_curve,
                result.trades,
                artifact,
                {**metadata, "decisions": result.decisions},
            )

        try:
            metrics, equity, benchmark, trades, artifact, metadata = await asyncio.to_thread(
                execute
            )

            def _save_completed() -> bool:
                with _session_local()() as db:
                    run = db.scalar(
                        select(BacktestRun).where(
                            BacktestRun.id == run_id, BacktestRun.user_id == user_id
                        )
                    )
                    if run is None:
                        return False
                    run.status = "completed"
                    run.decisions = metadata.pop("decisions", None) or []
                    run.parameters = {
                        **frozen_parameters,
                        **metadata,
                        "strategy_definition": definition_data,
                    }
                    db.add(BacktestArtifact(run_id=run.id, content=artifact))
                    run.metrics = metrics
                    run.equity_curve = equity
                    run.benchmark_curve = benchmark
                    run.trades = trades
                    run.error = None
                    run.completed_at = utcnow()
                    db.commit()
                    return True

            if not await asyncio.to_thread(_save_completed):
                return
            await websocket_manager.broadcast(
                user_id, "backtest", {"id": run_id, "status": "completed"}
            )
        except Exception as exc:
            error_message = str(exc)

            def _save_failed() -> bool:
                with _session_local()() as db:
                    run = db.scalar(
                        select(BacktestRun).where(
                            BacktestRun.id == run_id, BacktestRun.user_id == user_id
                        )
                    )
                    if run is None:
                        return False
                    run.status = "failed"
                    run.error = error_message
                    run.completed_at = utcnow()
                    db.commit()
                    return True

            if not await asyncio.to_thread(_save_failed):
                return
            await websocket_manager.broadcast(
                user_id,
                "backtest",
                {"id": run_id, "status": "failed"},
            )


@router.post("/backtests", response_model=BacktestSummaryRead, status_code=202)
def create_backtest(
    payload: BacktestRequest,
    background_tasks: BackgroundTasks,
    db: DbSession,
    alpaca: AlpacaClient,
    user_id: CurrentUserId,
) -> BacktestRun:
    strategy = db.scalar(
        select(Strategy).where(
            Strategy.id == payload.strategy_id,
            (Strategy.is_template.is_(True)) | (Strategy.owner_user_id == user_id),
        )
    )
    if strategy is None:
        raise HTTPException(status_code=404, detail="策略不存在")
    if not alpaca.configured:
        exc = BrokerNotConfiguredError(
            "回测需要配置当前券商账户以获取历史行情，请先在设置页完成配置"
        )
        raise HTTPException(status_code=400, detail=exc.user_message) from exc
    definition_data = deepcopy(strategy.definition)
    if payload.symbols:
        definition_data["symbols"] = payload.symbols
    definition = RuleDefinition.model_validate(definition_data)
    max_days = {
        "5Min": 730,
        "15Min": 1825,
        "30Min": 3650,
        "1Hour": 5475,
        "1Day": 10950,
    }[definition.timeframe]
    if (payload.end - payload.start).days > max_days:
        raise HTTPException(
            status_code=422,
            detail=f"{definition.timeframe} 回测区间最多支持 {max_days} 天，请缩短日期范围",
        )
    if definition.is_option:
        start_utc = payload.start if payload.start.tzinfo else payload.start.replace(tzinfo=UTC)
        if start_utc < OPTION_DATA_START.to_pydatetime():
            raise HTTPException(
                status_code=422,
                detail="期权历史数据从 2024 年 2 月开始，请把回测开始日期设在 2024-02-01 之后",
            )
        if not getattr(alpaca, "supports_options", False) or not hasattr(
            alpaca, "get_option_contracts"
        ):
            raise HTTPException(
                status_code=409, detail="期权回测需要 Alpaca 账户（当前券商接入不提供期权数据）"
            )
    parameters = payload.model_dump(mode="json")
    parameters["symbols"] = definition.symbols
    parameters["strategy_definition"] = definition.model_dump(mode="json")
    parameters["strategy_version"] = strategy.version
    risk = db.scalar(select(RiskSettings).where(RiskSettings.user_id == user_id))
    parameters["risk_settings"] = (
        TradingEngine._risk_settings_snapshot(risk) if risk is not None else {}
    )
    run = BacktestRun(
        user_id=user_id, strategy_id=strategy.id, status="queued", parameters=parameters
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    # Request dependency cleanup happens after BackgroundTasks finish. Queued
    # jobs must not retain these connections while waiting for worker capacity.
    db.close()
    background_tasks.add_task(
        execute_backtest_job,
        user_id,
        run.id,
        definition.model_dump(mode="json"),
        payload.model_dump(mode="json"),
        alpaca,
    )
    return run


@router.get("/backtests/{run_id}/paper-comparison")
def backtest_paper_comparison(
    run_id: str,
    db: DbSession,
    user_id: CurrentUserId,
) -> dict[str, Any]:
    """Match a completed backtest's signals with the same strategy's Paper execution."""
    run = db.scalar(
        select(BacktestRun).where(BacktestRun.id == run_id, BacktestRun.user_id == user_id)
    )
    if run is None:
        raise HTTPException(status_code=404, detail="回测记录不存在")
    if run.status != "completed":
        raise HTTPException(status_code=409, detail="回测尚未完成")
    if not run.decisions and not (run.parameters or {}).get("fill_model"):
        raise HTTPException(
            status_code=409, detail="此回测没有逐笔决策记录（旧版本回测），请重新运行"
        )
    params = run.parameters or {}
    start = datetime.fromisoformat(str(params["start"]))
    end = datetime.fromisoformat(str(params["end"]))
    if start.tzinfo is None:
        start = start.replace(tzinfo=UTC)
    if end.tzinfo is None:
        end = end.replace(tzinfo=UTC)
    symbols = set(params.get("symbols") or [])
    signals = db.scalars(
        select(Signal)
        .where(
            Signal.user_id == user_id,
            Signal.strategy_id == run.strategy_id,
            Signal.bar_timestamp >= start,
            Signal.bar_timestamp <= end,
        )
        .order_by(Signal.bar_timestamp)
    ).all()
    orders = (
        db.scalars(
            select(OrderRecord).where(
                OrderRecord.user_id == user_id,
                OrderRecord.signal_id.in_([row.id for row in signals]),
            )
        ).all()
        if signals
        else []
    )
    primary: dict[str, OrderRecord] = {}
    for order_record in orders:
        if (
            order_record.signal_id is None
            or order_state.parent_id(order_record)
            or order_record.purpose == execution_scope.ROLE_PROTECTIVE
        ):
            continue
        current = primary.get(order_record.signal_id)
        if current is None or (order_record.filled_qty or 0) > (current.filled_qty or 0):
            primary[order_record.signal_id] = order_record
    paper_signals = []
    for row in signals:
        if symbols and row.symbol.upper() not in symbols:
            continue
        primary_record = primary.get(row.id)
        if (row.payload or {}).get("paper") is False or (
            primary_record and ":live:" in (primary_record.account_scope or "")
        ):
            continue
        raw_data = (primary_record.raw or {}) if primary_record else {}
        raw_order = raw_data.get("order")
        raw = raw_order if isinstance(raw_order, dict) else raw_data
        status = row.status
        if primary_record is not None and status not in ("rejected",):
            status = str(primary_record.status or status).lower().split(".")[-1]
            if (
                status in ("canceled", "cancelled", "expired")
                and (primary_record.filled_qty or 0) > 0
            ):
                status = "partially_filled_canceled"
        paper_signals.append(
            {
                "symbol": row.symbol.upper(),
                "bar_timestamp": row.bar_timestamp,
                "action": row.action,
                "status": status,
                "reason": (row.payload or {}).get("error") or "",
                "payload": row.payload or {},
                "filled_qty": primary_record.filled_qty if primary_record else 0,
                "signal_id": row.id,
                "order_id": primary_record.id if primary_record else None,
                "approved_qty": (
                    primary_record.qty if primary_record else (row.payload or {}).get("qty")
                ),
                "approved_notional": (row.payload or {}).get("notional"),
                "signal_price": row.price,
                "reference_price": (row.payload or {}).get("risk_reference_price"),
                "data_feed": (row.payload or {}).get("data_feed"),
                "decision_time": row.created_at,
                "submitted_at": raw.get("submitted_at") or (row.payload or {}).get("submitted_at"),
                "fill_price": primary_record.filled_avg_price if primary_record else None,
                "fill_time": (primary_record.execution_at if primary_record else None)
                or raw.get("filled_at"),
                "fees": _fee(primary_record)
                if primary_record
                and any(raw.get(key) is not None for key in ("commission", "fees"))
                else None,
            }
        )
    rejections = []
    logs = db.scalars(
        select(EventLog).where(
            EventLog.user_id == user_id,
            EventLog.category == "risk",
            EventLog.created_at >= start,
            EventLog.created_at <= end + timedelta(days=1),
        )
    ).all()
    for log in logs:
        details = log.details or {}
        if (
            details.get("strategy_id") != run.strategy_id
            or not details.get("decision")
            or not details.get("bar_timestamp")
        ):
            continue
        if symbols and str(details.get("symbol", "")).upper() not in symbols:
            continue
        rejections.append(
            {
                "symbol": str(details["symbol"]).upper(),
                "bar_timestamp": details["bar_timestamp"],
                "action": "short"
                if (run.parameters or {}).get("strategy_definition", {}).get("direction") == "short"
                else "buy",
                "decision": details["decision"],
                "reason": details["decision"].get("reason"),
            }
        )
    report = compare_with_paper(
        decisions=run.decisions or [],
        initial_cash=float(params.get("initial_cash") or 100_000),
        paper_signals=paper_signals,
        paper_rejections=rejections,
        strategy_version=params.get("strategy_version"),
    )
    report["window"] = {"start": start.isoformat(), "end": end.isoformat()}
    report["note"] = (
        "优先比较决策时的净值占比，再核对成交比例、终态、成交价和已知费用。"
        "历史记录缺少决策净值时，回测使用初始资金，缺少占比时按数量比较。"
        "缺少成交量、费用或策略版本证明的匹配项标为待核实。"
    )
    return report


@router.get("/backtests/{run_id}/artifact")
def export_backtest_artifact(run_id: str, db: DbSession, user_id: CurrentUserId):
    artifact = db.scalar(
        select(BacktestArtifact)
        .join(BacktestRun)
        .where(BacktestArtifact.run_id == run_id, BacktestRun.user_id == user_id)
    )
    if artifact is None:
        raise HTTPException(status_code=404, detail="此回测没有实验快照（旧记录不支持补造）")
    return Response(
        content=artifact.content,
        media_type="application/gzip",
        headers={"Content-Disposition": f'attachment; filename="backtest-{run_id}.json.gz"'},
    )


@router.get("/backtests/{run_id}/bars")
def get_backtest_bars(
    run_id: str,
    symbol: Annotated[str, Query(min_length=1, max_length=32)],
    db: DbSession,
    user_id: CurrentUserId,
) -> list[dict[str, Any]]:
    run = db.scalar(
        select(BacktestRun).where(BacktestRun.id == run_id, BacktestRun.user_id == user_id)
    )
    if run is None:
        raise HTTPException(status_code=404, detail="回测记录不存在")
    artifact = db.scalar(select(BacktestArtifact).where(BacktestArtifact.run_id == run.id))
    if artifact is None:
        raise HTTPException(status_code=404, detail="此回测没有实验快照（旧记录不支持补造）")
    try:
        return extract_artifact_bars(artifact.content, symbol)
    except KeyError as exc:
        raise HTTPException(
            status_code=404, detail=f"实验快照中不包含标的 {symbol.strip().upper()} 的 K 线数据"
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


# ----- out-of-sample research (checklist 08) --------------------------------
research_lock = asyncio.Lock()


def study_view(
    study: ResearchStudy,
    *,
    full: bool = True,
    trial_count: int | None = None,
    include_frozen: bool = False,
) -> dict[str, Any]:
    trials = None if (not full and trial_count is not None) else (study.trials or [])
    count = int(trial_count) if trial_count is not None else len(trials or [])
    data = {
        "id": study.id,
        "strategy_id": study.strategy_id,
        "strategy_version": study.strategy_version,
        "status": study.status,
        "train_start": study.train_start,
        "train_end": study.train_end,
        "oos_end": study.oos_end,
        "parameters": study.parameters or {},
        "trial_count": count,
        "frozen_trial_id": study.frozen_trial_id,
        "frozen_at": study.frozen_at,
        "error": study.error,
        "created_at": study.created_at,
        "updated_at": study.updated_at,
    }
    if full:
        full_trials = trials or []
        data["trials"] = [
            {key: value for key, value in trial.items() if key != "definition"}
            for trial in full_trials
        ]
        data["stability"] = research.stability(
            full_trials, (study.parameters or {}).get("base_trial_id")
        )
        if include_frozen:
            data["frozen_definition"] = study.frozen_definition
        data["report"] = study.report
    return data


def _owned_study(db: Session, study_id: str, user_id: int, *deferred: Any) -> ResearchStudy:
    statement = select(ResearchStudy).where(
        ResearchStudy.id == study_id, ResearchStudy.user_id == user_id
    )
    if deferred:
        statement = statement.options(*(defer(column) for column in deferred))
    study = db.scalar(statement)
    if study is None:
        raise HTTPException(status_code=404, detail="研究记录不存在")
    return study


def _load_study_frames(study_id: str) -> dict[str, pd.DataFrame]:
    with _session_local()() as db:
        artifact = db.get(ResearchArtifact, study_id)
        if artifact is None:
            raise ValueError("研究快照不存在")
        frames, meta = research.unpack_study_data(artifact.content)
        if meta.get("engine") != research.engine_identity():
            raise ValueError("研究引擎或依赖已变化，需使用原版本复现或新建研究")
    return frames


def _transition_study(db: Session, study: ResearchStudy, target: str, **values) -> None:
    result = db.execute(
        update(ResearchStudy)
        .where(
            ResearchStudy.id == study.id,
            ResearchStudy.user_id == study.user_id,
            ResearchStudy.status == study.status,
            ResearchStudy.updated_at == study.updated_at,
        )
        .values(status=target, error=None, **values)
    )
    if getattr(result, "rowcount", None) != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="研究已被其他任务更新，请刷新查看")
    db.commit()
    db.refresh(study)


async def _study_job(study_id: str, work) -> None:
    async with research_lock:
        try:
            await asyncio.to_thread(work)
        except Exception as exc:
            error_message = str(exc)[:500]

            def _record_study_error() -> None:
                with _session_local()() as db:
                    study = db.get(ResearchStudy, study_id)
                    if study is not None:
                        study.error = error_message
                        study.status = {
                            "preparing": "failed",
                            "evaluating": "frozen",
                            "training": "exploring",
                        }.get(study.status, study.status)
                        db.commit()

            await asyncio.to_thread(_record_study_error)


@router.get("/research/studies")
def list_studies(
    db: DbSession,
    user_id: CurrentUserId,
    strategy_id: str | None = None,
) -> list[dict[str, Any]]:
    statement = (
        select(ResearchStudy, func.coalesce(func.json_array_length(ResearchStudy.trials), 0))
        .where(ResearchStudy.user_id == user_id)
        .options(
            defer(ResearchStudy.base_definition),
            defer(ResearchStudy.trials),
            defer(ResearchStudy.frozen_definition),
            defer(ResearchStudy.report),
        )
    )
    if strategy_id:
        statement = statement.where(ResearchStudy.strategy_id == strategy_id)
    rows = db.execute(statement.order_by(ResearchStudy.created_at.desc()).limit(30)).all()
    return [
        study_view(row, full=False, trial_count=int(trial_count or 0)) for row, trial_count in rows
    ]


@router.get("/research/studies/{study_id}")
def get_study(
    study_id: str,
    db: DbSession,
    user_id: CurrentUserId,
    include_frozen: bool = False,
) -> dict[str, Any]:
    deferred: list[Any] = [ResearchStudy.base_definition]
    if not include_frozen:
        deferred.append(ResearchStudy.frozen_definition)
    return study_view(
        _owned_study(db, study_id, user_id, *deferred),
        include_frozen=include_frozen,
    )


@router.post("/research/studies", status_code=202)
def create_study(
    payload: ResearchStudyCreate,
    background_tasks: BackgroundTasks,
    db: DbSession,
    alpaca: AlpacaClient,
    user_id: CurrentUserId,
) -> dict[str, Any]:
    strategy = db.scalar(
        select(Strategy).where(
            Strategy.id == payload.strategy_id,
            (Strategy.is_template.is_(True)) | (Strategy.owner_user_id == user_id),
        )
    )
    if strategy is None:
        raise HTTPException(status_code=404, detail="策略不存在")
    definition = RuleDefinition.model_validate(strategy.definition)
    if definition.is_option:
        raise HTTPException(status_code=422, detail="样本外检验目前只支持股票策略")
    if not alpaca.configured:
        raise HTTPException(status_code=503, detail="需要配置券商账户以获取历史行情")
    risk = db.scalar(select(RiskSettings).where(RiskSettings.user_id == user_id))
    params = {
        "initial_cash": payload.initial_cash,
        "slippage_bps": payload.slippage_bps,
        "commission": payload.commission,
        "benchmark": payload.benchmark,
        "data_feed": payload.data_feed,
        "risk_settings": TradingEngine._risk_settings_snapshot(risk) if risk is not None else {},
        "fractionable": bool(getattr(alpaca, "supports_fractional", True)),
    }
    study = ResearchStudy(
        user_id=user_id,
        strategy_id=strategy.id,
        strategy_version=strategy.version,
        status="preparing",
        train_start=payload.train_start,
        train_end=payload.train_end,
        oos_end=payload.oos_end,
        parameters=params,
        base_definition=definition.model_dump(mode="json"),
        trials=[],
    )
    db.add(study)
    db.commit()
    study_id = study.id
    view = study_view(study)
    db.close()

    def work() -> None:
        history_bars = max(definition.warmup_bars, required_history(definition))
        history_start = payload.train_start - timedelta(
            days=AlpacaService._recent_window_days(definition.timeframe, history_bars)
        )
        requested = list(dict.fromkeys([*definition.symbols, payload.benchmark]))
        feed_kwargs = (
            {"feed": payload.data_feed}
            if hasattr(getattr(alpaca, "data", alpaca), "_sip_history_available")
            else {}
        )
        frames = alpaca.get_bars(
            requested,
            definition.timeframe,
            history_start,
            payload.oos_end,
            use_cache=True,
            **feed_kwargs,
        )
        for symbol in requested:
            if symbol not in frames or frames[symbol].empty:
                raise ValueError(f"{symbol} 缺少行情，无法建立研究快照")
        feeds = {symbol: frames[symbol].attrs.get("data_feed") for symbol in requested}
        content, digest = research.pack_study_data(
            frames, {"feed_by_symbol": feeds, "timeframe": definition.timeframe}
        )
        base = definition.model_dump(mode="json")
        result = research.run_window(base, frames, payload.train_start, payload.train_end, params)
        trial = research.make_trial("原始参数", "base", base, result, digest)
        with _session_local()() as session:
            session.add(ResearchArtifact(study_id=study_id, content=content))
            row = session.get(ResearchStudy, study_id)
            row.trials = [trial]
            row.parameters = {
                **row.parameters,
                "dataset_sha256": digest,
                "feed_by_symbol": feeds,
                "base_trial_id": trial["id"],
            }
            row.status = "exploring"
            session.commit()

    background_tasks.add_task(_study_job, study_id, work)
    return view


@router.post("/research/studies/{study_id}/trials", status_code=202)
def add_trials(
    study_id: str,
    payload: ResearchTrialRequest,
    background_tasks: BackgroundTasks,
    db: DbSession,
    user_id: CurrentUserId,
) -> dict[str, Any]:
    study = _owned_study(db, study_id, user_id)
    if study.status != "exploring":
        raise HTTPException(status_code=409, detail="参数已冻结或研究未就绪，不能再在训练期试验")
    if len(study.trials or []) >= research.MAX_TRIALS:
        raise HTTPException(status_code=409, detail=f"每个研究最多 {research.MAX_TRIALS} 次试验")
    base = study.base_definition or {}
    if payload.mode == "custom":
        if payload.definition is None:
            raise HTTPException(status_code=422, detail="自定义试验需要策略定义")
        custom = payload.definition.model_dump(mode="json")
        if (
            custom["symbols"] != base.get("symbols")
            or custom["timeframe"] != base.get("timeframe")
            or payload.definition.is_option
        ):
            raise HTTPException(
                status_code=422, detail="试验不能改变股票池或周期（快照只包含原始股票池）"
            )
        variants = [(payload.label or "自定义参数", custom)]
        kind = "custom"
    else:
        variants = research.neighbor_variants(base)
        kind = "neighbor"
        if not variants:
            raise HTTPException(status_code=422, detail="策略中没有可调整的数值参数")
    params = dict(study.parameters or {})
    train_start, train_end = study.train_start, study.train_end
    variants = variants[: research.MAX_TRIALS - len(study.trials or [])]
    _transition_study(db, study, "training")
    db.close()

    def work() -> None:
        frames = _load_study_frames(study_id)
        prepared = (
            research.prepare_window(
                frames, train_start, train_end, params, variants[0][1]["symbols"]
            )
            if variants
            else None
        )
        new_trials = [
            research.make_trial(
                label,
                kind,
                definition,
                research.run_window(
                    definition,
                    frames,
                    train_start,
                    train_end,
                    params,
                    prepared=prepared,
                ),
                params.get("dataset_sha256", ""),
            )
            for label, definition in variants
        ]
        with _session_local()() as session:
            row = session.get(ResearchStudy, study_id)
            if row.status != "training":
                return
            row.trials = [*(row.trials or []), *new_trials]
            row.status = "exploring"
            session.commit()

    background_tasks.add_task(_study_job, study_id, work)
    return {"status": "running", "trials": len(variants)}


@router.post("/research/studies/{study_id}/freeze")
def freeze_study(
    study_id: str, payload: ResearchFreezeRequest, db: DbSession, user_id: CurrentUserId
) -> dict[str, Any]:
    study = _owned_study(db, study_id, user_id)
    if study.status != "exploring":
        raise HTTPException(status_code=409, detail="只有探索阶段的研究可以冻结参数")
    trial = next((item for item in study.trials or [] if item["id"] == payload.trial_id), None)
    if trial is None:
        raise HTTPException(status_code=404, detail="试验不存在")
    _transition_study(
        db,
        study,
        "frozen",
        frozen_trial_id=trial["id"],
        frozen_definition=trial["definition"],
        frozen_at=utcnow(),
    )
    return study_view(study)


@router.post("/research/studies/{study_id}/evaluate", status_code=202)
def evaluate_study(
    study_id: str, background_tasks: BackgroundTasks, db: DbSession, user_id: CurrentUserId
) -> dict[str, Any]:
    study = _owned_study(db, study_id, user_id)
    if study.status == "evaluated":
        raise HTTPException(
            status_code=409, detail="样本外区间已评估过一次，不能重复评估（防止反复调参）"
        )
    if study.status != "frozen" or not study.frozen_definition:
        raise HTTPException(status_code=409, detail="请先在训练期选定并冻结参数")
    _transition_study(db, study, "evaluating")
    frozen = dict(study.frozen_definition)
    params = dict(study.parameters or {})
    train_end, oos_end = study.train_end, study.oos_end
    trials = list(study.trials or [])
    frozen_trial = next((item for item in trials if item["id"] == study.frozen_trial_id), None)
    db.close()

    def work() -> None:
        frames = _load_study_frames(study_id)
        prepared = research.prepare_window(frames, train_end, oos_end, params, frozen["symbols"])
        oos = research.run_window(frozen, frames, train_end, oos_end, params, prepared=prepared)
        stress = []
        for label, slip, extra in research.STRESS_SCENARIOS:
            result = (
                oos
                if (slip, extra) == (1.0, 0.0)
                else research.run_window(
                    frozen,
                    frames,
                    train_end,
                    oos_end,
                    params,
                    slippage_scale=slip,
                    extra_commission=extra,
                    prepared=prepared,
                )
            )
            stress.append(
                {
                    "label": label,
                    "slippage_bps": params["slippage_bps"] * slip,
                    "extra_commission": extra,
                    **research.summarize(result),
                }
            )
        report = {
            "evaluated_at": datetime.now(UTC).isoformat(),
            "dataset_sha256": params.get("dataset_sha256"),
            "frozen_definition_hash": research.definition_hash(frozen),
            "trial_count": len(trials),
            "train": frozen_trial["metrics"] if frozen_trial else None,
            "out_of_sample": research.summarize(oos),
            "stress": stress,
            "breakdown": research.breakdown(
                oos, frames, {**params, "symbols": frozen.get("symbols")}, train_end, oos_end
            ),
            "stability": research.stability(trials, frozen_trial["id"] if frozen_trial else None)
            if frozen_trial and frozen_trial["kind"] == "base"
            else research.stability(trials, params.get("base_trial_id")),
            "intrabar_scenarios": (oos.metrics or {}).get("intrabar_scenarios"),
        }
        with _session_local()() as session:
            row = session.get(ResearchStudy, study_id)
            row.report = report
            row.status = "evaluated"
            row.error = None
            session.commit()

    background_tasks.add_task(_study_job, study_id, work)
    return {"status": "evaluating"}


@router.get("/research/studies/{study_id}/artifact")
def export_study_artifact(study_id: str, db: DbSession, user_id: CurrentUserId):
    study = _owned_study(
        db,
        study_id,
        user_id,
        ResearchStudy.base_definition,
        ResearchStudy.trials,
        ResearchStudy.frozen_definition,
        ResearchStudy.report,
    )
    if study.status != "evaluated":
        raise HTTPException(status_code=409, detail="样本外评估完成后可下载完整行情快照")
    artifact = db.get(ResearchArtifact, study_id)
    if artifact is None:
        raise HTTPException(status_code=404, detail="研究快照尚未生成")
    return Response(
        content=artifact.content,
        media_type="application/gzip",
        headers={"Content-Disposition": f'attachment; filename="research-{study_id}.json.gz"'},
    )


def execution_incident_summaries(db: Session, user_id: int) -> list[dict[str, Any]]:
    query = (
        select(ExecutionIncident)
        .where(ExecutionIncident.user_id == user_id)
        .order_by(ExecutionIncident.updated_at.desc())
    )
    rows = list(db.scalars(query.where(ExecutionIncident.status == "active")).all())
    rows += list(db.scalars(query.where(ExecutionIncident.status != "active").limit(10)).all())
    return [
        {
            "id": row.id,
            "symbol": row.symbol,
            "status": row.status,
            "reason": row.reason,
            "updated_at": row.updated_at,
            "details": row.details or {},
        }
        for row in rows
    ]


def _build_engine_status(
    db: Session,
    alpaca: Any,
    engine: TradingEngine,
    user_id: int,
    *,
    connection_status: dict[str, Any] | None = None,
) -> dict[str, Any]:
    state = db.scalar(select(EngineState).where(EngineState.user_id == user_id))
    if state is None:
        raise HTTPException(status_code=404, detail="引擎状态未初始化")
    enabled_count = enabled_strategy_count(db, user_id)
    active_incidents = db.scalars(
        select(ExecutionIncident.symbol).where(
            ExecutionIncident.user_id == user_id,
            ExecutionIncident.status == "active",
        )
    ).all()
    connection = alpaca.connection_status() if connection_status is None else connection_status
    operational_status, accepting_new_orders, operational_reason = operational_engine_status(
        state.status, connection
    )
    now = datetime.now(UTC)
    heartbeat = order_state.parse_time(state.last_heartbeat)
    heartbeat_age = (now - heartbeat).total_seconds() if heartbeat else None
    pending = db.scalars(
        select(AuxiliaryIntent)
        .where(
            AuxiliaryIntent.user_id == user_id,
            AuxiliaryIntent.status.in_(["pending_reconciliation", "review_required"]),
        )
        .order_by(AuxiliaryIntent.created_at.desc())
    ).all()
    unresolved = [row for row in pending if row.status == "pending_reconciliation"]
    # Reviews must survive restarts and remain visible when the engine is paused
    # or before the first evaluation. Never treat absent in-memory state as safe.
    scope = order_state.account_scope(alpaca)
    holdings = {
        (row.strategy_id, row.symbol)
        for row in db.scalars(
            select(StrategyPosition).where(
                StrategyPosition.user_id == user_id, StrategyPosition.qty != 0
            )
        )
    }
    reviews = [
        row
        for row in pending
        if row.status == "review_required"
        and row.account_scope == scope
        and (row.strategy_id, row.symbol) in holdings
    ]
    blocked = (
        set(engine._uncertain_symbols)
        | set(active_incidents)
        | {row.symbol for row in reviews + unresolved}
    )
    blocked.update(
        row["symbol"]
        for row in engine._protection_snapshot
        if (row["strategy_id"], row["symbol"]) in holdings
        and row["status"] in execution_scope.COVERAGE_PROBLEMS
    )
    last_sync = engine.last_reconciled_at
    if state.status == "running":
        reason = None
        if active_incidents:
            reason = "仍有活动隔离"
        elif engine.account_snapshot_issue:
            reason = engine.account_snapshot_issue
        elif gate := engine.reconciliation_gate(state, now):
            reason = gate
        elif unresolved:
            reason = "存在未核实的保护或现金管理订单"
        elif engine._unsettled_action(db):
            reason = "有委托或处置结果待核，暂停新增风险"
        if reason:
            operational_status, accepting_new_orders, operational_reason = (
                "reconciling",
                False,
                reason,
            )
    evaluation = engine.evaluation_health(engine.market_open_observed)
    expected = {
        (item.id, symbol): item
        for item in db.scalars(
            select(Strategy).where(
                Strategy.owner_user_id == user_id,
                Strategy.is_template.is_(False),
                Strategy.enabled.is_(True),
            )
        )
        for symbol in item.definition.get("symbols", [])
    }
    evaluation["rows"] = [
        row
        for row in evaluation["rows"]
        if (row["strategy_id"], row["symbol"]) in expected
        and row.get("strategy_version") == expected[row["strategy_id"], row["symbol"]].version
    ]
    present = {(row["strategy_id"], row["symbol"]) for row in evaluation["rows"]}
    evaluation["expected"] = len(expected)
    evaluation["tracked"] = len(present)
    evaluation["missing"] = [
        f"{item.name}/{symbol}"
        for (key, symbol), item in expected.items()
        if (key, symbol) not in present
    ]
    evaluation["stalled"] = [
        f"{row['strategy_name']}/{row['symbol']}" for row in evaluation["rows"] if row["stalled"]
    ]
    return {
        "last_reconciled_at": last_sync,
        "reconciliation_error": engine.last_reconciliation_error,
        "heartbeat_age_seconds": round(heartbeat_age, 1) if heartbeat_age is not None else None,
        "protection_checked_at": engine._last_protection_check,
        "blocked_symbols": sorted(blocked),
        "protection_reviews": [
            {
                "symbol": row.symbol,
                "strategy_id": row.strategy_id,
                "qty": row.qty,
                "created_at": row.created_at,
                **{
                    key: (row.details or {}).get(key)
                    for key in ("entry_id", "quote_at", "stop_price", "take_price", "bid")
                },
            }
            for row in reviews
        ],
        "control_context": engine.control_context,
        "unresolved_orders": [
            {
                "symbol": row.symbol,
                "purpose": row.purpose,
                "qty": row.qty,
                "status": row.status,
                "created_at": row.created_at,
                "reference": row.client_order_id[-12:],
                "error": (row.details or {}).get("last_error"),
            }
            for row in unresolved
        ],
        "evaluation_health": evaluation,
        "status": state.status,
        "reason": state.reason,
        "last_heartbeat": state.last_heartbeat,
        "enabled_strategies": enabled_count,
        "paper": bool(getattr(alpaca, "paper", True)),
        "broker": getattr(alpaca, "broker_name", "alpaca"),
        "operational_status": operational_status,
        "operational_reason": operational_reason,
        "accepting_new_orders": accepting_new_orders,
        "connection_state": engine_connection_state(connection),
        "last_alpaca_success_at": connection.get("last_success_at"),
        "next_retry_at": connection.get("retry_at"),
        "consecutive_failures": connection.get("consecutive_failures", 0),
        "active_incidents": list(active_incidents),
        "execution_incidents": execution_incident_summaries(db, user_id),
    }


@router.get("/engine")
def engine_status(
    db: DbSession,
    alpaca: AlpacaClient,
    engine: ActiveEngine,
    user_id: CurrentUserId,
) -> dict[str, Any]:
    return _build_engine_status(db, alpaca, engine, user_id)


@router.get("/portfolio")
async def portfolio(engine: ActiveEngine) -> dict[str, Any]:
    return await engine.portfolio_snapshot()


@router.get("/cash-sweep/status")
def cash_sweep_status(
    db: DbSession,
    engine: ActiveEngine,
    user_id: CurrentUserId,
) -> dict[str, Any]:
    settings = db.scalar(select(RiskSettings).where(RiskSettings.user_id == user_id))
    if settings is None:
        raise HTTPException(status_code=404, detail="风控配置未初始化")
    return {**engine.cash_sweep_status(settings), "recent_orders": engine.recent_cash_orders(db)}


@router.get("/monitoring/summary")
async def monitoring_summary(
    include_portfolio: Annotated[bool, Query()] = True,
    alpaca: OptionalAlpacaClient = None,
    engine: OptionalActiveEngine = None,
    user_id: OptionalCurrentUserId = None,
) -> dict[str, Any]:
    """One authenticated read for external monitors; no browser rendering required."""
    if alpaca is None or engine is None or user_id is None:
        raise HTTPException(status_code=500, detail="缺少运行上下文")
    active_alpaca = alpaca
    active_engine = engine
    active_user_id = user_id
    snapshot = await active_engine.portfolio_snapshot() if include_portfolio else None

    def read() -> dict[str, Any]:
        with _session_local()() as db:
            settings = db.scalar(select(RiskSettings).where(RiskSettings.user_id == active_user_id))
            connection_info = connection(active_alpaca)
            status = engine_status(db, active_alpaca, active_engine, active_user_id)
            now = datetime.now(UTC)
            day_start = (
                now.astimezone(ET)
                .replace(hour=0, minute=0, second=0, microsecond=0)
                .astimezone(UTC)
            )
            signals = db.execute(
                select(Signal.status, func.count())
                .where(Signal.user_id == user_id, Signal.created_at >= day_start)
                .group_by(Signal.status)
            ).all()
            last_signal = db.scalar(
                select(func.max(Signal.created_at)).where(Signal.user_id == user_id)
            )
            problems = db.scalars(
                select(EventLog)
                .where(
                    EventLog.user_id == user_id,
                    EventLog.created_at >= day_start,
                    EventLog.level.in_(["warning", "error", "critical"]),
                )
                .order_by(EventLog.created_at.desc())
                .limit(20)
            ).all()
            current_scope = order_state.account_scope(alpaca)
            fills = db.scalar(
                select(func.count())
                .select_from(OrderRecord)
                .where(
                    OrderRecord.user_id == user_id,
                    OrderRecord.account_scope == current_scope,
                    OrderRecord.filled_qty > 0,
                    OrderRecord.execution_at >= day_start,
                    OrderRecord.execution_at <= now,
                )
            )
            rejected = db.scalar(
                select(func.count())
                .select_from(OrderRecord)
                .where(
                    OrderRecord.user_id == user_id,
                    OrderRecord.account_scope == current_scope,
                    OrderRecord.submitted_at >= day_start,
                    OrderRecord.submitted_at <= now,
                    OrderRecord.status == "rejected",
                )
            )
            actions = db.scalars(
                select(RiskAction)
                .where(
                    RiskAction.user_id == user_id,
                    (RiskAction.status == "pending_reconciliation")
                    | (RiskAction.created_at >= day_start),
                )
                .order_by(RiskAction.id.desc())
            ).all()
            return {
                "checked_at": now,
                "trading_date_et": day_start.astimezone(ET).date(),
                "version": APP_VERSION,
                "release": health()["release"],
                "engine": status,
                "snapshot_id": snapshot.get("snapshot_id") if snapshot else None,
                "filled_orders_today": fills,
                "rejected_orders_today": rejected,
                "risk_actions": [
                    {
                        "id": row.id,
                        "status": row.status,
                        "kind": row.kind,
                        "updated_at": row.updated_at,
                    }
                    for row in actions
                ],
                "recent_fills": recent_fills(db, user_id, account=current_scope),
                "cash_orders": engine.recent_cash_orders(db),
                "connection": {
                    key: connection_info.get(key)
                    for key in (
                        "state",
                        "broker",
                        "paper",
                        "message",
                        "last_success_at",
                        "last_failure_at",
                        "retry_at",
                        "consecutive_failures",
                        "execution_dependencies_ready",
                        "operation_issues",
                        "market_data",
                    )
                },
                "incidents": [
                    row for row in status["execution_incidents"] if row["status"] == "active"
                ],
                "evaluation_health": status["evaluation_health"],
                "cash_sweep": engine.cash_sweep_status(settings) if settings else None,
                "signals_today": dict(signals),
                "last_signal_at": last_signal,
                "recent_problems": [
                    {
                        "id": row.id,
                        "level": row.level,
                        "category": row.category,
                        "message": row.message,
                        "created_at": row.created_at,
                    }
                    for row in problems
                ],
                "portfolio": snapshot,
            }

    return await asyncio.to_thread(read)


@router.get("/performance/strategies")
async def performance_strategies(
    engine: ActiveEngine,
    alpaca: AlpacaClient,
    user_id: CurrentUserId,
) -> dict[str, Any]:
    portfolio_snapshot = await engine.portfolio_snapshot()

    def read() -> dict[str, Any]:
        with _session_local()() as db:
            prices = {
                row["symbol"]: row["current_price"]
                for row in portfolio_snapshot.get("positions") or []
                if portfolio_snapshot["status"] == "ok" and row.get("current_price")
            }
            closes, closes_status = performance_daily_closes(alpaca, db, user_id)
            return {
                "as_of": portfolio_snapshot["as_of"],
                "prices_status": portfolio_snapshot["status"],
                "closes_status": closes_status,
                "paper": bool(getattr(alpaca, "paper", True)),
                "broker": getattr(alpaca, "broker_name", "alpaca"),
                "strategies": strategy_performance(
                    db,
                    user_id,
                    prices,
                    closes,
                    account=order_state.account_scope(alpaca),
                    include_details=False,
                ),
            }

    return await asyncio.to_thread(read)


@router.get("/performance/strategies/{strategy_id}")
async def performance_strategy_detail(
    strategy_id: str,
    engine: ActiveEngine,
    alpaca: AlpacaClient,
    user_id: CurrentUserId,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 25,
) -> dict[str, Any]:
    portfolio_snapshot = await engine.portfolio_snapshot()

    def read() -> dict[str, Any]:
        with SessionLocal() as db:
            prices = {
                row["symbol"]: row["current_price"]
                for row in portfolio_snapshot.get("positions") or []
                if portfolio_snapshot["status"] == "ok" and row.get("current_price")
            }
            closes, _ = performance_daily_closes(alpaca, db, user_id)
            rows = strategy_performance(
                db,
                user_id,
                prices,
                closes,
                account=order_state.account_scope(alpaca),
                strategy_id=strategy_id,
                include_details=True,
                page=page,
                page_size=page_size,
            )
            if not rows:
                raise HTTPException(status_code=404, detail="Strategy performance not found")
            return rows[0]

    return await asyncio.to_thread(read)


CLOSES_CACHE_SECONDS = 600
OPTION_CLOSES_RETRY_SECONDS = 6 * 3600
_closes_cache: dict[int, tuple[float, tuple[str, ...], dict[str, pd.Series], str]] = {}
_option_closes_blocked_until: dict[int, float] = {}


def performance_daily_closes(alpaca, db: Session, user_id: int) -> tuple[dict[str, pd.Series], str]:
    """Session closes (keyed by New York date) for every symbol a strategy has filled.

    Cached per user for ten minutes; completed sessions do not change.
    """
    rows = db.execute(
        select(OrderRecord.symbol, func.min(OrderRecord.submitted_at))
        .where(
            OrderRecord.user_id == user_id,
            OrderRecord.strategy_id.is_not(None),
            OrderRecord.filled_qty > 0,
        )
        .group_by(OrderRecord.symbol)
    ).all()
    if not rows or not getattr(alpaca, "configured", False):
        return {}, "unavailable" if rows else "ok"
    symbols_key = (order_state.account_scope(alpaca), *sorted(row[0].upper() for row in rows))
    cached = _closes_cache.get(user_id)
    now_monotonic = time.monotonic()
    if cached and cached[1] == symbols_key and now_monotonic - cached[0] < CLOSES_CACHE_SECONDS:
        return cached[2], cached[3]
    first = min(row[1] for row in rows)
    first = first.replace(tzinfo=UTC) if first.tzinfo is None else first
    start = first - timedelta(days=7)
    end = datetime.now(UTC)
    stocks = sorted({row[0].upper() for row in rows if not is_option_symbol(row[0])})
    options = sorted({row[0].upper() for row in rows if is_option_symbol(row[0])})
    frames: dict[str, pd.DataFrame] = {}
    status = "ok"
    if stocks:
        try:
            kwargs = (
                {"feed": "sip"}
                if hasattr(getattr(alpaca, "data", alpaca), "_sip_history_available")
                else {}
            )
            frames.update(alpaca.get_bars(stocks, "1Day", start, end, use_cache=True, **kwargs))
        except Exception as exc:
            logger.warning("Performance stock closes unavailable: %s", exc)
            status = "partial"
    if options:
        if _option_closes_blocked_until.get(user_id, 0) > now_monotonic or not hasattr(
            alpaca, "get_option_bars"
        ):
            status = "options_unavailable" if status == "ok" else status
        else:
            try:
                frames.update(alpaca.get_option_bars(options, "1Day", start, end))
            except Exception as exc:
                # Free Alpaca accounts without the OPRA agreement cannot read option history.
                logger.info("Performance option closes unavailable: %s", exc)
                _option_closes_blocked_until[user_id] = now_monotonic + OPTION_CLOSES_RETRY_SECONDS
                status = "options_unavailable" if status == "ok" else status
    closes: dict[str, pd.Series] = {}
    for symbol, frame in frames.items():
        if frame is None or frame.empty or "close" not in frame:
            continue
        index = pd.DatetimeIndex(frame.index)
        index = index.tz_localize("UTC") if index.tz is None else index
        series = pd.Series(
            frame["close"].astype(float).to_numpy(),
            index=[stamp.date() for stamp in index.tz_convert(ET)],
        )
        closes[symbol.upper()] = series[~series.index.duplicated(keep="last")].sort_index()
    if status != "partial":
        _closes_cache[user_id] = (now_monotonic, symbols_key, closes, status)
    return closes, status


@router.get("/ai/settings")
def ai_settings(db: DbSession, user_id: CurrentUserId) -> dict[str, Any]:
    row = db.get(LlmSettings, user_id)
    return {
        "configured": row is not None,
        "provider": row.provider if row else "openai",
        "base_url": row.base_url if row else "",
        "model": row.model if row else "",
        "updated_at": row.updated_at if row else None,
    }


@router.put("/ai/settings")
def update_ai_settings(
    payload: LlmSettingsUpdate, db: DbSession, alpaca: AlpacaClient, user_id: CurrentUserId
) -> dict[str, Any]:
    row = db.get(LlmSettings, user_id)
    if row is None and not payload.api_key.strip():
        raise HTTPException(status_code=422, detail="首次配置需要填写 API Key")
    if row is None:
        row = LlmSettings(user_id=user_id, base_url="", model="", api_key_cipher="")
        db.add(row)
    row.provider = payload.provider
    row.base_url = payload.base_url.strip().rstrip("/")
    row.model = payload.model.strip()
    if payload.api_key.strip():
        row.api_key_cipher = encrypt_credential(payload.api_key.strip(), alpaca.settings)
    db.commit()
    return ai_settings(db, user_id)


@router.delete("/ai/settings")
def delete_ai_settings(db: DbSession, user_id: CurrentUserId) -> dict[str, Any]:
    row = db.get(LlmSettings, user_id)
    if row is not None:
        db.delete(row)
        db.commit()
    return {
        "configured": False,
        "provider": "openai",
        "base_url": "",
        "model": "",
        "updated_at": None,
    }


@router.post("/ai/strategy-draft")
async def ai_strategy_draft(
    payload: StrategyDraftRequest, alpaca: AlpacaClient, user_id: CurrentUserId
) -> dict[str, Any]:
    def _load_llm() -> tuple[str, str, str, str]:
        with _session_local()() as db:
            row = db.get(LlmSettings, user_id)
            if row is None:
                raise HTTPException(status_code=409, detail="请先在设置页配置大模型服务")
            try:
                api_key = decrypt_credential(row.api_key_cipher, alpaca.settings)
            except CredentialDecryptionError as exc:
                raise HTTPException(
                    status_code=409, detail="大模型 API Key 无法解密，请重新保存"
                ) from exc
            return row.provider, row.base_url, row.model, api_key

    provider, base_url, model, api_key = await asyncio.to_thread(_load_llm)
    try:
        return await draft_strategy(
            payload.text,
            provider=provider,
            base_url=base_url,
            model=model,
            api_key=api_key,
            current=payload.current_definition,
        )
    except StrategyAIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/ai/test")
async def ai_test(
    payload: LlmSettingsUpdate, alpaca: AlpacaClient, user_id: CurrentUserId
) -> dict[str, Any]:
    """Test the form values; a blank key reuses the saved one without revealing it."""
    api_key = payload.api_key.strip()
    if not api_key:

        def _load_api_key() -> str:
            with _session_local()() as db:
                row = db.get(LlmSettings, user_id)
                if row is None:
                    raise HTTPException(status_code=422, detail="请填写 API Key")
                try:
                    return decrypt_credential(row.api_key_cipher, alpaca.settings)
                except CredentialDecryptionError as exc:
                    raise HTTPException(
                        status_code=409, detail="已保存的 API Key 无法解密，请重新填写"
                    ) from exc

        api_key = await asyncio.to_thread(_load_api_key)
    try:
        reply = await test_connection(
            provider=payload.provider,
            base_url=payload.base_url.strip(),
            model=payload.model.strip(),
            api_key=api_key,
        )
    except StrategyAIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"ok": True, "reply": reply}


@router.post("/engine/clear-incidents")
async def clear_engine_incidents(
    engine: ActiveEngine,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    symbol = (payload or {}).get("symbol")
    if symbol is not None and not isinstance(symbol, str):
        raise HTTPException(status_code=422, detail="股票代码必须是字符串")
    try:
        cleared = await engine.clear_execution_incidents(symbol)
    except ExecutionQuarantineError as exc:
        raise HTTPException(
            status_code=409, detail="无法解除隔离：请先核对持仓、开放订单和待对账订单"
        ) from exc
    except Exception as exc:
        raise service_error(exc) from exc
    return {"status": "ok", "cleared": cleared}


@router.post("/engine/resume")
async def resume_engine(payload: EngineAction, engine: ActiveEngine) -> dict[str, str]:
    try:
        await engine.resume(payload.reason)
        return {"status": "running"}
    except BrokerNotConfiguredError as exc:
        raise HTTPException(status_code=400, detail=exc.user_message) from exc
    except ExecutionQuarantineError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise service_error(exc) from exc


@router.post("/engine/pause")
async def pause_engine(payload: EngineAction, engine: ActiveEngine) -> dict[str, str]:
    await engine.pause(payload.reason, cancel_orders=payload.cancel_orders)
    return {"status": "paused"}


@router.post("/engine/cancel-orders")
async def cancel_orders(payload: AccountCancelAction, engine: ActiveEngine) -> Any:
    """Account-level emergency: every open order, manual and protective included."""
    if not payload.confirm_account_scope:
        raise HTTPException(status_code=422, detail="账户级撤单会撤销手工单和保护单，需要明确确认")
    try:
        return await engine.cancel_all_orders(payload.reason, expected=payload.control_context)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise service_error(exc) from exc


@router.post("/orders/{order_id}/cancel")
async def cancel_single_order(
    order_id: str,
    payload: OrderCancelAction,
    engine: ActiveEngine,
) -> dict[str, Any]:
    """Cancel a single open order without touching unrelated orders."""
    try:
        return await engine.cancel_single_order(
            order_id, payload.reason, expected=payload.control_context
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise service_error(exc) from exc


@router.post("/positions/{symbol}/close")
async def close_single_position(
    symbol: str,
    payload: PositionCloseAction,
    engine: ActiveEngine,
) -> dict[str, Any]:
    """Close a single open position and cancel open orders for that symbol only."""
    try:
        return await engine.close_single_position(
            symbol, payload.reason, expected=payload.control_context
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise service_error(exc) from exc


@router.post("/strategies/{strategy_id}/cancel-entries")
async def cancel_strategy_entries(
    strategy_id: str,
    payload: OrderCancelAction,
    engine: ActiveEngine,
    user_id: CurrentUserId,
) -> dict[str, Any]:
    """Cancel one strategy's unfilled entries; its protective orders stay active."""

    def _strategy_name() -> str:
        with _session_local()() as db:
            strategy = db.scalar(
                select(Strategy).where(
                    Strategy.id == strategy_id, Strategy.owner_user_id == user_id
                )
            )
            if strategy is None:
                raise HTTPException(status_code=404, detail="策略不存在")
            return strategy.name

    strategy_name = await asyncio.to_thread(_strategy_name)
    try:
        action_id = await engine.cancel_strategy_entries(
            strategy_id,
            f"用户撤销策略 {strategy_name} 未成交入场单",
            expected=payload.control_context,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise service_error(exc) from exc
    return {"risk_action_id": action_id}


@router.get("/risk/actions")
def list_risk_actions(
    db: DbSession,
    user_id: CurrentUserId,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[dict[str, Any]]:
    statement = (
        select(RiskAction).where(RiskAction.user_id == user_id).order_by(RiskAction.id.desc())
    )
    rows = list(db.scalars(statement.where(RiskAction.status == "pending_reconciliation")).all())
    rows += list(
        db.scalars(
            statement.where(RiskAction.status != "pending_reconciliation").limit(limit)
        ).all()
    )
    return [
        {
            "id": row.id,
            "kind": row.kind,
            "scope": row.scope,
            "reason": row.reason,
            "status": row.status,
            "details": row.details or {},
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }
        for row in rows
    ]


@router.post("/engine/emergency-liquidate")
async def emergency_liquidate(payload: AccountCancelAction, engine: ActiveEngine) -> dict[str, Any]:
    if not payload.confirm_account_scope:
        raise HTTPException(
            status_code=422, detail="账户级平仓会撤销所有挂单并处理全部持仓，需要明确确认"
        )
    try:
        result = await engine.emergency_liquidate(payload.reason, expected=payload.control_context)
        return {"status": "liquidating", "orders": result}
    except (ValueError, ExecutionQuarantineError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise service_error(exc) from exc


@router.get("/risk-settings", response_model=RiskSettingsRead)
def get_risk_settings(db: DbSession, user_id: CurrentUserId) -> RiskSettings:
    settings = db.scalar(select(RiskSettings).where(RiskSettings.user_id == user_id))
    if settings is None:
        raise HTTPException(status_code=404, detail="风控配置未初始化")
    return settings


@router.put("/risk-settings", response_model=RiskSettingsRead)
async def update_risk_settings(
    payload: RiskSettingsUpdate,
    engine: ActiveEngine,
    user_id: CurrentUserId,
) -> RiskSettingsRead:
    if payload.cash_sweep_enabled and not getattr(
        getattr(engine, "alpaca", None), "supports_cash_sweep", True
    ):
        raise HTTPException(status_code=422, detail="当前IBKR适配不启用自动现金归集")
    await engine.update_risk_settings(payload.model_dump())

    def _read_settings() -> RiskSettingsRead:
        with _session_local()() as db:
            settings = db.scalar(select(RiskSettings).where(RiskSettings.user_id == user_id))
            if settings is None:  # pragma: no cover - runtime bootstrap guarantees it
                raise HTTPException(status_code=404, detail="风险设置不存在")
            return RiskSettingsRead.model_validate(settings)

    return await asyncio.to_thread(_read_settings)


@router.get("/events")
def events(
    db: DbSession,
    user_id: CurrentUserId,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(EventLog)
        .where(EventLog.user_id == user_id)
        .order_by(EventLog.created_at.desc())
        .limit(limit)
    ).all()
    return [
        {
            "id": row.id,
            "level": row.level,
            "category": row.category,
            "message": row.message,
            "details": row.details,
            "created_at": row.created_at,
        }
        for row in rows
    ]


@router.get("/signals")
def signals(
    db: DbSession,
    user_id: CurrentUserId,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(Signal)
        .where(Signal.user_id == user_id)
        .order_by(Signal.created_at.desc())
        .limit(limit)
    ).all()
    orders = (
        db.scalars(
            select(OrderRecord).where(
                OrderRecord.user_id == user_id, OrderRecord.signal_id.in_([row.id for row in rows])
            )
        ).all()
        if rows
        else []
    )
    by_signal = {(order.signal_id, order.side): order for order in orders}

    def execution(row):
        order = by_signal.get(
            (row.id, {"short": "sell", "cover": "buy"}.get(row.action, row.action))
        )
        if order is None:
            return {"execution_status": row.status, "filled_qty": 0}
        status = TradingEngine._order_status_str({"status": order.status})
        if order.filled_qty > 0 and status in {"canceled", "cancelled", "expired"}:
            status = "partially_filled_canceled"
        return {"execution_status": status, "filled_qty": order.filled_qty}

    return [
        {
            "id": row.id,
            "strategy_id": row.strategy_id,
            "symbol": row.symbol,
            "action": row.action,
            "price": row.price,
            "reason": row.reason,
            "status": row.status,
            **execution(row),
            "execution_error": (row.payload or {}).get("error")
            if row.status in {"rejected", "pending_submission", "pending_reconciliation"}
            else None,
            "bar_timestamp": row.bar_timestamp,
            "created_at": row.created_at,
        }
        for row in rows
    ]


@router.get("/dashboard")
async def dashboard(
    alpaca: AlpacaClient,
    engine: ActiveEngine,
    user_id: CurrentUserId,
) -> dict[str, Any]:
    portfolio_snapshot = await engine.portfolio_snapshot()

    def read() -> dict[str, Any]:
        with _session_local()() as db:
            raw_connection = alpaca.connection_status()
            status = _build_engine_status(
                db, alpaca, engine, user_id, connection_status=raw_connection
            )
            recent_events = db.scalars(
                select(EventLog)
                .where(EventLog.user_id == user_id)
                .order_by(EventLog.created_at.desc())
                .limit(12)
            ).all()
            recent_signals = db.scalars(
                select(Signal)
                .where(Signal.user_id == user_id)
                .order_by(Signal.created_at.desc())
                .limit(8)
            ).all()
            strategy_names = dict(
                db.execute(
                    select(Strategy.id, Strategy.name).where(Strategy.owner_user_id == user_id)
                ).all()
            )
            return {
                "connection": _build_connection_payload(raw_connection),
                "portfolio": portfolio_snapshot,
                "engine": status,
                "events": [
                    {
                        "id": row.id,
                        "level": row.level,
                        "category": row.category,
                        "message": row.message,
                        "created_at": row.created_at,
                    }
                    for row in recent_events
                ],
                "signals": [
                    {
                        "id": row.id,
                        "symbol": row.symbol,
                        "strategy_id": row.strategy_id,
                        "strategy_name": strategy_names.get(row.strategy_id),
                        "action": row.action,
                        "price": row.price,
                        "reason": row.reason,
                        "status": row.status,
                        "created_at": row.created_at,
                    }
                    for row in recent_signals
                ],
                "fills": recent_fills(
                    db,
                    user_id,
                    account=order_state.account_scope(alpaca),
                    strategy_names=strategy_names,
                ),
            }

    return await asyncio.to_thread(read)


def recent_fills(
    db: Session,
    user_id: int,
    limit: int = 12,
    *,
    account: str | None = None,
    strategy_names: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Latest strategy fills with execution price, including bracket/OCO stop and take-profit legs."""
    names = (
        strategy_names
        if strategy_names is not None
        else dict(
            db.execute(
                select(Strategy.id, Strategy.name).where(Strategy.owner_user_id == user_id)
            ).all()
        )
    )
    statement = select(OrderRecord).where(
        OrderRecord.user_id == user_id,
        OrderRecord.strategy_id.is_not(None),
        OrderRecord.filled_qty > 0,
    )
    if account is not None:
        statement = statement.where(
            (OrderRecord.account_scope == account) | OrderRecord.account_scope.is_(None)
        )
    records = db.scalars(
        statement.order_by(
            func.coalesce(OrderRecord.execution_at, OrderRecord.submitted_at).desc(),
            OrderRecord.id.desc(),
        ).limit(limit)
    ).all()
    signals = {
        row.id: row
        for row in db.scalars(
            select(Signal).where(
                Signal.user_id == user_id,
                Signal.id.in_([record.signal_id for record in records if record.signal_id]),
            )
        ).all()
    }
    rows: list[dict[str, Any]] = []
    for record in records:
        signal = signals.get(record.signal_id) if record.signal_id else None
        opening = (
            signal is not None
            and signal.action in ("buy", "short")
            and record.side == ("sell" if signal.action == "short" else "buy")
        )
        kind = "entry" if opening else exit_kind(record, signal)
        rows.append(
            {
                "order_id": record.id,
                "parent_order_id": order_state.parent_id(record),
                "signal_id": record.signal_id,
                "strategy_id": record.strategy_id,
                "status": record.status,
                "requested_qty": record.qty,
                "account_confirmed": bool(record.account_scope),
                "time_confirmed": bool(
                    record.execution_at or order_state.order_data(record).get("filled_at")
                ),
                "filled_at": fill_time(record),
                "symbol": record.symbol,
                "side": record.side,
                "qty": record.filled_qty,
                "price": record.filled_avg_price,
                "kind": kind,
                "label": "开仓" if opening else EXIT_LABELS[kind],
                "strategy_name": (
                    names.get(record.strategy_id, record.strategy_id)
                    if record.strategy_id is not None
                    else None
                ),
            }
        )
    return sorted(rows, key=lambda row: row["filled_at"], reverse=True)[:limit]


# ----- outbound webhook alert channels & cross-page alert banner -------------


@router.get("/alerts/channels", response_model=list[AlertChannelRead])
def list_alert_channels(
    db: DbSession,
    user_id: CurrentUserId,
) -> list[AlertChannel]:
    return list(
        db.scalars(
            select(AlertChannel)
            .where(AlertChannel.user_id == user_id)
            .order_by(AlertChannel.created_at.desc())
        ).all()
    )


@router.post("/alerts/channels", response_model=AlertChannelRead, status_code=201)
def create_alert_channel(
    payload: AlertChannelCreate,
    db: DbSession,
    user_id: CurrentUserId,
) -> AlertChannel:
    try:
        validated_url = validate_webhook_url(payload.webhook_url)
    except WebhookUrlError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    settings = get_settings()
    token = (payload.bearer_token or "").strip()
    channel = AlertChannel(
        user_id=user_id,
        name=payload.name.strip(),
        channel_type=payload.channel_type,
        webhook_url_encrypted=encrypt_credential(validated_url, settings),
        url_preview=mask_webhook_url(validated_url),
        bearer_token_encrypted=encrypt_credential(token, settings) if token else None,
        has_bearer_token=bool(token),
        severity_filter=payload.severity_filter,
        enabled=payload.enabled,
        cooldown_seconds=payload.cooldown_seconds,
    )
    db.add(channel)
    db.commit()
    db.refresh(channel)
    return channel


@router.put("/alerts/channels/{channel_id}", response_model=AlertChannelRead)
def update_alert_channel(
    channel_id: str,
    payload: AlertChannelUpdate,
    db: DbSession,
    user_id: CurrentUserId,
) -> AlertChannel:
    channel = db.scalar(
        select(AlertChannel).where(
            AlertChannel.id == channel_id,
            AlertChannel.user_id == user_id,
        )
    )
    if channel is None:
        raise HTTPException(status_code=404, detail="告警通道不存在")
    settings = get_settings()
    if payload.name is not None:
        channel.name = payload.name.strip()
    if payload.channel_type is not None:
        channel.channel_type = payload.channel_type
    if payload.webhook_url is not None and payload.webhook_url.strip():
        try:
            validated_url = validate_webhook_url(payload.webhook_url)
        except WebhookUrlError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        channel.webhook_url_encrypted = encrypt_credential(validated_url, settings)
        channel.url_preview = mask_webhook_url(validated_url)
    if payload.clear_bearer_token:
        channel.bearer_token_encrypted = None
        channel.has_bearer_token = False
    elif payload.bearer_token is not None and payload.bearer_token.strip():
        channel.bearer_token_encrypted = encrypt_credential(payload.bearer_token.strip(), settings)
        channel.has_bearer_token = True
    if payload.severity_filter is not None:
        channel.severity_filter = payload.severity_filter
    if payload.enabled is not None:
        channel.enabled = payload.enabled
    if payload.cooldown_seconds is not None:
        channel.cooldown_seconds = payload.cooldown_seconds
    channel.updated_at = utcnow()
    db.commit()
    db.refresh(channel)
    return channel


@router.delete("/alerts/channels/{channel_id}", status_code=204)
def delete_alert_channel(
    channel_id: str,
    db: DbSession,
    user_id: CurrentUserId,
) -> Response:
    channel = db.scalar(
        select(AlertChannel).where(
            AlertChannel.id == channel_id,
            AlertChannel.user_id == user_id,
        )
    )
    if channel is None:
        raise HTTPException(status_code=404, detail="告警通道不存在")
    db.delete(channel)
    db.commit()
    return Response(status_code=204)


@router.post("/alerts/channels/{channel_id}/test", response_model=AlertTestResult)
async def test_alert_channel(
    channel_id: str,
    db: DbSession,
    user_id: CurrentUserId,
) -> dict[str, Any]:
    channel = db.scalar(
        select(AlertChannel).where(
            AlertChannel.id == channel_id,
            AlertChannel.user_id == user_id,
        )
    )
    if channel is None:
        raise HTTPException(status_code=404, detail="告警通道不存在")
    db.close()
    return await alert_dispatcher.send_test_alert(user_id, channel)


@router.get("/alerts/deliveries", response_model=list[AlertDeliveryRead])
def list_alert_deliveries(
    db: DbSession,
    user_id: CurrentUserId,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[AlertDelivery]:
    return list(
        db.scalars(
            select(AlertDelivery)
            .where(AlertDelivery.user_id == user_id)
            .order_by(AlertDelivery.created_at.desc(), AlertDelivery.id.desc())
            .limit(limit)
        ).all()
    )


@router.get("/alerts/active", response_model=ActiveAlertsRead)
def get_active_alerts(
    db: DbSession,
    runtime: OptionalActiveRuntime,
    user_id: CurrentUserId,
) -> dict[str, Any]:
    incidents = list(
        db.scalars(
            select(ExecutionIncident)
            .where(
                ExecutionIncident.user_id == user_id,
                ExecutionIncident.status == "active",
            )
            .order_by(ExecutionIncident.updated_at.desc())
        ).all()
    )
    items: list[ActiveAlertItem] = [
        ActiveAlertItem(
            id=f"incident:{inc.id}",
            severity="critical",
            category="quarantine",
            symbol=inc.symbol,
            message=f"{inc.symbol} 执行安全隔离：{inc.reason}",
            created_at=inc.updated_at or inc.created_at,
        )
        for inc in incidents
    ]
    engine_state = db.scalar(select(EngineState).where(EngineState.user_id == user_id))
    if (
        engine_state is not None
        and engine_state.status == "paused"
        and engine_state.reason
        and (
            "熔断" in engine_state.reason
            or "回撤" in engine_state.reason
            or "亏损" in engine_state.reason
        )
    ):
        items.append(
            ActiveAlertItem(
                id="engine:circuit_breaker",
                severity="critical",
                category="circuit_breaker",
                symbol=None,
                message=f"风险熔断已暂停新开仓：{engine_state.reason}",
                created_at=engine_state.updated_at,
            )
        )
    if runtime is not None and getattr(runtime.engine, "_connection_failure_active", False):
        items.append(
            ActiveAlertItem(
                id="broker:disconnect",
                severity="critical",
                category="broker_disconnect",
                symbol=None,
                message="券商连接异常，策略评估已自动跳过，请检查连接设置",
                created_at=utcnow(),
            )
        )
    return {"incident_count": len(incidents), "items": items}


async def websocket_endpoint(websocket: WebSocket, user_id: int) -> None:
    await websocket_manager.connect(websocket, user_id)
    try:
        manager = getattr(websocket.app.state, "runtime_manager", None)
        runtime = await manager.ensure(user_id) if manager else None
        await websocket.send_json(
            {
                "event": "connected",
                "data": {
                    "paper": bool(getattr(runtime.alpaca, "paper", True)) if runtime else True
                },
            }
        )
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        await websocket_manager.disconnect(websocket)
    except Exception:
        await websocket_manager.disconnect(websocket)
