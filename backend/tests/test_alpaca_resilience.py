from __future__ import annotations

import asyncio
import queue
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
import requests
import websockets
from alpaca.common.exceptions import APIError
from alpaca.data.live import StockDataStream
from alpaca.trading.stream import TradingStream
from app.config import Settings
from app.services.alpaca_service import (
    AlpacaAmbiguousOrderError,
    AlpacaCircuitOpenError,
    AlpacaService,
    AlpacaServiceError,
    AlpacaTransientError,
    _TimeoutSession,
)
from app.services.engine import TradingEngine


class FakeClock:
    def __init__(self) -> None:
        self.value = 100.0

    def monotonic(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


def local_settings(tmp_path: Path, **overrides) -> Settings:
    values = {
        "investor_db_path": str(tmp_path / "investor.db"),
        "alpaca_retry_base_seconds": 0,
        **overrides,
    }
    return Settings(_env_file=None, **values)


def attached_service(
    tmp_path: Path,
    trading,
    historical=None,
    *,
    clock: FakeClock | None = None,
    sleeps: list[float] | None = None,
    **settings_overrides,
) -> AlpacaService:
    fake_clock = clock or FakeClock()
    sleep_calls = sleeps if sleeps is not None else []
    service = AlpacaService(
        local_settings(tmp_path, **settings_overrides),
        use_env=False,
        monotonic=fake_clock.monotonic,
        sleep=sleep_calls.append,
        jitter=lambda _low, high: high,
    )
    service.configured = True
    service.trading = trading
    service.historical = historical or object()
    return service


def api_error(status: int, *, retry_after: str | None = None) -> APIError:
    response = requests.Response()
    response.status_code = status
    response._content = b'{"code": 10000, "message": "safe"}'
    response.url = "https://paper-api.alpaca.markets/v2/test"
    if retry_after is not None:
        response.headers["Retry-After"] = retry_after
    return APIError(response.text, requests.HTTPError(response=response))


@pytest.mark.parametrize("cycle", [False, True])
def test_option_chain_follows_long_pagination_and_rejects_cycles(tmp_path, cycle):
    def get_page(request):
        index = int(request.page_token or 0)
        return {
            "option_contracts": [{"symbol": str(index)}],
            "next_page_token": str(index + 1) if index < 10 else ("1" if cycle else None),
        }

    broker = attached_service(tmp_path, SimpleNamespace(get_option_contracts=get_page))
    day = datetime(2026, 12, 18, tzinfo=UTC).date()

    def load():
        return broker.get_option_contracts(
            "SPY", right="call", expiration_gte=day, expiration_lte=day
        )

    if cycle:
        with pytest.raises(RuntimeError, match="分页重复"):
            load()
    else:
        assert [c["symbol"] for c in load()] == [str(n) for n in range(11)]


def test_position_lookup_does_not_mistake_generic_404_or_wrong_symbol_for_flat(tmp_path):
    class Trading:
        def get_open_position(self, symbol):
            raise api_error(404)

    client = Trading()
    service = attached_service(tmp_path, client)
    with pytest.raises(APIError):
        service.get_position_qty("AAA")
    missing = api_error(404)
    missing = APIError('{"message":"position does not exist","code":40410000}', missing._http_error)
    client.get_open_position = lambda symbol: (_ for _ in ()).throw(missing)
    assert service.get_position_qty("AAA") == 0
    client.get_open_position = lambda symbol: {"symbol": "BBB", "qty": "55"}
    with pytest.raises(RuntimeError):
        service.get_position_qty("AAA")


def test_sdk_parent_details_request_nested_preserves_held_sibling_without_parent_id(tmp_path):
    from uuid import uuid4

    from alpaca.trading.models import Order
    from app.services.engine import TradingEngine
    from app.services.execution_scope import protection_coverage

    parent_id, stop_id, take_id = [str(uuid4()) for _ in range(3)]
    stamp = "2025-04-01T15:30:00Z"
    base = dict(
        created_at=stamp,
        updated_at=stamp,
        submitted_at=stamp,
        symbol="AAA",
        qty="1",
        time_in_force="gtc",
        order_class="bracket",
        extended_hours=False,
    )
    take = dict(
        **base,
        id=take_id,
        client_order_id="tp",
        type="limit",
        side="sell",
        status="new",
        filled_qty="0",
    )
    stop = dict(
        **base,
        id=stop_id,
        client_order_id="sl",
        type="stop",
        side="sell",
        status="held",
        filled_qty="0",
    )

    class Trading:
        def get_order_by_id(self, order_id, filter):
            assert order_id == parent_id and filter.nested
            return Order(
                **base,
                id=parent_id,
                client_order_id="qp-b-entry",
                side="buy",
                type="market",
                status="filled",
                filled_qty="1",
                legs=[take, stop],
            )

    snapshot = attached_service(tmp_path, Trading()).get_order_by_id(parent_id)
    assert not snapshot["legs"][1].get("parent_order_id")
    flat = TradingEngine._flatten_orders([snapshot])
    assert len(flat) == 3 and flat[2]["parent_order_id"] == parent_id
    assert TradingEngine._reserved_sell_qty(flat, "AAA") == 1
    rows = protection_coverage(
        {("s", "AAA"): 1}, flat, {parent_id: "entry"}, {parent_id: "s"}, {"s": True}
    )
    assert rows[0]["protected_qty"] == 1 and rows[0]["status"] == "protected"


def test_timeout_session_applies_default_and_preserves_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[object] = []

    def fake_request(_self, _method, _url, **kwargs):
        captured.append(kwargs.get("timeout"))
        return requests.Response()

    monkeypatch.setattr(requests.Session, "request", fake_request)
    session = _TimeoutSession(5, 12)

    session.request("GET", "https://example.test")
    session.request("GET", "https://example.test", timeout=2)

    assert captured == [(5, 12), 2]


def test_configure_installs_bounded_sessions_and_disables_sdk_retry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class OldSession:
        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            self.closed = True

    class FakeHistorical:
        def __init__(self, _key: str, _secret: str):
            self._session = OldSession()
            self._retry = 3

    class FakeTrading:
        def __init__(self, _key: str, _secret: str, *, paper: bool):
            self.paper = paper
            self._session = OldSession()
            self._retry = 3

    monkeypatch.setattr("app.services.alpaca_service.StockHistoricalDataClient", FakeHistorical)
    monkeypatch.setattr("app.services.alpaca_service.TradingClient", FakeTrading)
    service = AlpacaService(local_settings(tmp_path), use_env=False)

    service.configure("paper-key", "paper-secret")

    assert isinstance(service.trading._session, _TimeoutSession)
    assert service.trading._session._default_timeout == (5.0, 6.0)
    assert service.historical._session._default_timeout == (5.0, 45.0)
    assert service.trading._retry == 0
    assert service.historical._retry == 0


def test_read_retries_are_bounded_and_short_cache_is_single_flight(tmp_path: Path) -> None:
    class FakeTrading:
        def __init__(self) -> None:
            self.calls = 0
            self.remaining_failures = 2

        def get_account(self):
            self.calls += 1
            if self.remaining_failures:
                self.remaining_failures -= 1
                raise requests.exceptions.SSLError("credential-secret-must-not-leak")
            return {"status": "ACTIVE", "equity": "100000"}

    clock = FakeClock()
    fake = FakeTrading()
    service = attached_service(
        tmp_path,
        fake,
        clock=clock,
        alpaca_retry_attempts=3,
        alpaca_retry_base_seconds=0.5,
    )

    first = service.get_account()
    first["status"] = "MUTATED"
    second = service.get_account()

    assert fake.calls == 3
    assert second["status"] == "ACTIVE"
    clock.advance(6)
    service.get_account()
    assert fake.calls == 4


@pytest.mark.parametrize(
    "failure",
    [
        requests.exceptions.ConnectTimeout("connect timeout"),
        api_error(429, retry_after="2"),
        api_error(503),
    ],
)
def test_timeout_rate_limit_and_5xx_are_retried(failure: Exception, tmp_path: Path) -> None:
    class FakeTrading:
        def __init__(self) -> None:
            self.calls = 0

        def get_account(self):
            self.calls += 1
            if self.calls == 1:
                raise failure
            return {"status": "ACTIVE"}

    sleeps: list[float] = []
    fake = FakeTrading()
    service = attached_service(
        tmp_path,
        fake,
        sleeps=sleeps,
        alpaca_retry_attempts=2,
        alpaca_retry_base_seconds=0.5,
    )

    assert service.get_account()["status"] == "ACTIVE"
    assert fake.calls == 2
    if AlpacaService._http_status(failure) == 429:
        assert sleeps == [2.0]


def test_authentication_error_is_not_retried_or_leaked(tmp_path: Path) -> None:
    class FakeTrading:
        def __init__(self) -> None:
            self.calls = 0

        def get_account(self):
            self.calls += 1
            raise api_error(401)

    fake = FakeTrading()
    service = attached_service(tmp_path, fake, alpaca_retry_attempts=3)

    with pytest.raises(Exception) as captured:
        service.get_account()

    assert fake.calls == 1
    assert "认证失败" in str(captured.value)
    assert "paper-api.alpaca.markets" not in str(captured.value)
    status = service.connection_status()
    assert status["state"] == "degraded"
    assert status["last_error_category"] == "authentication"


def test_account_positions_open_orders_and_clock_each_use_short_cache(tmp_path: Path) -> None:
    class FakeTrading:
        def __init__(self) -> None:
            self.calls = {"account": 0, "positions": 0, "orders": 0, "clock": 0}

        def get_account(self):
            self.calls["account"] += 1
            return {"status": "ACTIVE"}

        def get_all_positions(self):
            self.calls["positions"] += 1
            return []

        def get_orders(self, *, filter):
            self.calls["orders"] += 1
            return []

        def get_clock(self):
            self.calls["clock"] += 1
            return {"is_open": True}

    fake = FakeTrading()
    service = attached_service(tmp_path, fake)

    for _ in range(2):
        service.get_account()
        service.get_positions()
        service.get_orders("open")
        service.get_clock()

    assert fake.calls == {"account": 1, "positions": 1, "orders": 1, "clock": 1}


def test_recent_bar_windows_cover_weekends_holidays_and_daily_warmup() -> None:
    assert AlpacaService._recent_window_days("5Min", 300) >= 17
    assert AlpacaService._recent_window_days("15Min", 300) >= 30
    assert AlpacaService._recent_window_days("1Day", 300) >= 500


def test_recent_bars_filter_extended_hours_keep_each_symbol_latest_and_cache(
    tmp_path: Path,
) -> None:
    local_times = pd.DatetimeIndex(
        [
            "2026-07-14 09:00:00-04:00",
            "2026-07-14 09:30:00-04:00",
            "2026-07-14 15:30:00-04:00",
            "2026-07-14 16:00:00-04:00",
        ]
    ).tz_convert("UTC")

    def symbol_frame(offset: float) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "open": [offset + value for value in (1, 2, 3, 4)],
                "high": [offset + value for value in (2, 3, 4, 5)],
                "low": [offset + value for value in (0, 1, 2, 3)],
                "close": [offset + value for value in (1.5, 2.5, 3.5, 4.5)],
                "volume": [100, 200, 300, 400],
            },
            index=local_times,
        )

    combined = pd.concat(
        {"SPY": symbol_frame(0), "QQQ": symbol_frame(100)},
        names=["symbol", "timestamp"],
    )

    class Response:
        df = combined

    class FakeHistorical:
        def __init__(self) -> None:
            self.calls = 0
            self.requests = []

        def get_stock_bars(self, request):
            self.calls += 1
            self.requests.append(request)
            return Response()

    historical = FakeHistorical()
    service = attached_service(tmp_path, object(), historical)

    first = service.recent_bars(["SPY", "QQQ"], "15Min", bars=2)
    second = service.recent_bars(["SPY", "QQQ"], "15Min", bars=2)

    assert historical.calls == 1
    assert historical.requests[0].limit is None
    for symbol in ("SPY", "QQQ"):
        assert list(first[symbol].index.tz_convert("America/New_York").strftime("%H:%M")) == [
            "09:30",
            "15:30",
        ]
        assert second[symbol].equals(first[symbol])


