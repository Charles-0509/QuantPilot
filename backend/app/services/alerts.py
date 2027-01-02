from __future__ import annotations

import asyncio
import html
import ipaddress
import logging
import socket
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

import httpx
from sqlalchemy import select

from app.config import Settings, get_settings
from app.database import SessionLocal
from app.models import AlertChannel, AlertDelivery, utcnow
from app.services.credentials import CredentialDecryptionError, decrypt_credential
from app.services.websocket import websocket_manager

logger = logging.getLogger(__name__)

WEBHOOK_TIMEOUT_SECONDS = 5.0
MAX_DELIVERY_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = (0.5, 1.5, 3.0)
_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_BLOCKED_HOSTNAMES = frozenset({"localhost", "localhost.localdomain"})
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")


class WebhookUrlError(ValueError):
    """Raised when a webhook URL fails scheme, host, or SSRF IP checks."""


def _assert_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
        or (isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NET)
    ):
        raise WebhookUrlError("Webhook 地址禁止指向私有、回环或链路本地网络")


def validate_webhook_url(raw_url: str, *, resolve_dns: bool = True) -> str:
    url = raw_url.strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("https", "http"):
        raise WebhookUrlError("Webhook 地址必须以 https:// 或 http:// 开头")
    if parsed.username or parsed.password:
        raise WebhookUrlError("Webhook 地址不允许包含内嵌凭据")
    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise WebhookUrlError("Webhook 地址缺少有效主机名")
    if hostname in _BLOCKED_HOSTNAMES or any(
        hostname.endswith(suffix) for suffix in _BLOCKED_SUFFIXES
    ):
        raise WebhookUrlError("Webhook 地址禁止指向本机或内网域名")

    try:
        literal_ip = ipaddress.ip_address(hostname)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        _assert_public_ip(literal_ip)
        return url

    if resolve_dns:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        try:
            addr_info = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise WebhookUrlError(f"无法解析 Webhook 主机名: {hostname}") from exc
        if not addr_info:
            raise WebhookUrlError(f"无法解析 Webhook 主机名: {hostname}")
        for entry in addr_info:
            sockaddr = entry[4]
            resolved_ip = ipaddress.ip_address(sockaddr[0])
            _assert_public_ip(resolved_ip)

    return url


def mask_webhook_url(raw_url: str) -> str:
    parsed = urlparse(raw_url.strip())
    tail = (parsed.path or "") + (f"?{parsed.query}" if parsed.query else "")
    suffix = tail[-4:] if len(tail) >= 8 else ""
    host = parsed.netloc
    return f"{parsed.scheme}://{host}/••••{suffix}"


def format_webhook_payload(
    channel_type: str,
    *,
    severity: str,
    category: str,
    message: str,
    symbol: str | None = None,
    timestamp: str,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    sev_label = {
        "critical": "CRITICAL",
        "error": "ERROR",
        "warning": "WARNING",
        "info": "INFO",
    }.get(severity, severity.upper())
    prefix = f"[QuantPilot {sev_label}]"
    sym_part = f" [{symbol}]" if symbol else ""
    headline = f"{prefix}{sym_part} {message}"

    if channel_type == "slack":
        return {
            "text": headline,
            "blocks": [
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f"*{prefix}{sym_part}*\n{message}\n`{category}` · `{timestamp}`",
                    },
                }
            ],
        }
    if channel_type == "discord":
        color = (
            0xFF5A65
            if severity in ("critical", "error")
            else (0xF2BD5C if severity == "warning" else 0x3DF6DE)
        )
        return {
            "content": headline,
            "embeds": [
                {
                    "title": f"QuantPilot {sev_label}{sym_part}",
                    "description": message,
                    "color": color,
                    "timestamp": timestamp,
                    "fields": [{"name": "类别", "value": category, "inline": True}],
                }
            ],
        }
    if channel_type == "telegram":
        safe_prefix = html.escape(f"{prefix}{sym_part}")
        safe_msg = html.escape(message)
        safe_cat = html.escape(category)
        return {
            "text": f"<b>{safe_prefix}</b>\n{safe_msg}\n<code>{safe_cat}</code>",
            "parse_mode": "HTML",
        }
    return {
        "event": "quantpilot.alert",
        "severity": severity,
        "category": category,
        "symbol": symbol,
        "message": message,
        "timestamp": timestamp,
        "details": details or {},
    }


def _severity_matches(severity_filter: str, severity: str) -> bool:
    if severity_filter == "all":
        return True
    return severity in ("critical", "error")


