from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import httpx
import pytest
from app.api import (
    create_alert_channel,
    delete_alert_channel,
    get_active_alerts,
    list_alert_channels,
    list_alert_deliveries,
    update_alert_channel,
)
from app.config import Settings
from app.database import Base
from app.models import AlertChannel, AlertDelivery, EngineState, ExecutionIncident
from app.schemas import AlertChannelCreate, AlertChannelRead, AlertChannelUpdate
from app.services.alerts import (
    AlertDispatcher,
    WebhookUrlError,
    format_webhook_payload,
    mask_webhook_url,
    validate_webhook_url,
)
from app.services.credentials import encrypt_credential
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1/hook",
        "https://localhost/hook",
        "https://10.0.0.5/hook",
        "https://169.254.169.254/latest/meta-data",
        "https://192.168.1.10/hook",
        "https://100.64.0.1/hook",
        "https://[::1]/hook",
        "https://[::ffff:127.0.0.1]/hook",
        "https://service.internal/hook",
        "https://printer.local/hook",
        "ftp://hooks.slack.com/services/a/b/c",
        "https://user:pass@hooks.slack.com/services/a/b/c",
    ],
)
def test_validate_webhook_url_blocks_ssrf_targets(bad_url: str) -> None:
    with pytest.raises(WebhookUrlError):
        validate_webhook_url(bad_url, resolve_dns=False)


def test_validate_webhook_url_blocks_dns_resolving_to_private_ip(monkeypatch) -> None:
    def fake_getaddrinfo(_host, _port, type=0):
        return [(2, 1, 6, "", ("127.0.0.1", 443))]

    monkeypatch.setattr("app.services.alerts.socket.getaddrinfo", fake_getaddrinfo)
    with pytest.raises(WebhookUrlError, match="私有|回环"):
        validate_webhook_url("https://rebind.example.com/hook", resolve_dns=True)


def test_mask_webhook_url_never_exposes_secret_path() -> None:
    secret_url = "https://hooks.slack.com/services/T123456/B789012/SUPERSECRETTOKEN9999"
    masked = mask_webhook_url(secret_url)
    assert "SUPERSECRETTOKEN" not in masked
    assert masked.startswith("https://hooks.slack.com/")
    assert masked.endswith("9999")


def test_format_webhook_payload_for_all_presets() -> None:
    slack = format_webhook_payload(
        "slack",
        severity="critical",
        category="quarantine",
        symbol="SPY",
        message="SPY 进入安全隔离",
        timestamp="2026-07-15T00:00:00+00:00",
    )
    assert "SPY" in slack["text"] and slack["blocks"]

    discord = format_webhook_payload(
        "discord",
        severity="critical",
        category="circuit_breaker",
        message="触发单日亏损熔断",
        timestamp="2026-07-15T00:00:00+00:00",
    )
    assert discord["embeds"][0]["color"] == 0xFF5A65

    telegram = format_webhook_payload(
        "telegram",
        severity="warning",
        category="order_timeout",
        symbol="QQQ",
        message="订单超时 <test>",
        timestamp="2026-07-15T00:00:00+00:00",
    )
    assert telegram["parse_mode"] == "HTML"
    assert "&lt;test&gt;" in telegram["text"]

    custom = format_webhook_payload(
        "custom",
        severity="critical",
        category="broker_disconnect",
        message="连接断开",
        timestamp="2026-07-15T00:00:00+00:00",
        details={"error_type": "TimeoutError"},
    )
    assert custom["event"] == "quantpilot.alert"
    assert custom["details"]["error_type"] == "TimeoutError"