def test_failed_market_data_operation_forces_real_probe_instead_of_recent_cache(
    tmp_path: Path,
) -> None:
    index = pd.date_range("2026-07-14 14:00", periods=3, freq="15min", tz="UTC")
    frame = pd.DataFrame(
        {
            "open": [1, 2, 3],
            "high": [2, 3, 4],
            "low": [0, 1, 2],
            "close": [1, 2, 3],
            "volume": [10, 10, 10],
        },
        index=index,
    )

    class Response:
        df = frame

    class FakeHistorical:
        def __init__(self) -> None:
            self.calls = 0
            self.fail = False

        def get_stock_bars(self, _request):
            self.calls += 1
            if self.fail:
                raise requests.exceptions.ConnectionError("data down")
            return Response()

    historical = FakeHistorical()
    service = attached_service(
        tmp_path,
        object(),
        historical,
        alpaca_retry_attempts=1,
        alpaca_circuit_failure_threshold=3,
    )
    service.recent_bars(["SPY"], "15Min", bars=2)
    historical.fail = True
    with pytest.raises(AlpacaTransientError):
        service.get_bars(
            ["SPY"],
            "15Min",
            datetime(2026, 7, 14, 0, 0, tzinfo=UTC),
            datetime(2026, 7, 15, 0, 0, tzinfo=UTC),
        )
    historical.fail = False

    service.recent_bars(["SPY"], "15Min", bars=2)

    assert historical.calls == 3
    assert service.connection_status()["health"]["failed_operations"] == []


def test_one_hour_uses_regular_session_thirty_minute_buckets(tmp_path: Path) -> None:
    index = pd.DatetimeIndex(
        [
            "2026-07-14 09:00:00-04:00",
            "2026-07-14 09:30:00-04:00",
            "2026-07-14 10:00:00-04:00",
            "2026-07-14 10:30:00-04:00",
            "2026-07-14 15:30:00-04:00",
        ]
    ).tz_convert("UTC")
    frame = pd.DataFrame(
        {
            "open": [90, 100, 101, 102, 110],
            "high": [91, 103, 104, 105, 112],
            "low": [89, 99, 100, 101, 109],
            "close": [90, 102, 103, 104, 111],
            "volume": [10, 20, 30, 40, 50],
        },
        index=index,
    )

    class Response:
        df = frame

    class FakeHistorical:
        def __init__(self) -> None:
            self.request = None

        def get_stock_bars(self, request):
            self.request = request
            return Response()

    historical = FakeHistorical()
    service = attached_service(tmp_path, object(), historical)
    result = service.get_bars(
        ["SPY"],
        "1Hour",
        datetime(2026, 7, 14, 0, 0, tzinfo=UTC),
        datetime(2026, 7, 15, 0, 0, tzinfo=UTC),
    )["SPY"]

    assert historical.request.timeframe.amount == 30
    assert list(result.index.tz_convert("America/New_York").strftime("%H:%M")) == [
        "09:30",
        "15:30",
    ]
    assert result.iloc[0].to_dict() == {
        "open": 100.0,
        "high": 104.0,
        "low": 99.0,
        "close": 103.0,
        "volume": 50.0,
    }


