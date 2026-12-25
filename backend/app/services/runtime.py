from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from sqlalchemy import select

from app.config import Settings
from app.database import SessionLocal
from app.models import AuthUser, BrokerSettings, ConnectionConfig, Signal
from app.services.alpaca_service import AlpacaService
from app.services.broker_config import live_context
from app.services.broker_service import BrokerService
from app.services.credentials import CredentialDecryptionError, decrypt_credential
from app.services.engine import TradingEngine
from app.services.ibkr_service import IBKRService
from app.services.market_data import MarketDataRouter

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class UserRuntime:
    alpaca: BrokerService  # Compatibility name for the active broker adapter.
    engine: TradingEngine

    @property
    def broker(self):
        return self.alpaca

    async def replace_broker(self, client):
        was_started = self.engine._task is not None
        try:
            await self.engine.shutdown()
        finally:
            self.alpaca = client
            self.engine.alpaca = client
            self.engine.reset_connection()
            if was_started:
                await self.engine.start()


def build_ibkr(settings, saved):
    user_id = saved.user_id
    revision = saved.revision
    account_id = saved.ibkr_account_id
    expected_mode = saved.trading_mode

    def authorized():
        with SessionLocal() as db:
            current = db.get(BrokerSettings, user_id)
            return bool(
                current
                and current.broker == "ibkr"
                and current.revision == revision
                and current.ibkr_account_id == account_id
                and current.trading_mode == expected_mode
                and (
                    expected_mode == "paper"
                    or (
                        current.live_consent_at
                        and current.live_consent_context == live_context(current)
                    )
                )
            )

    def resolve(reference):
        if not reference:
            return ""
        client_id_expr = Signal.payload["client_order_id"].as_string()
        with SessionLocal() as db:
            matched = db.scalar(
                select(client_id_expr)
                .where(
                    Signal.user_id == user_id,
                    client_id_expr == reference,
                )
                .limit(1)
            )
        return matched or reference

    def resolve_batch(references):
        unique_refs = [ref for ref in dict.fromkeys(references) if ref]
        if not unique_refs:
            return {}
        client_id_expr = Signal.payload["client_order_id"].as_string()
        resolved: dict[str, str] = {}
        with SessionLocal() as db:
            for start in range(0, len(unique_refs), 900):
                chunk = unique_refs[start : start + 900]
                rows = db.scalars(
                    select(client_id_expr)
                    .where(
                        Signal.user_id == user_id,
                        client_id_expr.in_(chunk),
                    )
                    .distinct()
                ).all()
                for cid in rows:
                    if cid:
                        resolved[cid] = cid
        return resolved

    def attempted(reference):
        if not reference:
            return False
        started_at_expr = Signal.payload["ibkr_submission_started_at"].as_string()
        with SessionLocal() as db:
            found = db.scalar(
                select(Signal.id)
                .where(
                    Signal.user_id == user_id,
                    Signal.payload["client_order_id"].as_string() == reference,
                    started_at_expr.is_not(None),
                    started_at_expr != "",
                )
                .limit(1)
            )
        return found is not None

    return IBKRService(
        settings,
        gateway_url=saved.ibkr_gateway_url,
        account_id=account_id,
        trading_mode=expected_mode,
        verify_tls=saved.ibkr_verify_tls,
        authorization_guard=authorized,
        client_id_resolver=resolve,
        client_id_batch_resolver=resolve_batch,
        submission_attempted=attempted,
    )


def build_alpaca(settings, user_id: int) -> AlpacaService:
    # Environment credentials are retained as a backwards-compatible fallback
    # for the original administrator only. Web credentials always take priority.
    alpaca = AlpacaService(settings, use_env=user_id == 1)
    with SessionLocal() as db:
        saved = db.scalar(select(ConnectionConfig).where(ConnectionConfig.user_id == user_id))
        if saved is not None:
            try:
                alpaca.configure(
                    decrypt_credential(saved.api_key_cipher, settings),
                    decrypt_credential(saved.api_secret_cipher, settings),
                    feed=saved.data_feed,
                    source="web",
                    updated_at=saved.updated_at,
                )
            except (CredentialDecryptionError, ValueError):
                logger.warning(
                    "Stored Alpaca credentials for user %s could not be decrypted", user_id
                )
    return alpaca


def with_market_data(settings, user_id: int, broker_settings, client):
    """Use the user's Alpaca keys for bars and quotes when trading on IBKR."""
    if getattr(broker_settings, "market_data_source", "alpaca") != "alpaca":
        return client
    data = build_alpaca(settings, user_id)
    if not data.configured:
        logger.warning(
            "Alpaca market data selected but user %s has no Alpaca keys; using IBKR data", user_id
        )
        return client
    return MarketDataRouter(client, data)


class UserRuntimeManager:
    """Owns one selected broker client and engine per active QuantPilot user."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._runtimes: dict[int, UserRuntime] = {}
        self._lock = asyncio.Lock()

    def _build(self, user_id: int) -> UserRuntime:
        with SessionLocal() as db:
            broker_settings = db.get(BrokerSettings, user_id)
        if broker_settings is not None and broker_settings.broker == "ibkr":
            client = with_market_data(
                self.settings, user_id, broker_settings, build_ibkr(self.settings, broker_settings)
            )
            return UserRuntime(
                alpaca=client, engine=TradingEngine(self.settings, client, user_id=user_id)
            )
        alpaca = build_alpaca(self.settings, user_id)
        return UserRuntime(
            alpaca=alpaca, engine=TradingEngine(self.settings, alpaca, user_id=user_id)
        )

    async def ensure(self, user_id: int) -> UserRuntime:
        runtime = self._runtimes.get(user_id)
        if runtime is not None:
            return runtime
        async with self._lock:
            runtime = self._runtimes.get(user_id)
            if runtime is None:
                runtime = await asyncio.to_thread(self._build, user_id)
                self._runtimes[user_id] = runtime
                await runtime.engine.start()
        return runtime

    async def start(self) -> None:
        def _active_user_ids() -> list[int]:
            with SessionLocal() as db:
                return list(
                    db.scalars(select(AuthUser.id).where(AuthUser.is_active.is_(True))).all()
                )

        user_ids = await asyncio.to_thread(_active_user_ids)
        for user_id in user_ids:
            await self.ensure(user_id)

    async def disable(self, user_id: int) -> None:
        async with self._lock:
            runtime = self._runtimes.pop(user_id, None)
        if runtime is not None:
            await runtime.engine.pause("账户已被管理员停用", cancel_orders=True)
            await runtime.engine.shutdown()

    async def shutdown(self) -> None:
        async with self._lock:
            runtimes = list(self._runtimes.values())
            self._runtimes.clear()
        for runtime in runtimes:
            await runtime.engine.shutdown()