def test_dispatcher_retries_500_deduplicates_and_filters_severity(tmp_path, monkeypatch) -> None:
    db_path = tmp_path / "alerts.db"
    engine = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    settings = Settings(_env_file=None, investor_db_path=str(db_path))

    ws_events: list[tuple[int, str, dict]] = []

    async def fake_broadcast(user_id: int, event: str, data: dict) -> None:
        ws_events.append((user_id, event, data))

    monkeypatch.setattr("app.services.alerts.websocket_manager.broadcast", fake_broadcast)

    attempts = 0
    seen_auth: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        seen_auth.append(request.headers.get("Authorization"))
        if attempts < 3:
            return httpx.Response(500, text="temporary failure")
        return httpx.Response(200, json={"ok": True})

    transport = httpx.MockTransport(handler)
    dispatcher = AlertDispatcher(
        session_factory=session_factory,
        settings_factory=lambda: settings,
        client_factory=lambda: httpx.AsyncClient(transport=transport, follow_redirects=False),
        backoff_seconds=(0.0, 0.0, 0.0),
        resolve_dns=False,
    )

    try:
        secret_url = "https://93.184.216.34/webhook/secret-token-xyz"
        with session_factory() as db:
            ch = AlertChannel(
                user_id=1,
                name="Slack 值班",
                channel_type="slack",
                webhook_url_encrypted=encrypt_credential(secret_url, settings),
                url_preview=mask_webhook_url(secret_url),
                bearer_token_encrypted=encrypt_credential("my-bearer-secret", settings),
                has_bearer_token=True,
                severity_filter="critical",
                enabled=True,
                cooldown_seconds=300,
            )
            db.add(ch)
            db.commit()

        # Info event should NOT be delivered to critical-only channel, but still broadcasts WS
        asyncio.run(
            dispatcher.dispatch_alert(
                1,
                severity="info",
                category="broker_reconnect",
                message="连接恢复",
            )
        )
        assert attempts == 0
        assert len(ws_events) == 1 and ws_events[0][1] == "alert"

        # Critical event retries twice on 500 then succeeds on attempt 3
        asyncio.run(
            dispatcher.dispatch_alert(
                1,
                severity="critical",
                category="quarantine",
                symbol="SPY",
                message="SPY 进入安全隔离",
                dedup_key="quarantine:SPY",
            )
        )
        assert attempts == 3
        assert seen_auth == ["Bearer my-bearer-secret"] * 3

        # Duplicate critical event within cooldown is suppressed
        asyncio.run(
            dispatcher.dispatch_alert(
                1,
                severity="critical",
                category="quarantine",
                symbol="SPY",
                message="SPY 进入安全隔离",
                dedup_key="quarantine:SPY",
            )
        )
        assert attempts == 3

        with session_factory() as db:
            deliveries = db.scalars(select(AlertDelivery)).all()
            assert len(deliveries) == 1
            assert deliveries[0].status == "sent"
            assert deliveries[0].http_status == 200
            assert deliveries[0].attempts == 3
            assert deliveries[0].symbol == "SPY"
    finally:
        engine.dispose()


def test_alert_channel_crud_encryption_isolation_and_active_alerts(tmp_path, monkeypatch) -> None:
    db_path = tmp_path / "alerts-crud.db"
    engine = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    settings = Settings(_env_file=None, investor_db_path=str(db_path))

    monkeypatch.setattr("app.api.get_settings", lambda: settings)
    monkeypatch.setattr(
        "app.api.validate_webhook_url",
        lambda url, **_kw: validate_webhook_url(url, resolve_dns=False),
    )

    try:
        with session_factory() as db:
            # SSRF URL rejected with HTTP 422
            with pytest.raises(HTTPException) as ssrf_exc:
                create_alert_channel(
                    AlertChannelCreate(
                        name="Bad",
                        channel_type="custom",
                        webhook_url="http://127.0.0.1:8080/steal",
                    ),
                    db=db,
                    user_id=1,
                )
            assert ssrf_exc.value.status_code == 422

            # Create valid public channel
            created = create_alert_channel(
                AlertChannelCreate(
                    name="值班告警",
                    channel_type="discord",
                    webhook_url="https://93.184.216.34/api/webhooks/123456/TOPSECRETABCD",
                    bearer_token="secret-tok",
                    severity_filter="all",
                    cooldown_seconds=60,
                ),
                db=db,
                user_id=1,
            )
            assert "TOPSECRET" not in created.webhook_url_encrypted
            assert "secret-tok" not in (created.bearer_token_encrypted or "")
            serialized = AlertChannelRead.model_validate(created).model_dump()
            assert "TOPSECRET" not in str(serialized)
            assert serialized["has_bearer_token"] is True

            # User 2 cannot list, update, or delete user 1's channel
            assert list_alert_channels(db=db, user_id=2) == []
            with pytest.raises(HTTPException) as other_upd:
                update_alert_channel(
                    created.id, AlertChannelUpdate(enabled=False), db=db, user_id=2
                )
            assert other_upd.value.status_code == 404
            with pytest.raises(HTTPException) as other_del:
                delete_alert_channel(created.id, db=db, user_id=2)
            assert other_del.value.status_code == 404

            # Active alerts returns active incidents + circuit breaker + broker disconnect
            db.add(
                ExecutionIncident(
                    user_id=1,
                    symbol="NVDA",
                    status="active",
                    reason="超卖冲突",
                    created_at=datetime.now(UTC),
                    updated_at=datetime.now(UTC),
                )
            )
            db.add(
                EngineState(
                    user_id=1,
                    status="paused",
                    reason="触发单日亏损熔断 3.5%",
                )
            )
            db.commit()

            class _FakeRuntime:
                class _FakeEngine:
                    _connection_failure_active = True

                engine = _FakeEngine()

            active = get_active_alerts(
                db=db,
                runtime=_FakeRuntime(),  # type: ignore[arg-type]
                user_id=1,
            )
            assert active["incident_count"] == 1
            categories = {item.category for item in active["items"]}
            assert categories == {"quarantine", "circuit_breaker", "broker_disconnect"}

            assert list_alert_deliveries(db=db, user_id=1) == []
            delete_alert_channel(created.id, db=db, user_id=1)
            assert list_alert_channels(db=db, user_id=1) == []
    finally:
        engine.dispose()