def test_early_close_calendar_keeps_final_hour_and_completes_daily_bar(
    tmp_path: Path,
) -> None:
    et = ZoneInfo("America/New_York")
    index = pd.date_range(
        "2026-11-27 09:30:00",
        "2026-11-27 12:30:00",
        freq="30min",
        tz=et,
    ).tz_convert("UTC")
    frame = pd.DataFrame(
        {
            "open": range(100, 107),
            "high": range(101, 108),
            "low": range(99, 106),
            "close": range(100, 107),
            "volume": [100] * 7,
        },
        index=index,
    )

    class Response:
        df = frame

    class FakeHistorical:
        def get_stock_bars(self, _request):
            return Response()

    class FakeTrading:
        def get_calendar(self, filters):
            assert filters.start <= datetime(2026, 11, 27).date() <= filters.end
            return [
                SimpleNamespace(
                    date=datetime(2026, 11, 27).date(),
                    close=datetime(2026, 11, 27, 13, 0, tzinfo=et),
                )
            ]

    service = attached_service(tmp_path, FakeTrading(), FakeHistorical())
    start = datetime(2026, 11, 27, 13, 0, tzinfo=UTC)
    end = datetime(2026, 11, 27, 18, 5, tzinfo=UTC)
    hourly = service.get_bars(["SPY"], "1Hour", start, end)["SPY"]
    daily = service.get_bars(["SPY"], "1Day", start, end)["SPY"]

    assert list(hourly.index.tz_convert(et).strftime("%H:%M")) == [
        "09:30",
        "10:30",
        "11:30",
        "12:30",
    ]
    now_et = datetime(2026, 11, 27, 13, 1, tzinfo=et)
    assert len(TradingEngine._completed_bars(hourly, "1Hour", now_et)) == 4
    assert len(TradingEngine._completed_bars(daily, "1Day", now_et)) == 1


def test_daily_bars_are_aggregated_only_from_regular_thirty_minute_volume(
    tmp_path: Path,
) -> None:
    index = pd.DatetimeIndex(
        [
            "2026-07-14 04:00:00-04:00",
            "2026-07-14 09:30:00-04:00",
            "2026-07-14 10:00:00-04:00",
            "2026-07-14 15:30:00-04:00",
            "2026-07-14 16:00:00-04:00",
            "2026-07-14 19:30:00-04:00",
            "2026-07-15 09:30:00-04:00",
        ]
    ).tz_convert("UTC")
    frame = pd.DataFrame(
        {
            "open": [50, 100, 102, 104, 105, 250, 106],
            "high": [200, 103, 105, 106, 300, 350, 108],
            "low": [10, 99, 101, 103, 20, 200, 105],
            "close": [150, 102, 104, 105, 250, 300, 107],
            "volume": [9000, 100, 200, 300, 8000, 7000, 400],
        },
        index=index,
    )

    class Response:
        df = frame

    class FakeHistorical:
        def __init__(self) -> None:
            self.request = None

        def get_stock_bars(self, request):
            self.request = request
            return Response()

    historical = FakeHistorical()
    service = attached_service(tmp_path, object(), historical)
    result = service.get_bars(
        ["SPY"],
        "1Day",
        datetime(2026, 7, 13, tzinfo=UTC),
        datetime(2026, 7, 15, 17, 0, tzinfo=UTC),
    )["SPY"]

    assert historical.request.timeframe.amount == 30
    assert len(result) == 1
    assert result.index[0].tz_convert("America/New_York").date().isoformat() == "2026-07-14"
    assert result.iloc[0].to_dict() == {
        "open": 100.0,
        "high": 106.0,
        "low": 99.0,
        "close": 105.0,
        "volume": 600.0,
    }


def test_regular_hour_and_daily_bars_aggregate_trades_and_volume_weighted_vwap(
    tmp_path: Path,
) -> None:
    index = pd.DatetimeIndex(
        [
            "2026-07-14 09:30:00-04:00",
            "2026-07-14 10:00:00-04:00",
            "2026-07-14 15:30:00-04:00",
        ]
    ).tz_convert("UTC")
    frame = pd.DataFrame(
        {
            "open": [100.0, 102.0, 104.0],
            "high": [103.0, 105.0, 107.0],
            "low": [99.0, 101.0, 103.0],
            "close": [102.0, 104.0, 106.0],
            "volume": [100.0, 300.0, 600.0],
            "trades": [10.0, 25.0, 40.0],
            "vwap": [101.0, 103.0, 105.0],
        },
        index=index,
    )

    class Response:
        df = frame

    class FakeHistorical:
        def get_stock_bars(self, _request):
            return Response()

    service = attached_service(tmp_path, object(), FakeHistorical())
    start = datetime(2026, 7, 14, 0, 0, tzinfo=UTC)
    end = datetime(2026, 7, 15, 0, 0, tzinfo=UTC)

    hourly = service.get_bars(["SPY"], "1Hour", start, end)["SPY"]
    daily = service.get_bars(["SPY"], "1Day", start, end)["SPY"]

    assert len(hourly) == 2
    assert hourly.iloc[0].to_dict() == {
        "open": 100.0,
        "high": 105.0,
        "low": 99.0,
        "close": 104.0,
        "volume": 400.0,
        "trades": 35.0,
        "vwap": pytest.approx((101.0 * 100.0 + 103.0 * 300.0) / 400.0),
    }
    assert hourly.iloc[1].to_dict() == {
        "open": 104.0,
        "high": 107.0,
        "low": 103.0,
        "close": 106.0,
        "volume": 600.0,
        "trades": 40.0,
        "vwap": pytest.approx(105.0),
    }

    assert len(daily) == 1
    assert daily.iloc[0].to_dict() == {
        "open": 100.0,
        "high": 107.0,
        "low": 99.0,
        "close": 106.0,
        "volume": 1000.0,
        "trades": 75.0,
        "vwap": pytest.approx((101.0 * 100.0 + 103.0 * 300.0 + 105.0 * 600.0) / 1000.0),
    }


def test_regular_hour_and_daily_bars_zero_volume_vwap_fallback_and_missing_volume(
    tmp_path: Path,
) -> None:
    index = pd.DatetimeIndex(
        [
            "2026-07-14 09:30:00-04:00",
            "2026-07-14 10:00:00-04:00",
            "2026-07-14 15:30:00-04:00",
        ]
    ).tz_convert("UTC")
    zero_vol_frame = pd.DataFrame(
        {
            "open": [100.0, 102.0, 104.0],
            "high": [103.0, 105.0, 107.0],
            "low": [99.0, 101.0, 103.0],
            "close": [102.0, 104.0, 106.0],
            "volume": [0.0, 0.0, 0.0],
            "trades": [0.0, 0.0, 0.0],
            "vwap": [101.5, 103.5, 105.5],
        },
        index=index,
    )

    class Response:
        df = zero_vol_frame

    class FakeHistorical:
        def get_stock_bars(self, _request):
            return Response()

    service = attached_service(tmp_path, object(), FakeHistorical())
    start = datetime(2026, 7, 14, 0, 0, tzinfo=UTC)
    end = datetime(2026, 7, 15, 0, 0, tzinfo=UTC)

    hourly = service.get_bars(["SPY"], "1Hour", start, end)["SPY"]
    daily = service.get_bars(["SPY"], "1Day", start, end)["SPY"]

    assert hourly.iloc[0]["volume"] == 0.0
    assert hourly.iloc[0]["vwap"] == 103.5
    assert daily.iloc[0]["volume"] == 0.0
    assert daily.iloc[0]["vwap"] == 105.5

    no_volume_frame = zero_vol_frame.drop(columns=["volume"])
    end_ts = pd.Timestamp(end)
    hourly_no_vol = service._aggregate_regular_hour_bars(no_volume_frame)
    daily_no_vol = service._aggregate_regular_daily_bars(no_volume_frame, end_ts)

    assert hourly_no_vol.iloc[0]["volume"] == 0.0
    assert hourly_no_vol.iloc[0]["vwap"] == 103.5
    assert daily_no_vol.iloc[0]["volume"] == 0.0
    assert daily_no_vol.iloc[0]["vwap"] == 105.5