class AlertDispatcher:
    """Async non-blocking outbound webhook dispatcher with retry backoff and dedup."""

    def __init__(
        self,
        *,
        session_factory: Callable[[], Any] | None = None,
        settings_factory: Callable[[], Settings] | None = None,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
        backoff_seconds: tuple[float, ...] = RETRY_BACKOFF_SECONDS,
        resolve_dns: bool = True,
    ) -> None:
        self._session_factory = session_factory
        self._settings_factory = settings_factory
        self._client_factory = client_factory
        self._backoff_seconds = backoff_seconds
        self._resolve_dns = resolve_dns
        self._tasks: set[asyncio.Task[Any]] = set()
        self._dedup_lock = threading.Lock()
        self._dedup_seen: dict[tuple[int, str, str], float] = {}

    def _sessions(self):
        return self._session_factory or SessionLocal

    def _settings(self) -> Settings:
        return self._settings_factory() if self._settings_factory else get_settings()

    def _make_client(self) -> httpx.AsyncClient:
        if self._client_factory is not None:
            return self._client_factory()
        return httpx.AsyncClient(
            timeout=httpx.Timeout(WEBHOOK_TIMEOUT_SECONDS),
            follow_redirects=False,
        )

    def _is_in_cooldown(
        self, user_id: int, channel_id: str, dedup_key: str, cooldown_seconds: int
    ) -> bool:
        if cooldown_seconds <= 0 or not dedup_key:
            return False
        now = time.monotonic()
        key = (user_id, channel_id, dedup_key)
        with self._dedup_lock:
            last = self._dedup_seen.get(key)
            if last is not None and (now - last) < cooldown_seconds:
                return True
            self._dedup_seen[key] = now
            # Bound memory growth for stale dedup keys.
            if len(self._dedup_seen) > 2048:
                cutoff = now - 86400
                stale = [k for k, ts in self._dedup_seen.items() if ts < cutoff]
                for k in stale:
                    self._dedup_seen.pop(k, None)
            return False

    def clear_cooldowns(self) -> None:
        with self._dedup_lock:
            self._dedup_seen.clear()

    def schedule_alert(
        self,
        user_id: int,
        *,
        severity: str,
        category: str,
        message: str,
        symbol: str | None = None,
        details: dict[str, Any] | None = None,
        dedup_key: str | None = None,
    ) -> asyncio.Task[Any] | None:
        """Schedule alert dispatch outside any trading lock; never blocks caller."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        task = loop.create_task(
            self.dispatch_alert(
                user_id,
                severity=severity,
                category=category,
                message=message,
                symbol=symbol,
                details=details,
                dedup_key=dedup_key,
            )
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def dispatch_alert(
        self,
        user_id: int,
        *,
        severity: str,
        category: str,
        message: str,
        symbol: str | None = None,
        details: dict[str, Any] | None = None,
        dedup_key: str | None = None,
    ) -> None:
        timestamp = datetime.now(UTC).isoformat()
        try:
            await websocket_manager.broadcast(
                user_id,
                "alert",
                {
                    "severity": severity,
                    "category": category,
                    "symbol": symbol,
                    "message": message,
                    "timestamp": timestamp,
                },
            )
        except Exception:
            logger.exception("Failed to broadcast alert event over WebSocket")

        def _load_channels() -> list[AlertChannel]:
            with self._sessions()() as db:
                return list(
                    db.scalars(
                        select(AlertChannel).where(
                            AlertChannel.user_id == user_id,
                            AlertChannel.enabled.is_(True),
                        )
                    ).all()
                )

        try:
            channels = await asyncio.to_thread(_load_channels)
        except Exception:
            logger.exception("Failed to load alert channels for user %s", user_id)
            return

        effective_dedup = dedup_key or f"{category}:{symbol or ''}:{severity}"
        deliveries = [
            self._deliver_to_channel(
                user_id,
                channel,
                severity=severity,
                category=category,
                message=message,
                symbol=symbol,
                timestamp=timestamp,
                details=details,
                dedup_key=effective_dedup,
            )
            for channel in channels
            if _severity_matches(channel.severity_filter, severity)
        ]
        if deliveries:
            await asyncio.gather(*deliveries, return_exceptions=True)

    async def _deliver_to_channel(
        self,
        user_id: int,
        channel: AlertChannel,
        *,
        severity: str,
        category: str,
        message: str,
        symbol: str | None,
        timestamp: str,
        details: dict[str, Any] | None,
        dedup_key: str,
        skip_cooldown: bool = False,
        max_attempts: int = MAX_DELIVERY_ATTEMPTS,
    ) -> dict[str, Any]:
        if not skip_cooldown and self._is_in_cooldown(
            user_id, channel.id, dedup_key, channel.cooldown_seconds
        ):
            return {
                "ok": True,
                "suppressed": True,
                "http_status": None,
                "latency_ms": None,
                "error": None,
            }

        settings = self._settings()
        try:
            url = decrypt_credential(channel.webhook_url_encrypted, settings)
            bearer = (
                decrypt_credential(channel.bearer_token_encrypted, settings)
                if channel.bearer_token_encrypted
                else None
            )
        except CredentialDecryptionError as exc:
            await self._record_delivery(
                user_id=user_id,
                channel=channel,
                category=category,
                severity=severity,
                symbol=symbol,
                message=message,
                status="failed",
                http_status=None,
                latency_ms=None,
                attempts=1,
                error=str(exc),
            )
            return {"ok": False, "http_status": None, "latency_ms": None, "error": str(exc)}

        try:
            await asyncio.to_thread(validate_webhook_url, url, resolve_dns=self._resolve_dns)
        except WebhookUrlError as exc:
            await self._record_delivery(
                user_id=user_id,
                channel=channel,
                category=category,
                severity=severity,
                symbol=symbol,
                message=message,
                status="failed",
                http_status=None,
                latency_ms=None,
                attempts=1,
                error=str(exc),
            )
            return {"ok": False, "http_status": None, "latency_ms": None, "error": str(exc)}

        payload = format_webhook_payload(
            channel.channel_type,
            severity=severity,
            category=category,
            message=message,
            symbol=symbol,
            timestamp=timestamp,
            details=details,
        )
        headers = {"Content-Type": "application/json", "User-Agent": "QuantPilot-Alerts/1.0"}
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"

        last_status: int | None = None
        last_latency_ms: int | None = None
        last_error: str | None = None
        attempts_made = 0

        async with self._make_client() as client:
            for attempt in range(1, max_attempts + 1):
                attempts_made = attempt
                started = time.perf_counter()
                try:
                    response = await client.post(url, json=payload, headers=headers)
                    last_latency_ms = int((time.perf_counter() - started) * 1000)
                    last_status = response.status_code
                    if 200 <= response.status_code < 300:
                        await self._record_delivery(
                            user_id=user_id,
                            channel=channel,
                            category=category,
                            severity=severity,
                            symbol=symbol,
                            message=message,
                            status="sent",
                            http_status=last_status,
                            latency_ms=last_latency_ms,
                            attempts=attempts_made,
                            error=None,
                        )
                        return {
                            "ok": True,
                            "http_status": last_status,
                            "latency_ms": last_latency_ms,
                            "error": None,
                        }
                    last_error = f"HTTP {response.status_code}"
                    # Do not retry permanent 4xx client errors (except 429 rate-limit).
                    if 400 <= response.status_code < 500 and response.status_code != 429:
                        break
                except (httpx.TimeoutException, httpx.HTTPError, OSError) as exc:
                    last_latency_ms = int((time.perf_counter() - started) * 1000)
                    last_error = f"{type(exc).__name__}: {exc}"

                if attempt < max_attempts:
                    delay = self._backoff_seconds[min(attempt - 1, len(self._backoff_seconds) - 1)]
                    await asyncio.sleep(delay)

        await self._record_delivery(
            user_id=user_id,
            channel=channel,
            category=category,
            severity=severity,
            symbol=symbol,
            message=message,
            status="failed",
            http_status=last_status,
            latency_ms=last_latency_ms,
            attempts=attempts_made,
            error=last_error,
        )
        return {
            "ok": False,
            "http_status": last_status,
            "latency_ms": last_latency_ms,
            "error": last_error,
        }

    async def send_test_alert(self, user_id: int, channel: AlertChannel) -> dict[str, Any]:
        timestamp = datetime.now(UTC).isoformat()
        return await self._deliver_to_channel(
            user_id,
            channel,
            severity="info",
            category="test",
            message="QuantPilot 测试告警：Webhook 通道连接正常。",
            symbol=None,
            timestamp=timestamp,
            details={"test": True},
            dedup_key="",
            skip_cooldown=True,
            max_attempts=1,
        )

    async def _record_delivery(
        self,
        *,
        user_id: int,
        channel: AlertChannel,
        category: str,
        severity: str,
        symbol: str | None,
        message: str,
        status: str,
        http_status: int | None,
        latency_ms: int | None,
        attempts: int,
        error: str | None,
    ) -> None:
        def _write() -> None:
            with self._sessions()() as db:
                db.add(
                    AlertDelivery(
                        user_id=user_id,
                        channel_id=channel.id,
                        channel_name=channel.name,
                        channel_type=channel.channel_type,
                        event_category=category,
                        severity=severity,
                        symbol=symbol,
                        message=message,
                        status=status,
                        http_status=http_status,
                        latency_ms=latency_ms,
                        attempts=attempts,
                        error=error,
                        created_at=utcnow(),
                    )
                )
                db.commit()

        try:
            await asyncio.to_thread(_write)
        except Exception:
            logger.exception("Failed to record alert delivery log")

    async def shutdown(self) -> None:
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()


alert_dispatcher = AlertDispatcher()