def test_regular_hour_and_daily_bars_empty_result_columns(
    tmp_path: Path,
) -> None:
    index = pd.DatetimeIndex(["2026-07-14 09:30:00-04:00"]).tz_convert("UTC")
    frame = pd.DataFrame(
        {
            "open": [100.0],
            "high": [103.0],
            "low": [99.0],
            "close": [102.0],
            "volume": [100.0],
            "trades": [5.0],
            "vwap": [101.0],
            "extra": [42.0],
        },
        index=index,
    )

    class Response:
        df = frame

    class FakeHistorical:
        def get_stock_bars(self, _request):
            return Response()

    service = attached_service(tmp_path, object(), FakeHistorical())
    start = datetime(2026, 7, 14, 0, 0, tzinfo=UTC)
    end = datetime(2026, 7, 15, 0, 0, tzinfo=UTC)

    hourly_via_api = service.get_bars(["SPY"], "1Hour", start, end)["SPY"]
    daily_via_api = service.get_bars(["SPY"], "1Day", start, end)["SPY"]

    expected_standard = ["open", "high", "low", "close", "volume", "trades", "vwap"]
    assert hourly_via_api.empty
    assert list(hourly_via_api.columns) == expected_standard
    assert daily_via_api.empty
    assert list(daily_via_api.columns) == expected_standard

    hourly_direct = service._aggregate_regular_hour_bars(frame)
    daily_direct = service._aggregate_regular_daily_bars(frame, pd.Timestamp(end))

    assert hourly_direct.empty
    assert list(hourly_direct.columns) == expected_standard + ["extra"]
    assert daily_direct.empty
    assert list(daily_direct.columns) == expected_standard


def test_recent_daily_cache_is_fifteen_minutes_and_refreshes_incrementally(
    tmp_path: Path,
) -> None:
    index = pd.DatetimeIndex(
        [
            "2026-07-14 09:30:00-04:00",
            "2026-07-14 15:30:00-04:00",
        ]
    ).tz_convert("UTC")
    frame = pd.DataFrame(
        {
            "open": [100, 104],
            "high": [103, 106],
            "low": [99, 103],
            "close": [102, 105],
            "volume": [100, 300],
        },
        index=index,
    )

    class Response:
        df = frame

    class FakeHistorical:
        def __init__(self) -> None:
            self.requests = []

        def get_stock_bars(self, request):
            self.requests.append(request)
            return Response()

    clock = FakeClock()
    historical = FakeHistorical()
    service = attached_service(tmp_path, object(), historical, clock=clock)

    first = service.recent_bars(["SPY"], "1Day", bars=300)
    clock.advance(100)
    second = service.recent_bars(["SPY"], "1Day", bars=300)
    clock.advance(901)
    third = service.recent_bars(["SPY"], "1Day", bars=300)

    assert service.settings.alpaca_daily_bars_cache_seconds >= 900
    assert len(historical.requests) == 2
    assert second["SPY"].equals(first["SPY"])
    assert third["SPY"].equals(first["SPY"])
    assert historical.requests[1].start > historical.requests[0].start


def test_concurrent_cached_reads_only_call_upstream_once(tmp_path: Path) -> None:
    class FakeTrading:
        def __init__(self) -> None:
            self.calls = 0

        def get_account(self):
            self.calls += 1
            time.sleep(0.02)
            return {"status": "ACTIVE"}

    fake = FakeTrading()
    service = attached_service(tmp_path, fake)
    barrier = threading.Barrier(6)
    results: list[dict] = []

    def worker() -> None:
        barrier.wait()
        results.append(service.get_account())

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for thread in threads:
        thread.start()
    barrier.wait()
    for thread in threads:
        thread.join(timeout=2)

    assert len(results) == 5
    assert fake.calls == 1


def test_connection_status_is_memory_only(tmp_path: Path) -> None:
    class ExplodingTrading:
        def get_account(self):
            raise AssertionError("connection_status performed network I/O")

    service = attached_service(tmp_path, ExplodingTrading())

    status = service.connection_status()

    assert status["configured"] is True
    assert status["connected"] is False
    assert status["state"] == "unknown"
    assert status["health"]["trading"]["last_success_at"] is None


def test_circuit_opens_fast_and_recovers_with_one_half_open_probe(tmp_path: Path) -> None:
    class FakeTrading:
        def __init__(self) -> None:
            self.calls = 0
            self.healthy = False

        def get_clock(self):
            self.calls += 1
            if not self.healthy:
                raise requests.exceptions.ConnectionError("network down")
            return {"is_open": True}

    clock = FakeClock()
    fake = FakeTrading()
    service = attached_service(
        tmp_path,
        fake,
        clock=clock,
        alpaca_retry_attempts=1,
        alpaca_circuit_failure_threshold=2,
        alpaca_circuit_recovery_seconds=10,
    )

    with pytest.raises(AlpacaTransientError):
        service.get_clock()
    with pytest.raises(AlpacaTransientError):
        service.get_clock()
    assert fake.calls == 2
    with pytest.raises(AlpacaCircuitOpenError):
        service.get_clock()
    assert fake.calls == 2
    assert service.connection_status()["connected"] is False

    fake.healthy = True
    clock.advance(10)
    assert service.get_clock()["is_open"] is True
    assert fake.calls == 3
    assert service.connection_status()["health"]["trading"]["state"] == "closed"


def test_open_circuit_does_not_serve_short_cache_as_fresh(tmp_path: Path) -> None:
    class FakeTrading:
        def get_account(self):
            return {"status": "ACTIVE"}

        def get_clock(self):
            raise requests.exceptions.ConnectionError("down")

    service = attached_service(
        tmp_path,
        FakeTrading(),
        alpaca_retry_attempts=1,
        alpaca_circuit_failure_threshold=1,
    )
    service.get_account()
    with pytest.raises(AlpacaTransientError):
        service.get_clock()

    with pytest.raises(AlpacaCircuitOpenError):
        service.get_account()


def test_half_open_non_network_error_does_not_stick_probe_forever(tmp_path: Path) -> None:
    class FakeTrading:
        def __init__(self) -> None:
            self.calls = 0

        def get_clock(self):
            self.calls += 1
            if self.calls == 1:
                raise requests.exceptions.ConnectionError("down")
            if self.calls == 2:
                raise ValueError("bad response model")
            return {"is_open": True}

    clock = FakeClock()
    fake = FakeTrading()
    service = attached_service(
        tmp_path,
        fake,
        clock=clock,
        alpaca_retry_attempts=1,
        alpaca_circuit_failure_threshold=1,
        alpaca_circuit_recovery_seconds=10,
    )
    with pytest.raises(AlpacaTransientError):
        service.get_clock()
    clock.advance(10)
    with pytest.raises(AlpacaServiceError):
        service.get_clock()

    assert service.get_clock()["is_open"] is True
    assert fake.calls == 3


def test_trading_and_data_circuits_are_independent(tmp_path: Path) -> None:
    class FakeTrading:
        def get_clock(self):
            raise requests.exceptions.ConnectionError("trading down")

    class QuoteResponse(dict):
        pass

    class FakeHistorical:
        def __init__(self) -> None:
            self.calls = 0

        def get_stock_latest_quote(self, _request):
            self.calls += 1
            return QuoteResponse(SPY={"ask_price": 100})

    historical = FakeHistorical()
    service = attached_service(
        tmp_path,
        FakeTrading(),
        historical,
        alpaca_retry_attempts=1,
        alpaca_circuit_failure_threshold=1,
    )

    with pytest.raises(AlpacaTransientError):
        service.get_clock()
    assert service.get_latest_quotes(["SPY"])["SPY"]["ask_price"] == 100
    assert historical.calls == 1


def test_data_circuit_degrades_composite_connection_state(tmp_path: Path) -> None:
    class FakeTrading:
        def get_account(self):
            return {"status": "ACTIVE"}

    class FakeHistorical:
        def get_stock_latest_quote(self, _request):
            raise requests.exceptions.ConnectionError("data down")

    service = attached_service(
        tmp_path,
        FakeTrading(),
        FakeHistorical(),
        alpaca_retry_attempts=1,
        alpaca_circuit_failure_threshold=1,
    )
    service.get_account()
    with pytest.raises(AlpacaTransientError):
        service.get_latest_quotes(["SPY"])

    status = service.connection_status()
    assert status["state"] == "circuit_open"
    assert status["connected"] is False
    assert status["last_error_category"] == "connection"


def test_later_success_does_not_immediately_hide_open_orders_failure(tmp_path: Path) -> None:
    class FakeTrading:
        def get_account(self):
            return {"status": "ACTIVE"}

        def get_orders(self, *, filter):
            raise requests.exceptions.ConnectionError("orders unavailable")

        def get_clock(self):
            return {"is_open": True}

    service = attached_service(
        tmp_path,
        FakeTrading(),
        alpaca_retry_attempts=1,
        alpaca_circuit_failure_threshold=3,
        alpaca_circuit_recovery_seconds=30,
    )
    service.get_account()
    with pytest.raises(AlpacaTransientError):
        service.get_orders("open")
    service.get_clock()

    status = service.connection_status()
    assert status["state"] == "degraded"
    assert status["consecutive_failures"] == 1
    assert status["last_error_category"] == "connection"


def test_same_operation_success_immediately_clears_degraded_state(tmp_path: Path) -> None:
    class FakeTrading:
        def __init__(self) -> None:
            self.calls = 0

        def get_clock(self):
            self.calls += 1
            if self.calls == 1:
                raise requests.exceptions.ConnectionError("temporary")
            return {"is_open": True}

    service = attached_service(
        tmp_path,
        FakeTrading(),
        alpaca_retry_attempts=1,
        alpaca_circuit_failure_threshold=3,
    )
    with pytest.raises(AlpacaTransientError):
        service.get_clock()
    assert service.connection_status()["state"] == "degraded"

    assert service.get_clock()["is_open"] is True
    assert service.connection_status()["state"] == "connected"


def test_order_transport_failure_recovers_by_client_id_without_resubmit(tmp_path: Path) -> None:
    class FakeTrading:
        def __init__(self) -> None:
            self.submits = 0
            self.lookups = 0

        def submit_order(self, *, order_data):
            self.submits += 1
            raise requests.exceptions.SSLError("response was lost")

        def get_order_by_client_id(self, client_id: str):
            self.lookups += 1
            return {"id": "alpaca-order", "client_order_id": client_id, "status": "accepted"}

    fake = FakeTrading()
    service = attached_service(tmp_path, fake)

    order = service.submit_entry_order(
        symbol="SPY",
        qty=1,
        notional=None,
        order_type="market",
        time_in_force="day",
        client_order_id="qp-deterministic-id",
    )

    assert order["id"] == "alpaca-order"
    assert fake.submits == 1
    assert fake.lookups == 1


def test_order_ambiguity_never_blindly_reposts(tmp_path: Path) -> None:
    class FakeTrading:
        def __init__(self) -> None:
            self.submits = 0
            self.lookups = 0

        def submit_order(self, *, order_data):
            self.submits += 1
            raise requests.exceptions.ReadTimeout("response was lost")

        def get_order_by_client_id(self, _client_id: str):
            self.lookups += 1
            raise api_error(404)

    fake = FakeTrading()
    service = attached_service(tmp_path, fake, alpaca_retry_attempts=3)

    with pytest.raises(AlpacaAmbiguousOrderError) as captured:
        service.submit_exit_order("SPY", 1, "qp-exit-id")

    assert captured.value.client_order_id == "qp-exit-id"
    assert fake.submits == 1
    assert fake.lookups == 3
    assert "response was lost" not in str(captured.value)


def test_duplicate_order_lookup_transport_failure_stays_ambiguous(tmp_path: Path) -> None:
    class FakeTrading:
        def __init__(self) -> None:
            self.submits = 0
            self.lookups = 0

        def submit_order(self, *, order_data):
            self.submits += 1
            raise api_error(422)

        def get_order_by_client_id(self, _client_id: str):
            self.lookups += 1
            raise requests.exceptions.ConnectionError("lookup unavailable")

    fake = FakeTrading()
    service = attached_service(tmp_path, fake, alpaca_retry_attempts=2)

    with pytest.raises(AlpacaAmbiguousOrderError):
        service.submit_exit_order("SPY", 1, "qp-duplicate-id")

    assert fake.submits == 1
    assert fake.lookups == 2


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (
            {"id": "order-1", "client_order_id": "qp-id"},
            {"id": "order-1", "client_order_id": "qp-id"},
        ),
        (api_error(404), None),
    ],
)
def test_public_client_order_lookup_distinguishes_found_and_confirmed_404(
    response, expected, tmp_path: Path
) -> None:
    class FakeTrading:
        def get_order_by_client_id(self, _client_id: str):
            if isinstance(response, Exception):
                raise response
            return response

    service = attached_service(tmp_path, FakeTrading())

    assert service.get_order_by_client_id("qp-id") == expected


def test_public_client_order_lookup_transport_failure_never_returns_none(
    tmp_path: Path,
) -> None:
    class FakeTrading:
        def __init__(self) -> None:
            self.calls = 0

        def get_order_by_client_id(self, _client_id: str):
            self.calls += 1
            raise requests.exceptions.ConnectionError("lookup unavailable")

    fake = FakeTrading()
    service = attached_service(tmp_path, fake, alpaca_retry_attempts=2)

    with pytest.raises(AlpacaTransientError):
        service.get_order_by_client_id("qp-id")

    assert fake.calls == 2


@pytest.mark.parametrize("resolved_order", [{"id": "order-1"}, None])
def test_definite_client_order_lookup_clears_ambiguous_submit_health(
    resolved_order, tmp_path: Path
) -> None:
    class FakeTrading:
        def __init__(self) -> None:
            self.lookups = 0

        def submit_order(self, *, order_data):
            raise requests.exceptions.ReadTimeout("submit response lost")

        def get_order_by_client_id(self, client_order_id: str):
            self.lookups += 1
            if self.lookups <= 3 or resolved_order is None:
                raise api_error(404)
            return {**resolved_order, "client_order_id": client_order_id}

    fake = FakeTrading()
    service = attached_service(tmp_path, fake, alpaca_retry_attempts=3)
    with pytest.raises(AlpacaAmbiguousOrderError):
        service.submit_exit_order("SPY", 1, "qp-ambiguous")
    assert any(
        item["operation"] == "submit_order"
        for item in service.connection_status()["health"]["failed_operations"]
    )

    assert service.get_order_by_client_id("qp-ambiguous") == (
        {**resolved_order, "client_order_id": "qp-ambiguous"}
        if resolved_order is not None
        else None
    )
    assert not any(
        item["operation"] == "submit_order"
        for item in service.connection_status()["health"]["failed_operations"]
    )


async def test_dead_stream_threads_are_detected_and_same_symbols_can_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    created: list[object] = []

    class DeadStream:
        def __init__(self, *_args, **_kwargs):
            created.append(self)

        def subscribe_bars(self, *_args) -> None:
            pass

        def subscribe_trade_updates(self, *_args) -> None:
            pass

        def run(self) -> None:
            return

        def stop(self) -> None:
            pass

    monkeypatch.setattr("app.services.alpaca_service.StockDataStream", DeadStream)
    monkeypatch.setattr("app.services.alpaca_service.TradingStream", DeadStream)
    service = attached_service(tmp_path, object())

    await service.start_streams(["SPY"], lambda _payload: None, lambda _payload: None)
    for thread in service._stream_threads:
        thread.join(timeout=1)
    assert service.streams_healthy() is False

    await service.start_streams(["SPY"], lambda _payload: None, lambda _payload: None)

    assert len(created) == 4
    await service.start_streams([], lambda _payload: None, lambda _payload: None)
    assert service._stream_symbols == ()
    assert service._stream_threads == []


async def test_stream_callbacks_are_dispatched_to_fastapi_main_loop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class CallbackStream:
        def __init__(self, *_args, **_kwargs):
            self.handler = None

        def subscribe_bars(self, handler, *_symbols) -> None:
            self.handler = handler

        def subscribe_trade_updates(self, handler) -> None:
            self.handler = handler

        def run(self) -> None:
            asyncio.run(self.handler({"symbol": "SPY"}))

        def stop(self) -> None:
            pass

    monkeypatch.setattr("app.services.alpaca_service.StockDataStream", CallbackStream)
    monkeypatch.setattr("app.services.alpaca_service.TradingStream", CallbackStream)
    service = attached_service(tmp_path, object())
    main_loop = asyncio.get_running_loop()
    main_thread = threading.get_ident()
    callback_contexts: list[tuple[asyncio.AbstractEventLoop, int]] = []
    received = asyncio.Event()

    async def callback(_payload) -> None:
        callback_contexts.append((asyncio.get_running_loop(), threading.get_ident()))
        if len(callback_contexts) == 2:
            received.set()

    await service.start_streams(["SPY"], callback, callback)
    await asyncio.wait_for(received.wait(), timeout=2)

    assert all(loop is main_loop for loop, _thread in callback_contexts)
    assert all(thread == main_thread for _loop, thread in callback_contexts)
    service.stop_streams()


def test_slow_recent_bars_and_calendar_do_not_block_quotes_account_or_liquidation(
    tmp_path: Path,
) -> None:
    et = ZoneInfo("America/New_York")
    index = pd.DatetimeIndex(
        [
            "2026-07-14 09:30:00-04:00",
            "2026-07-14 15:30:00-04:00",
        ]
    ).tz_convert("UTC")
    frame = pd.DataFrame(
        {
            "open": [100.0, 104.0],
            "high": [103.0, 106.0],
            "low": [99.0, 103.0],
            "close": [102.0, 105.0],
            "volume": [100.0, 300.0],
        },
        index=index,
    )

    class Response:
        df = frame

    bars_entered = threading.Event()
    release_bars = threading.Event()
    calendar_entered = threading.Event()
    release_calendar = threading.Event()

    class FakeHistorical:
        def get_stock_bars(self, _request):
            bars_entered.set()
            assert release_bars.wait(timeout=2.0), "bars fetch was never released"
            return Response()

        def get_stock_latest_quote(self, _request):
            return {"SPY": {"ask_price": 105.0}}

    class FakeTrading:
        def get_calendar(self, filters):
            calendar_entered.set()
            assert release_calendar.wait(timeout=2.0), "calendar lookup was never released"
            return [
                SimpleNamespace(
                    date=datetime(2026, 7, 14).date(),
                    close=datetime(2026, 7, 14, 16, 0, tzinfo=et),
                )
            ]

        def get_account(self):
            return {"status": "ACTIVE"}

        def close_all_positions(self, *, cancel_orders: bool):
            assert cancel_orders is True
            return [{"symbol": "SPY", "status": 200}]

    service = attached_service(tmp_path, FakeTrading(), FakeHistorical())
    bars_result: list[dict[str, pd.DataFrame]] = []
    bars_errors: list[BaseException] = []

    def fetch_bars() -> None:
        try:
            bars_result.append(service.recent_bars(["SPY"], "1Day", bars=2))
        except BaseException as exc:
            bars_errors.append(exc)

    bars_thread = threading.Thread(target=fetch_bars)
    bars_thread.start()
    try:
        assert bars_entered.wait(timeout=1.0)
        # While recent_bars is blocked in get_stock_bars, quotes, account, and
        # emergency liquidation must all complete without waiting.
        assert service.get_latest_quotes(["SPY"])["SPY"]["ask_price"] == 105.0
        assert service.get_account()["status"] == "ACTIVE"
        assert service.close_all_positions()[0]["symbol"] == "SPY"

        release_bars.set()
        assert calendar_entered.wait(timeout=1.0)
        # While recent_bars is blocked in _ensure_calendar_closes, concurrent
        # data and trading operations must still complete without waiting.
        assert service.get_latest_quotes(["SPY"])["SPY"]["ask_price"] == 105.0
        assert service.get_account_fresh()["status"] == "ACTIVE"
        assert service.close_all_positions()[0]["symbol"] == "SPY"
    finally:
        release_bars.set()
        release_calendar.set()
        bars_thread.join(timeout=2.0)

    assert not bars_errors
    assert len(bars_result) == 1
    assert len(bars_result[0]["SPY"]) == 1


def test_emergency_liquidation_runs_while_order_recovery_is_sleeping(
    tmp_path: Path,
) -> None:
    recovery_sleeping = threading.Event()
    release_sleep = threading.Event()
    submit_errors: list[BaseException] = []

    def blocking_sleep(_delay: float) -> None:
        recovery_sleeping.set()
        assert release_sleep.wait(timeout=2.0), "recovery sleep was never released"

    class FakeTrading:
        def submit_order(self, *, order_data):
            raise requests.exceptions.ReadTimeout("submit response lost")

        def get_order_by_client_id(self, _client_id: str):
            raise api_error(404)

        def close_all_positions(self, *, cancel_orders: bool):
            assert cancel_orders is True
            return [{"symbol": "SPY", "status": 200}]

    service = AlpacaService(
        local_settings(tmp_path, alpaca_retry_attempts=2, alpaca_retry_base_seconds=0.5),
        use_env=False,
        sleep=blocking_sleep,
        jitter=lambda _low, high: high,
    )
    service.configured = True
    service.trading = FakeTrading()
    service.historical = object()

    def submit_worker() -> None:
        try:
            service.submit_exit_order("SPY", 1, "qp-slow-recovery")
        except BaseException as exc:
            submit_errors.append(exc)

    thread = threading.Thread(target=submit_worker)
    thread.start()
    try:
        assert recovery_sleeping.wait(timeout=1.0)
        liquidated = service.close_all_positions()
        assert liquidated == [{"symbol": "SPY", "status": 200}]
    finally:
        release_sleep.set()
        thread.join(timeout=2.0)

    assert len(submit_errors) == 1
    assert isinstance(submit_errors[0], AlpacaAmbiguousOrderError)


def test_refresh_session_only_closes_calling_thread_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    thread_a_inflight = threading.Event()
    release_thread_a = threading.Event()
    used_sessions: dict[str, list[requests.Session]] = {"a": [], "b": []}
    closed_sessions: list[requests.Session] = []
    closed_lock = threading.Lock()
    original_close = requests.Session.close

    def fake_request(self, _method, url, **_kwargs):
        if "thread-a" in url:
            used_sessions["a"].append(self)
            thread_a_inflight.set()
            assert release_thread_a.wait(timeout=2.0)
            with closed_lock:
                assert self not in closed_sessions
        else:
            used_sessions["b"].append(self)
        return requests.Response()

    def tracking_close(self):
        with closed_lock:
            closed_sessions.append(self)
        return original_close(self)

    monkeypatch.setattr(requests.Session, "request", fake_request)
    monkeypatch.setattr(requests.Session, "close", tracking_close)

    timeout_session = _TimeoutSession(5.0, 6.0)
    trading = SimpleNamespace(_session=timeout_session)
    service = attached_service(tmp_path, trading)

    errors: list[BaseException] = []

    def worker_a() -> None:
        try:
            trading._session.request("GET", "https://example.test/thread-a")
        except BaseException as exc:
            errors.append(exc)

    thread_a = threading.Thread(target=worker_a)
    thread_a.start()
    try:
        assert thread_a_inflight.wait(timeout=1.0)
        # Thread B uses its own session and refreshes it while Thread A is in flight.
        trading._session.request("GET", "https://example.test/thread-b-1")
        service._refresh_session("trading")
        trading._session.request("GET", "https://example.test/thread-b-2")

        assert trading._session is timeout_session
        assert len(used_sessions["a"]) == 1
        assert len(used_sessions["b"]) == 2
        assert used_sessions["b"][0] is not used_sessions["a"][0]
        assert used_sessions["b"][1] is not used_sessions["b"][0]
        with closed_lock:
            assert used_sessions["b"][0] in closed_sessions
            assert used_sessions["a"][0] not in closed_sessions
    finally:
        release_thread_a.set()
        thread_a.join(timeout=2.0)

    assert not errors
    timeout_session.close()


def test_invalidate_trading_cache_prevents_stale_inflight_read_from_repopulating_cache(
    tmp_path: Path,
) -> None:
    read_started = threading.Event()
    release_read = threading.Event()

    class FakeTrading:
        def __init__(self) -> None:
            self.calls = 0

        def get_account(self):
            self.calls += 1
            if self.calls == 1:
                read_started.set()
                assert release_read.wait(timeout=2.0)
                return {"status": "STALE", "equity": "100"}
            return {"status": "FRESH", "equity": "200"}

    fake = FakeTrading()
    service = attached_service(tmp_path, fake)
    first_result: list[dict] = []

    thread = threading.Thread(target=lambda: first_result.append(service.get_account()))
    thread.start()
    try:
        assert read_started.wait(timeout=1.0)
        service._invalidate_trading_cache()
    finally:
        release_read.set()
        thread.join(timeout=2.0)

    assert first_result == [{"status": "STALE", "equity": "100"}]
    # Cache must NOT have been repopulated by the pre-invalidation read.
    second = service.get_account()
    assert second == {"status": "FRESH", "equity": "200"}
    assert fake.calls == 2


def test_clear_configuration_prevents_stale_inflight_read_from_populating_cache(
    tmp_path: Path,
) -> None:
    read_started = threading.Event()
    release_read = threading.Event()

    class FakeTrading:
        def get_account(self):
            read_started.set()
            assert release_read.wait(timeout=2.0)
            return {"status": "OLD_CONFIG"}

    service = attached_service(tmp_path, FakeTrading())
    results: list[dict] = []

    thread = threading.Thread(target=lambda: results.append(service.get_account()))
    thread.start()
    try:
        assert read_started.wait(timeout=1.0)
        service.clear_configuration()
    finally:
        release_read.set()
        thread.join(timeout=2.0)

    assert results == [{"status": "OLD_CONFIG"}]
    assert service._trading_cache == {}


def test_concurrent_recent_bars_coalesces_same_key_and_parallelizes_distinct_keys(
    tmp_path: Path,
) -> None:
    index = pd.DatetimeIndex(
        [
            "2026-07-14 09:30:00-04:00",
            "2026-07-14 15:30:00-04:00",
        ]
    ).tz_convert("UTC")
    frame = pd.DataFrame(
        {
            "open": [100.0, 104.0],
            "high": [103.0, 106.0],
            "low": [99.0, 103.0],
            "close": [102.0, 105.0],
            "volume": [100.0, 300.0],
        },
        index=index,
    )

    class Response:
        df = frame

    spy_started = threading.Event()
    qqq_started = threading.Event()

    class FakeHistorical:
        def __init__(self) -> None:
            self.calls_lock = threading.Lock()
            self.calls: dict[tuple[str, ...], int] = {}

        def get_stock_bars(self, request):
            symbols = tuple(request.symbol_or_symbols)
            with self.calls_lock:
                self.calls[symbols] = self.calls.get(symbols, 0) + 1
            if symbols == ("SPY",):
                spy_started.set()
                # Proves QQQ runs concurrently with SPY rather than serializing.
                assert qqq_started.wait(timeout=2.0)
            elif symbols == ("QQQ",):
                qqq_started.set()
                assert spy_started.wait(timeout=2.0)
            return Response()

    historical = FakeHistorical()
    service = attached_service(tmp_path, object(), historical)
    barrier = threading.Barrier(4)
    spy_results: list[dict[str, pd.DataFrame]] = []
    qqq_results: list[dict[str, pd.DataFrame]] = []
    errors: list[BaseException] = []

    def worker(symbol: str, out: list[dict[str, pd.DataFrame]]) -> None:
        try:
            barrier.wait(timeout=2.0)
            out.append(service.recent_bars([symbol], "15Min", bars=2))
        except BaseException as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=worker, args=("SPY", spy_results)),
        threading.Thread(target=worker, args=("SPY", spy_results)),
        threading.Thread(target=worker, args=("SPY", spy_results)),
        threading.Thread(target=worker, args=("QQQ", qqq_results)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3.0)

    assert not errors
    assert len(spy_results) == 3
    assert len(qqq_results) == 1
    assert historical.calls == {("SPY",): 1, ("QQQ",): 1}


def test_concurrency_micro_benchmark_five_operations_complete_in_parallel(
    tmp_path: Path,
) -> None:
    et = ZoneInfo("America/New_York")
    index = pd.DatetimeIndex(
        [
            "2026-07-14 09:30:00-04:00",
            "2026-07-14 15:30:00-04:00",
        ]
    ).tz_convert("UTC")
    frame = pd.DataFrame(
        {
            "open": [100.0, 104.0],
            "high": [103.0, 106.0],
            "low": [99.0, 103.0],
            "close": [102.0, 105.0],
            "volume": [100.0, 300.0],
        },
        index=index,
    )

    class Response:
        df = frame

    class FakeHistorical:
        def get_stock_bars(self, _request):
            time.sleep(0.20)
            return Response()

        def get_stock_latest_quote(self, _request):
            time.sleep(0.05)
            return {"SPY": {"ask_price": 100.0}}

    class FakeTrading:
        def __init__(self) -> None:
            self.order_calls = 0

        def get_calendar(self, filters):
            return [
                SimpleNamespace(
                    date=datetime(2026, 7, 14).date(),
                    close=datetime(2026, 7, 14, 16, 0, tzinfo=et),
                )
            ]

        def get_orders(self, *, filter):
            self.order_calls += 1
            if self.order_calls == 1:
                time.sleep(0.05)
                raise requests.exceptions.ConnectionError("transient")
            time.sleep(0.05)
            return []

        def get_account(self):
            time.sleep(0.05)
            return {"status": "ACTIVE"}

        def get_all_positions(self):
            time.sleep(0.05)
            return []

    service = AlpacaService(
        local_settings(
            tmp_path,
            alpaca_retry_attempts=2,
            alpaca_retry_base_seconds=0.10,
            alpaca_retry_max_seconds=0.10,
        ),
        use_env=False,
        sleep=time.sleep,
        jitter=lambda _low, high: high,
    )
    service.configured = True
    service.trading = FakeTrading()
    service.historical = FakeHistorical()

    barrier = threading.Barrier(5)
    errors: list[BaseException] = []
    timings: dict[str, float] = {}

    def run_op(name: str, fn) -> None:
        try:
            barrier.wait(timeout=2.0)
            t0 = time.perf_counter()
            fn()
            timings[name] = time.perf_counter() - t0
        except BaseException as exc:
            errors.append(exc)

    ops = [
        ("daily_bars", lambda: service.recent_bars(["SPY"], "1Day", bars=2)),
        ("retrying_orders", lambda: service.get_orders("all")),
        ("account", lambda: service.get_account()),
        ("positions", lambda: service.get_positions()),
        ("quotes", lambda: service.get_latest_quotes(["SPY"])),
    ]
    threads = [threading.Thread(target=run_op, args=op) for op in ops]
    t_start = time.perf_counter()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3.0)
    elapsed = time.perf_counter() - t_start

    assert not errors
    assert len(timings) == 5
    # Sum of durations is 550ms; parallel completion stays near 200ms.
    assert elapsed < 0.35
    assert timings["account"] < 0.15
    assert timings["positions"] < 0.15
    assert timings["quotes"] < 0.15


class _FakePatchedStream:
    def __init__(
        self,
        *,
        handlers: dict[str, object] | None = None,
        trade_updates_handler: object = None,
        consume_steps: list[object] | None = None,
    ) -> None:
        self._loop = None
        self._handlers = handlers if handlers is not None else {}
        self._trade_updates_handler = trade_updates_handler
        self._stop_stream_queue: queue.Queue[object] = queue.Queue()
        self._should_run = False
        self._running = False
        self._consume_steps = list(consume_steps or [])
        self.events: list[str] = []

    async def _start_ws(self) -> None:
        self.events.append("start_ws")

    async def _send_subscribe_msg(self) -> None:
        self.events.append("send_subscribe")

    async def _consume(self) -> None:
        self.events.append("consume")
        if not self._consume_steps:
            self._should_run = False
            return
        step = self._consume_steps.pop(0)
        if isinstance(step, BaseException):
            raise step
        if callable(step):
            step(self)

    async def close(self) -> None:
        self.events.append("close")


@pytest.mark.asyncio
async def test_patched_stream_handler_polling_and_stop_queue_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert getattr(StockDataStream, "_quantpilot_patched", False) is True
    assert getattr(TradingStream, "_quantpilot_patched", False) is True

    # StockDataStream ignores cancelErrors/corrections and polls until a real handler is added.
    data_stream = _FakePatchedStream(
        handlers={"cancelErrors": object(), "corrections": object()},
        consume_steps=[lambda stream: setattr(stream, "_should_run", False)],
    )
    data_sleeps: list[float] = []

    async def data_sleep(delay: float) -> None:
        data_sleeps.append(delay)
        if len(data_sleeps) == 2:
            data_stream._handlers["bars"] = {"SPY": object()}

    monkeypatch.setattr(asyncio, "sleep", data_sleep)
    await StockDataStream._run_forever(data_stream)

    assert data_stream._loop is asyncio.get_running_loop()
    assert data_stream.events == ["start_ws", "send_subscribe", "consume"]
    assert data_sleeps == [0.1, 0.1, 0.05]

    # Stop queue triggers clean exit before _start_ws or finally sleep for both stream types.
    stopped_data = _FakePatchedStream(handlers={"cancelErrors": object()})
    stopped_trading = _FakePatchedStream(trade_updates_handler=None)
    stop_sleeps: list[float] = []

    async def stop_sleep(delay: float) -> None:
        stop_sleeps.append(delay)
        stopped_data._stop_stream_queue.put("stop")
        stopped_trading._stop_stream_queue.put("stop")

    monkeypatch.setattr(asyncio, "sleep", stop_sleep)
    await StockDataStream._run_forever(stopped_data)
    assert stopped_data._stop_stream_queue.empty()
    assert stopped_data.events == []
    assert stop_sleeps == [0.1]

    stop_sleeps.clear()
    await TradingStream._run_forever(stopped_trading)
    assert stopped_trading._stop_stream_queue.empty()
    assert stopped_trading.events == []
    assert stop_sleeps == []


@pytest.mark.asyncio
async def test_patched_trading_stream_skips_subscribe_and_retries_all_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trading_stream = _FakePatchedStream(
        trade_updates_handler=None,
        consume_steps=[
            websockets.WebSocketException("dropped-1"),
            websockets.WebSocketException("dropped-2"),
            ValueError("insufficient subscription"),
            RuntimeError("unexpected"),
            lambda stream: setattr(stream, "_should_run", False),
        ],
    )
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)
        if len(sleeps) == 1:
            trading_stream._trade_updates_handler = object()

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    await TradingStream._run_forever(trading_stream)

    assert trading_stream._loop is asyncio.get_running_loop()
    assert "send_subscribe" not in trading_stream.events
    assert trading_stream.events == [
        "start_ws",
        "consume",
        "close",
        "start_ws",
        "consume",
        "close",
        "start_ws",
        "consume",
        "close",
        "start_ws",
        "consume",
        "close",
        "start_ws",
        "consume",
    ]
    # Note: _start_ws succeeds on each retry so consecutive_failures resets to 0 before _consume.
    assert sleeps == [
        0.1,  # handler polling
        1.5,  # WebSocketException #1
        0.05,
        1.5,  # WebSocketException #2
        0.05,
        2.0,  # ValueError("insufficient subscription") retries on TradingStream
        0.05,
        2.0,  # RuntimeError
        0.05,
        0.05,  # clean exit iteration
    ]


@pytest.mark.asyncio
async def test_patched_stream_backoff_progression_on_consecutive_start_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start_errors: list[BaseException | None] = [
        websockets.WebSocketException("ws-1"),
        websockets.WebSocketException("ws-2"),
        RuntimeError("boom-3"),
        ValueError("other value error"),
        None,
    ]
    stream = _FakePatchedStream(
        handlers={"bars": {"SPY": object()}},
        consume_steps=[lambda s: setattr(s, "_should_run", False)],
    )

    async def failing_start_ws() -> None:
        stream.events.append("start_ws")
        err = start_errors.pop(0)
        if err is not None:
            raise err

    stream._start_ws = failing_start_ws  # type: ignore[method-assign]
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    await StockDataStream._run_forever(stream)

    assert sleeps == [
        1.5**1,
        0.05,
        1.5**2,
        0.05,
        2.0**3,
        0.05,
        2.0**4,
        0.05,
        0.05,
    ]
    assert stream.events == [
        "start_ws",
        "close",
        "start_ws",
        "close",
        "start_ws",
        "close",
        "start_ws",
        "close",
        "start_ws",
        "send_subscribe",
        "consume",
    ]


@pytest.mark.asyncio
async def test_patched_data_stream_stops_early_on_insufficient_subscription(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stream = _FakePatchedStream(
        handlers={"bars": {"SPY": object()}},
        consume_steps=[ValueError("Insufficient Subscription for SIP feed")],
    )
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    await StockDataStream._run_forever(stream)

    assert stream._running is False
    assert stream.events == ["start_ws", "send_subscribe", "consume", "close"]
    assert sleeps == [0.05]
