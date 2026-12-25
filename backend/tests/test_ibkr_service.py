from datetime import UTC, datetime

import pytest
from app.config import Settings
from app.services.alpaca_service import AlpacaAmbiguousOrderError
from app.services.ibkr_service import IBKRError, IBKRService


@pytest.fixture
def client(monkeypatch, tmp_path):
    service = IBKRService(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")), account_id="DU123"
    )
    state = {
        "paper": True,
        "selected": "DU123",
        "orders": [],
        "post_reply": [{"order_id": "101", "order_status": "Submitted"}],
        "calls": [],
    }

    def request(method, path, **kwargs):
        state["calls"].append((method, path, kwargs))
        if path == "/iserver/auth/status":
            return {"authenticated": True, "connected": True, "competing": False}
        if path == "/iserver/accounts":
            return {
                "isPaper": state["paper"],
                "selectedAccount": state["selected"],
                "accounts": ["DU123", "U123"],
            }
        if path == "/portfolio/accounts":
            return [
                {"accountId": "DU123", "currency": "USD"},
                {"accountId": "U123", "currency": "USD"},
            ]
        if path == "/iserver/account/orders":
            return {"orders": state["orders"]}
        if path == "/iserver/account/DU123/orders":
            return state["post_reply"]
        if path.startswith("/iserver/reply/"):
            return {"message": "declined"}
        if path == "/iserver/secdef/search":
            return [{"symbol": "AAPL", "conid": 265598, "sections": [{"secType": "STK"}]}]
        if path == "/iserver/contract/265598/info":
            return {"symbol": "AAPL", "con_id": 265598, "currency": "USD", "instrument_type": "STK"}
        if path == "/iserver/marketdata/snapshot":
            return [
                {
                    "conid": 265598,
                    "84": "100.01",
                    "86": "100.03",
                    "6509": state.get("md", "RpB"),
                    "_updated": 1792674000000,
                }
            ]
        if path.endswith("/summary"):
            return {
                "netliquidation": {"amount": 100000, "currency": "USD"},
                "buyingpower": {"amount": 100000},
                "totalcashvalue": {"amount": 100000},
            }
        raise AssertionError((method, path, kwargs))

    monkeypatch.setattr(service, "_request", request)
    return service, state


def submit(service, cid="qp-test", **kwargs):
    return service.submit_entry_order(
        symbol="AAPL",
        qty=1,
        notional=None,
        order_type="market",
        time_in_force="day",
        client_order_id=cid,
        **kwargs,
    )


def test_environment_uses_broker_flag_not_du_prefix(client):
    service, state = client
    state["paper"] = False
    with pytest.raises(IBKRError, match="环境不匹配"):
        submit(service)
    assert not any(m == "POST" and p.endswith("/orders") for m, p, _ in state["calls"])


def test_gateway_contract_info_schema_selects_unique_usd_stock(client, monkeypatch):
    service, state = client
    original = service._request
    currencies = {265598: "USD", 532640894: "CAD", 38708077: "MXN", 273982664: "CHF"}

    def request(method, path, **kwargs):
        if path == "/iserver/secdef/search":
            return [
                {"symbol": "AAPL", "conid": str(cid), "sections": [{"secType": "STK"}]}
                for cid in currencies
            ]
        if path.startswith("/iserver/contract/"):
            cid = int(path.split("/")[-2])
            return {
                "con_id": cid,
                "symbol": "AAPL",
                "currency": currencies[cid],
                "instrument_type": "STK",
                "exchange": "SMART",
            }
        return original(method, path, **kwargs)

    monkeypatch.setattr(service, "_request", request)
    asset = service.get_asset("AAPL")
    assert asset["id"] == "265598" and asset["currency"] == "USD"
    assert service.get_latest_quotes(["AAPL"])["AAPL"]["bid_price"] == 100.01
    assert not any(m in {"POST", "DELETE"} and p.endswith("/orders") for m, p, _ in state["calls"])


@pytest.mark.parametrize("instrument_type", [None, "CFD", "OPT"])
def test_contract_info_requires_explicit_stock_type(client, monkeypatch, instrument_type):
    service, state = client
    original = service._request

    def request(method, path, **kwargs):
        if path == "/iserver/contract/265598/info":
            return {"con_id": 265598, "currency": "USD", "instrument_type": instrument_type}
        return original(method, path, **kwargs)

    monkeypatch.setattr(service, "_request", request)
    with pytest.raises(IBKRError, match="合约缺失或不唯一"):
        service.get_asset("AAPL")
    assert not any(m == "POST" and p.endswith("/orders") for m, p, _ in state["calls"])


def test_unknown_environment_and_wrong_selected_account_fail_closed(client):
    service, state = client
    state["paper"] = None
    with pytest.raises(IBKRError, match="isPaper"):
        service.probe_accounts(fresh=True)
    state["paper"] = True
    state["selected"] = "U123"
    with pytest.raises(IBKRError, match="选中账户"):
        submit(service)


def test_live_mode_without_context_consent_cannot_submit(client):
    service, state = client
    service.paper = False
    service.account_id = "U123"
    state["paper"] = False
    state["selected"] = "U123"
    with pytest.raises(IBKRError, match="风险确认"):
        submit(service)
    service._guard = lambda: False
    with pytest.raises(IBKRError, match="配置已变化"):
        submit(service)


def test_bracket_body_and_namespaced_parent_ids(client):
    service, state = client
    state["post_reply"] = [
        {"order_id": "101", "order_status": "Submitted"},
        {"order_id": "102", "order_status": "PreSubmitted"},
        {"order_id": "103", "order_status": "PreSubmitted"},
    ]
    result = submit(service, stop_price=98, take_price=104)
    body = next(k["payload"] for m, p, k in state["calls"] if m == "POST" and p.endswith("/orders"))
    parent, *legs = body["orders"]
    assert parent["cOID"] == "qp-test" and parent["acctId"] == "DU123"
    assert all(x["parentId"] == "qp-test" and "cOID" not in x for x in legs)
    assert result["id"] == "ibkr:DU123:101"
    assert all(x["parent_order_id"] == result["id"] for x in result["legs"])


def test_warning_is_never_automatically_confirmed(client):
    service, state = client
    state["post_reply"] = [
        {"id": "warning-id", "message": ["Market data warning"], "messageIds": ["o163"]}
    ]
    with pytest.raises(IBKRError, match="警告已拒绝"):
        submit(service)
    replies = [k["payload"] for m, p, k in state["calls"] if p.startswith("/iserver/reply/")]
    assert replies == [{"confirmed": False}]


def test_missing_order_after_prior_attempt_is_not_a_confirmed_404(client):
    service, _ = client
    service._submission_attempted = lambda cid: True
    with pytest.raises(IBKRError, match="无法证明"):
        service.get_order_by_client_id("qp-test")


def test_submit_timeout_is_not_replayed(client, monkeypatch):
    service, state = client
    original = service._request

    def request(method, path, **kwargs):
        if method == "POST" and path.endswith("/orders"):
            state["calls"].append((method, path, kwargs))
            raise IBKRError("timeout", uncertain=True)
        return original(method, path, **kwargs)

    monkeypatch.setattr(service, "_request", request)
    with pytest.raises(AlpacaAmbiguousOrderError):
        submit(service)
    with pytest.raises(AlpacaAmbiguousOrderError):
        submit(service)
    assert sum(m == "POST" and p.endswith("/orders") for m, p, _ in state["calls"]) == 1


def test_orders_are_filtered_by_account_and_cannot_cancel_other_account(client):
    service, state = client
    state["orders"] = [
        {
            "acct": "DU123",
            "orderId": 101,
            "order_ref": "qp-test",
            "ticker": "AAPL",
            "side": "BUY",
            "status": "Filled",
            "filledQuantity": 1,
            "totalSize": 1,
        },
        {
            "acct": "U123",
            "orderId": 101,
            "order_ref": "other",
            "ticker": "AAPL",
            "side": "BUY",
            "status": "Filled",
            "filledQuantity": 2,
            "totalSize": 2,
        },
    ]
    orders = service.get_orders()
    assert len(orders) == 1 and orders[0]["filled_qty"] == 1 and orders[0]["id"] == "ibkr:DU123:101"
    with pytest.raises(IBKRError, match="账户不匹配"):
        service.cancel_order("ibkr:U123:101")


def test_delayed_snapshot_is_not_treated_as_live_quote(client):
    service, state = client
    quotes = service.get_latest_quotes(["AAPL"])
    assert quotes["AAPL"]["bid_price"] == 100.01 and quotes["AAPL"]["ask_price"] == 100.03
    state["md"] = "DpB"
    with pytest.raises(IBKRError, match="实时行情"):
        service.get_latest_quotes(["AAPL"])


def test_derived_clock_handles_early_close_and_holiday(client):
    service, _ = client
    service._now = lambda: datetime(2026, 11, 27, 17, 59, tzinfo=UTC)
    assert service.get_clock()["is_open"]
    assert service.get_clock()["next_close"].startswith("2026-11-27T18:00")
    service._now = lambda: datetime(2026, 11, 26, 15, 0, tzinfo=UTC)
    assert not service.get_clock()["is_open"]
    assert service.get_clock()["next_open"].startswith("2026-11-27T14:30")


def test_http_200_error_is_rejected_not_counted_as_success(client, monkeypatch):
    service, _ = client

    class Response:
        status_code = 200

        def json(self):
            return {"error": "insufficient funds"}

    monkeypatch.setattr(service._session, "request", lambda *a, **k: Response())
    with pytest.raises(IBKRError, match="拒绝请求"):
        IBKRService._request(
            service,
            "POST",
            "/iserver/account/DU123/orders",
            payload={"orders": []},
            operation="submit_order",
        )


def test_history_uses_backward_chunks_and_completed_session_boundaries(client, monkeypatch):
    import pandas as pd

    service, state = client
    original = service._request
    responses = [
        {
            "volumeFactor": 100,
            "data": [
                {
                    "t": int(pd.Timestamp(t).timestamp() * 1000),
                    "o": 100,
                    "h": 102,
                    "l": 99,
                    "c": 101,
                    "v": 123,
                }
                for t in ["2026-11-27T17:30Z", "2026-11-27T17:35Z"]
            ],
        },
        {"data": []},
    ]

    def request(method, path, **kwargs):
        if path == "/iserver/marketdata/history":
            state["calls"].append((method, path, kwargs))
            return responses.pop(0)
        return original(method, path, **kwargs)

    monkeypatch.setattr(service, "_request", request)
    frame = service.get_bars(
        ["AAPL"],
        "5Min",
        datetime(2026, 11, 27, 15, tzinfo=UTC),
        datetime(2026, 11, 27, 17, 37, tzinfo=UTC),
    )["AAPL"]
    assert len(frame) == 1 and frame.iloc[0]["close"] == 101 and frame.iloc[0]["volume"] == 123
    assert frame.attrs["session_closes"]["2026-11-27"].startswith("2026-11-27T18:00")
    assert all(
        k["params"]["direction"] == "-1" for m, p, k in state["calls"] if p.endswith("/history")
    )


def test_daily_and_short_final_hour_are_complete_only_at_early_close():
    import pandas as pd

    daily = pd.DataFrame({"close": [100]}, index=pd.to_datetime(["2026-11-27T00:00Z"]))
    before = pd.Timestamp("2026-11-27T17:59Z")
    close = pd.Timestamp("2026-11-27T18:00Z")
    assert IBKRService._completed_regular_bars(daily, "1Day", before).empty
    ready = IBKRService._completed_regular_bars(daily, "1Day", close)
    assert len(ready) == 1 and ready.index[0] == pd.Timestamp("2026-11-27T14:30Z")
    hour = pd.DataFrame({"close": [100]}, index=pd.to_datetime(["2026-11-27T17:30Z"]))
    assert IBKRService._completed_regular_bars(hour, "1Hour", before).empty
    assert len(IBKRService._completed_regular_bars(hour, "1Hour", close)) == 1


def test_null_summary_and_invalid_order_snapshot_are_not_zero_or_empty(client, monkeypatch):
    service, _ = client
    original = service._request

    def request(method, path, **kwargs):
        if path.endswith("/summary"):
            return {
                "netliquidation": {"amount": 0, "currency": "USD", "isNull": True},
                "buyingpower": {"amount": 100},
                "totalcashvalue": {"amount": 50},
            }
        if path.endswith("/account/orders"):
            return {"message": "unavailable"}
        return original(method, path, **kwargs)

    monkeypatch.setattr(service, "_request", request)
    with pytest.raises(IBKRError, match="缺失"):
        service.get_account()
    with pytest.raises(IBKRError, match="快照无效"):
        service.get_open_orders_fresh()


def test_partial_bracket_acknowledgement_is_ambiguous_not_rejected(client):
    service, state = client
    state["post_reply"] = [
        {"order_id": "101", "order_status": "Submitted"},
        {"error": "child refused"},
    ]
    with pytest.raises(AlpacaAmbiguousOrderError):
        submit(service, stop_price=98, take_price=104)


def test_unfilled_ibkr_bracket_legs_do_not_reserve_nonexistent_position(client):
    from app.services.engine import TradingEngine

    service, state = client
    state["post_reply"] = [
        {"order_id": str(i), "order_status": "PreSubmitted"} for i in [101, 102, 103]
    ]
    result = submit(service, stop_price=98, take_price=104)
    assert all(o["status"] == "held" for o in result["legs"])
    assert TradingEngine._reserved_sell_qty([result], "AAPL") == 0
    result["status"] = "filled"
    result["filled_qty"] = 1
    for leg in result["legs"]:
        leg["status"] = "new"
    assert TradingEngine._reserved_sell_qty([result], "AAPL") == 1


def test_trading_calls_do_not_wait_for_blocked_history_request(tmp_path, monkeypatch):
    import threading

    service = IBKRService(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")), account_id="DU123"
    )
    history_entered = threading.Event()
    release_history = threading.Event()

    class Response:
        def __init__(self, payload, status_code=200):
            self._payload = payload
            self.status_code = status_code

        def json(self):
            return self._payload

    def fake_request(method, url, **kwargs):
        if url.endswith("/iserver/marketdata/history"):
            history_entered.set()
            assert release_history.wait(timeout=5)
            return Response({"data": []})
        if url.endswith("/portfolio/DU123/summary"):
            return Response({"netliquidation": {"amount": 100000, "currency": "USD"}})
        if url.endswith("/iserver/account/DU123/orders"):
            return Response([{"order_id": "201", "order_status": "Submitted"}])
        raise AssertionError((method, url, kwargs))

    monkeypatch.setattr(service._session, "request", fake_request)

    errors = []
    history_result = []

    def run_history():
        try:
            history_result.append(
                service._request(
                    "GET", "/iserver/marketdata/history", operation="stock_bars", channel="data"
                )
            )
        except BaseException as exc:  # pragma: no cover - diagnostic capture
            errors.append(exc)

    worker = threading.Thread(target=run_history)
    worker.start()
    assert history_entered.wait(timeout=2)

    summary = service._request("GET", "/portfolio/DU123/summary", operation="account")
    order_reply = service._request(
        "POST",
        "/iserver/account/DU123/orders",
        payload={"orders": []},
        operation="submit_order",
    )
    assert summary["netliquidation"]["amount"] == 100000
    assert order_reply == [{"order_id": "201", "order_status": "Submitted"}]
    assert worker.is_alive()

    release_history.set()
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert not errors
    assert history_result == [{"data": []}]


def test_same_path_rate_limit_spaces_orders_without_blocking_unrelated_paths(tmp_path, monkeypatch):
    import threading

    from app.services import ibkr_service as ibkr_mod

    service = IBKRService(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")), account_id="DU123"
    )
    orders_sleeping = threading.Event()
    release_sleep = threading.Event()
    recorded_sleeps = []

    class Response:
        status_code = 200

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    def fake_request(method, url, **kwargs):
        if url.endswith("/iserver/account/orders"):
            return Response({"orders": []})
        if url.endswith("/portfolio/DU123/summary"):
            return Response({"netliquidation": {"amount": 50000, "currency": "USD"}})
        raise AssertionError((method, url, kwargs))

    def fake_sleep(seconds):
        recorded_sleeps.append(seconds)
        if seconds >= 5.0:
            orders_sleeping.set()
            assert release_sleep.wait(timeout=5)

    monkeypatch.setattr(ibkr_mod.time, "monotonic", lambda: 100.0)
    monkeypatch.setattr(ibkr_mod.time, "sleep", fake_sleep)
    monkeypatch.setattr(service._session, "request", fake_request)

    results = []
    errors = []

    def fetch_orders():
        try:
            results.append(
                service._request("GET", "/iserver/account/orders", operation="orders:open")
            )
        except BaseException as exc:  # pragma: no cover - diagnostic capture
            errors.append(exc)

    t1 = threading.Thread(target=fetch_orders)
    t2 = threading.Thread(target=fetch_orders)
    t1.start()
    t2.start()

    assert orders_sleeping.wait(timeout=2)

    # Unrelated path must complete immediately while the second orders call sleeps 5s.
    summary = service._request("GET", "/portfolio/DU123/summary", operation="account")
    assert summary["netliquidation"]["amount"] == 50000

    release_sleep.set()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert not errors
    assert len(results) == 2
    assert any(delay >= 5.0 for delay in recorded_sleeps)


def test_cached_single_flight_coalesces_same_key_and_runs_distinct_keys_in_parallel(tmp_path):
    import threading

    service = IBKRService(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")), account_id="DU123"
    )
    entered = threading.Event()
    release = threading.Event()
    call_count = 0
    count_lock = threading.Lock()

    def slow_orders():
        nonlocal call_count
        with count_lock:
            call_count += 1
        entered.set()
        assert release.wait(timeout=5)
        return {"orders": [1, 2]}

    results = []
    errors = []

    def call_cached():
        try:
            results.append(service._cached("orders", slow_orders, ttl=5, fresh=False))
        except BaseException as exc:  # pragma: no cover - diagnostic capture
            errors.append(exc)

    t1 = threading.Thread(target=call_cached)
    t1.start()
    assert entered.wait(timeout=2)

    t2 = threading.Thread(target=call_cached)
    t2.start()

    # Wait briefly until t2 is queued on the same in-flight key.
    while t2.is_alive() and "orders" not in service._inflight:  # pragma: no cover
        pass

    # Unrelated key must execute in parallel without waiting for "orders".
    positions = service._cached("positions", lambda: [{"symbol": "AAPL"}], ttl=5, fresh=False)
    assert positions == [{"symbol": "AAPL"}]

    # fresh=True must bypass in-flight non-fresh call and return current state immediately.
    fresh_orders = service._cached("orders", lambda: {"orders": [99]}, ttl=5, fresh=True)
    assert fresh_orders == {"orders": [99]}

    release.set()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert not errors
    assert call_count == 1
    assert len(results) == 2
    assert results[0] == {"orders": [1, 2]}
    assert results[1] == {"orders": [1, 2]}
    assert results[0] is not results[1]

    # Stale in-flight call must not overwrite the fresher fresh=True cache entry.
    cached_after = service._cached("orders", lambda: {"orders": [0]}, ttl=5, fresh=False)
    assert cached_after == {"orders": [99]}


def test_no_lock_held_across_sleep_or_http_execution(tmp_path, monkeypatch):
    from app.services import ibkr_service as ibkr_mod

    service = IBKRService(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")), account_id="DU123"
    )
    assert not hasattr(service, "_lock")
    assert not hasattr(service, "_orders_lock")
    assert not hasattr(service, "_last_orders_at")

    def assert_unlocked():
        acquired = service._state_lock.acquire(blocking=False)
        assert acquired, "self._state_lock must not be held during sleep or HTTP execution"
        service._state_lock.release()

    sleeps = []
    http_calls = 0

    class Response:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    def fake_sleep(seconds):
        assert_unlocked()
        sleeps.append(seconds)

    def fake_request(method, url, **kwargs):
        nonlocal http_calls
        assert_unlocked()
        http_calls += 1
        if http_calls == 1:
            return Response(503, {"error": "temporary"})
        return Response(200, {"orders": []})

    monkeypatch.setattr(ibkr_mod.time, "monotonic", lambda: 100.0)
    monkeypatch.setattr(ibkr_mod.time, "sleep", fake_sleep)
    monkeypatch.setattr(service._session, "request", fake_request)

    assert service._request("GET", "/iserver/account/orders", operation="orders:open") == {
        "orders": []
    }
    assert service._request("GET", "/iserver/account/orders", operation="orders:open") == {
        "orders": []
    }
    assert http_calls == 3
    # Backoff sleep (1s) + rate-limit sleeps (5s) both ran with _state_lock released.
    assert 1 in sleeps
    assert any(delay >= 5.0 for delay in sleeps)


def test_thread_local_sessions_isolated_and_preserve_config(tmp_path, monkeypatch):
    import threading

    import requests as requests_mod

    service = IBKRService(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")), account_id="DU123"
    )
    seen = []
    seen_lock = threading.Lock()
    both_alive = threading.Barrier(2, timeout=5)

    class Response:
        status_code = 200

        def json(self):
            return {"ok": True}

    def fake_session_request(self, method, url, **kwargs):
        with seen_lock:
            seen.append((threading.get_ident(), self, self.trust_env, dict(self.headers)))
        return Response()

    monkeypatch.setattr(requests_mod.Session, "request", fake_session_request)
    # Rebind default marker so _http_request uses the thread-local path under class-level patch.
    service._default_session_request = service._session.request

    errors = []

    def worker(path):
        try:
            both_alive.wait()
            service._request("GET", path, operation="account")
            both_alive.wait()
        except BaseException as exc:  # pragma: no cover - diagnostic capture
            errors.append(exc)

    t1 = threading.Thread(target=worker, args=("/portfolio/DU123/summary",))
    t2 = threading.Thread(target=worker, args=("/portfolio/DU123/positions/0",))
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)

    assert not errors
    assert len(seen) == 2
    assert seen[0][0] != seen[1][0]
    assert seen[0][1] is not seen[1][1]
    assert seen[0][1] is not service._session
    assert seen[1][1] is not service._session
    for _, _, trust_env, headers in seen:
        assert trust_env is False
        assert headers["User-Agent"] == "QuantPilot/1.6"
        assert headers["Accept"] == "application/json"


def test_concurrent_submit_keeps_attempted_atomic(client, monkeypatch):
    import threading

    service, state = client
    original = service._request
    post_entered = threading.Event()
    release_post = threading.Event()

    def request(method, path, **kwargs):
        if method == "POST" and path.endswith("/orders"):
            state["calls"].append((method, path, kwargs))
            post_entered.set()
            assert release_post.wait(timeout=5)
            return state["post_reply"]
        return original(method, path, **kwargs)

    monkeypatch.setattr(service, "_request", request)

    first_result = []
    first_errors = []

    def first_submit():
        try:
            first_result.append(submit(service, cid="qp-atomic"))
        except BaseException as exc:  # pragma: no cover - diagnostic capture
            first_errors.append(exc)

    worker = threading.Thread(target=first_submit)
    worker.start()
    assert post_entered.wait(timeout=2)

    with pytest.raises(AlpacaAmbiguousOrderError):
        submit(service, cid="qp-atomic")

    release_post.set()
    worker.join(timeout=5)
    assert not first_errors
    assert len(first_result) == 1
    assert sum(m == "POST" and p.endswith("/orders") for m, p, _ in state["calls"]) == 1


def test_empty_order_references_skip_resolver(client):
    service, state = client
    resolver_calls = []
    batch_calls = []

    def single_resolver(reference):
        resolver_calls.append(reference)
        return reference

    def batch_resolver(references):
        batch_calls.append(list(references))
        return {}

    service._resolver = single_resolver
    service._initial_resolver = single_resolver
    service._batch_resolver = batch_resolver

    state["orders"] = [
        {
            "acct": "DU123",
            "orderId": 401,
            "order_ref": "",
            "ticker": "AAPL",
            "side": "BUY",
            "status": "Submitted",
            "filledQuantity": 0,
            "totalSize": 1,
        },
        {
            "acct": "DU123",
            "orderId": 402,
            "order_ref": None,
            "cOID": "",
            "ticker": "MSFT",
            "side": "BUY",
            "status": "Submitted",
            "filledQuantity": 0,
            "totalSize": 2,
        },
    ]

    orders = service._orders(fresh=True)
    assert [o["client_order_id"] for o in orders] == ["", ""]
    assert resolver_calls == []
    assert batch_calls == []

    # Direct _normalize_order with empty references also skips resolvers.
    direct = service._normalize_order({"orderId": 403, "ticker": "NVDA", "side": "BUY"})
    assert direct["client_order_id"] == ""
    assert resolver_calls == []
    assert batch_calls == []


def test_orders_batch_prefetch_and_cache_eliminate_per_order_sqlite_queries(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from app.database import Base
    from app.models import AuthUser, Signal, Strategy
    from app.services import runtime as runtime_module
    from sqlalchemy import create_engine, event
    from sqlalchemy.orm import sessionmaker

    db_path = tmp_path / "ibkr_batch.db"
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionFactory = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    now = datetime.now(UTC)
    with SessionFactory() as db:
        db.add_all(
            [
                AuthUser(
                    id=1,
                    username="trader1",
                    username_normalized="trader1",
                    password_hash="x",
                    role="admin",
                    is_active=True,
                ),
                AuthUser(
                    id=2,
                    username="trader2",
                    username_normalized="trader2",
                    password_hash="x",
                    role="user",
                    is_active=True,
                ),
            ]
        )
        db.flush()
        db.add(Strategy(id="s1", owner_user_id=1, name="strat", definition={}))
        db.flush()
        db.add_all(
            [
                Signal(
                    id=f"sig-{i}",
                    user_id=1,
                    unique_key=f"uk-{i}",
                    strategy_id="s1",
                    symbol="AAPL",
                    bar_timestamp=now,
                    action="buy",
                    price=100.0,
                    reason="test",
                    status="submitted",
                    payload={"client_order_id": f"qp-order-{i}"},
                )
                for i in range(50)
            ]
        )
        db.commit()

    session_opens = 0
    sql_queries = 0

    @event.listens_for(engine, "after_cursor_execute")
    def _count_sql(conn, cursor, statement, parameters, context, executemany):
        nonlocal sql_queries
        sql_queries += 1

    def counting_session_local():
        nonlocal session_opens
        session_opens += 1
        return SessionFactory()

    monkeypatch.setattr(runtime_module, "SessionLocal", counting_session_local)

    saved = SimpleNamespace(
        user_id=1,
        revision=1,
        ibkr_gateway_url="https://127.0.0.1:5000/v1/api",
        ibkr_account_id="DU123",
        trading_mode="paper",
        ibkr_verify_tls=True,
    )
    service = runtime_module.build_ibkr(
        Settings(_env_file=None, investor_db_path=str(db_path)),
        saved,
    )

    broker_orders = [
        # 5 matching signals, 5 unmatched/manual non-empty refs, 3 empty refs
        *[
            {
                "acct": "DU123",
                "orderId": 100 + i,
                "order_ref": f"qp-order-{i}",
                "ticker": "AAPL",
                "side": "BUY",
                "status": "Submitted",
                "filledQuantity": 0,
                "totalSize": 1,
            }
            for i in range(5)
        ],
        *[
            {
                "acct": "DU123",
                "orderId": 200 + i,
                "cOID": f"manual-ref-{i}",
                "ticker": "MSFT",
                "side": "BUY",
                "status": "Submitted",
                "filledQuantity": 0,
                "totalSize": 1,
            }
            for i in range(5)
        ],
        *[
            {
                "acct": "DU123",
                "orderId": 300 + i,
                "order_ref": "",
                "ticker": "NVDA",
                "side": "BUY",
                "status": "Submitted",
                "filledQuantity": 0,
                "totalSize": 1,
            }
            for i in range(3)
        ],
    ]

    def fake_request(method, path, **kwargs):
        if path == "/iserver/auth/status":
            return {"authenticated": True, "connected": True, "competing": False}
        if path == "/iserver/accounts":
            return {"isPaper": True, "selectedAccount": "DU123", "accounts": ["DU123"]}
        if path == "/portfolio/accounts":
            return [{"accountId": "DU123", "currency": "USD"}]
        if path == "/iserver/account/orders":
            return {"orders": broker_orders}
        raise AssertionError((method, path))

    monkeypatch.setattr(service, "_request", fake_request)

    try:
        # Cold poll: 10 uncached non-empty refs + 3 empty refs => at most 1 session & 1 SQL query.
        first = service._orders(fresh=True)
        assert len(first) == 13
        assert [o["client_order_id"] for o in first[:5]] == [f"qp-order-{i}" for i in range(5)]
        assert [o["client_order_id"] for o in first[5:10]] == [f"manual-ref-{i}" for i in range(5)]
        assert [o["client_order_id"] for o in first[10:]] == ["", "", ""]
        assert session_opens == 1
        assert sql_queries == 1

        # Second fresh poll for the same orders => 0 sessions & 0 SQL queries (served from cache).
        second = service._orders(fresh=True)
        assert len(second) == 13
        assert session_opens == 1
        assert sql_queries == 1

        # Snapshot with only empty references => 0 additional sessions.
        broker_orders[:] = [
            {
                "acct": "DU123",
                "orderId": 400,
                "order_ref": "",
                "ticker": "GOOG",
                "side": "BUY",
                "status": "Submitted",
                "filledQuantity": 0,
                "totalSize": 1,
            }
        ]
        third = service._orders(fresh=True)
        assert [o["client_order_id"] for o in third] == [""]
        assert session_opens == 1
        assert sql_queries == 1
    finally:
        engine.dispose()


def test_negative_cache_ttl_and_bounded_size(client, monkeypatch):
    from app.services import ibkr_service as ibkr_mod

    service, state = client
    clock = [1000.0]
    monkeypatch.setattr(ibkr_mod.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(service, "_CLIENT_ID_CACHE_MAX_SIZE", 4)
    monkeypatch.setattr(service, "_CLIENT_ID_NEGATIVE_TTL", 30.0)

    db_map: dict[str, str] = {}
    batch_calls: list[list[str]] = []

    def fake_batch(refs):
        batch_calls.append(list(refs))
        return {ref: db_map[ref] for ref in refs if ref in db_map}

    service._batch_resolver = fake_batch

    state["orders"] = [
        {
            "acct": "DU123",
            "orderId": 501,
            "order_ref": "qp-late-signal",
            "ticker": "AAPL",
            "side": "BUY",
            "status": "Submitted",
            "filledQuantity": 0,
            "totalSize": 1,
        }
    ]

    # Initial miss is cached negatively.
    first = service._orders(fresh=True)
    assert first[0]["client_order_id"] == "qp-late-signal"
    assert batch_calls == [["qp-late-signal"]]

    # Within TTL, no re-query occurs.
    clock[0] += 10.0
    service._orders(fresh=True)
    assert len(batch_calls) == 1

    # Signal arrives in DB; after negative TTL expires, re-query discovers the resolved mapping.
    db_map["qp-late-signal"] = "qp-late-signal-full-id"
    clock[0] += 25.0
    after_ttl = service._orders(fresh=True)
    assert after_ttl[0]["client_order_id"] == "qp-late-signal-full-id"
    assert len(batch_calls) == 2

    # Positive hit stays cached even past negative TTL.
    clock[0] += 120.0
    still_cached = service._orders(fresh=True)
    assert still_cached[0]["client_order_id"] == "qp-late-signal-full-id"
    assert len(batch_calls) == 2

    # Bound check: inserting more than _CLIENT_ID_CACHE_MAX_SIZE entries caps both caches.
    for i in range(10):
        service._reference(f"qp-pos-{i}")
    assert len(service._client_ids) <= 4

    state["orders"] = [
        {
            "acct": "DU123",
            "orderId": 600 + i,
            "order_ref": f"manual-miss-{i}",
            "ticker": "AAPL",
            "side": "BUY",
            "status": "Submitted",
            "filledQuantity": 0,
            "totalSize": 1,
        }
        for i in range(10)
    ]
    service._orders(fresh=True)
    assert len(service._client_id_negative_cache) <= 4


def test_resolver_releases_state_lock_and_preserves_custom_single_resolver(tmp_path, monkeypatch):
    seen_calls = []

    def custom_resolver(ref):
        acquired = service._state_lock.acquire(blocking=False)
        assert acquired, "self._state_lock must not be held during client_id_resolver"
        service._state_lock.release()
        seen_calls.append(ref)
        return f"resolved:{ref}" if ref.startswith("short-") else ref

    service = IBKRService(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")),
        account_id="DU123",
        client_id_resolver=custom_resolver,
    )

    def fake_request(method, path, **kwargs):
        if path == "/iserver/auth/status":
            return {"authenticated": True, "connected": True, "competing": False}
        if path == "/iserver/accounts":
            return {"isPaper": True, "selectedAccount": "DU123", "accounts": ["DU123"]}
        if path == "/portfolio/accounts":
            return [{"accountId": "DU123", "currency": "USD"}]
        if path == "/iserver/account/orders":
            return {
                "orders": [
                    {
                        "acct": "DU123",
                        "orderId": 1,
                        "order_ref": "short-1",
                        "ticker": "AAPL",
                        "side": "BUY",
                        "status": "Submitted",
                        "filledQuantity": 0,
                        "totalSize": 1,
                    },
                    {
                        "acct": "DU123",
                        "orderId": 2,
                        "order_ref": "short-1",
                        "ticker": "AAPL",
                        "side": "SELL",
                        "status": "PreSubmitted",
                        "filledQuantity": 0,
                        "totalSize": 1,
                    },
                    {
                        "acct": "DU123",
                        "orderId": 3,
                        "order_ref": "",
                        "ticker": "MSFT",
                        "side": "BUY",
                        "status": "Submitted",
                        "filledQuantity": 0,
                        "totalSize": 1,
                    },
                ]
            }
        raise AssertionError((method, path))

    monkeypatch.setattr(service, "_request", fake_request)

    first = service._orders(fresh=True)
    assert [o["client_order_id"] for o in first] == ["resolved:short-1", "resolved:short-1", ""]
    assert seen_calls == ["short-1"]

    # Second poll hits cache without re-invoking custom single-reference resolver.
    second = service._orders(fresh=True)
    assert [o["client_order_id"] for o in second] == ["resolved:short-1", "resolved:short-1", ""]
    assert seen_calls == ["short-1"]


def test_build_ibkr_attempted_uses_filtered_sqlite_json_query(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from app.database import Base
    from app.models import AuthUser, Signal, Strategy
    from app.services import runtime as runtime_module
    from sqlalchemy import create_engine, event
    from sqlalchemy.orm import sessionmaker

    db_path = tmp_path / "ibkr_attempted.db"
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionFactory = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    now = datetime.now(UTC)
    with SessionFactory() as db:
        db.add_all(
            [
                AuthUser(
                    id=1,
                    username="u1",
                    username_normalized="u1",
                    password_hash="x",
                    role="admin",
                    is_active=True,
                ),
                AuthUser(
                    id=2,
                    username="u2",
                    username_normalized="u2",
                    password_hash="x",
                    role="user",
                    is_active=True,
                ),
            ]
        )
        db.flush()
        db.add(Strategy(id="s1", owner_user_id=1, name="strat", definition={}))
        db.flush()
        db.add_all(
            [
                Signal(
                    id="sig-attempted",
                    user_id=1,
                    unique_key="uk-attempted",
                    strategy_id="s1",
                    symbol="AAPL",
                    bar_timestamp=now,
                    action="buy",
                    price=100.0,
                    reason="test",
                    status="submitted",
                    payload={
                        "client_order_id": "qp-started",
                        "ibkr_submission_started_at": now.isoformat(),
                    },
                ),
                Signal(
                    id="sig-not-started",
                    user_id=1,
                    unique_key="uk-not-started",
                    strategy_id="s1",
                    symbol="AAPL",
                    bar_timestamp=now,
                    action="buy",
                    price=100.0,
                    reason="test",
                    status="created",
                    payload={"client_order_id": "qp-not-started"},
                ),
                Signal(
                    id="sig-empty-ts",
                    user_id=1,
                    unique_key="uk-empty-ts",
                    strategy_id="s1",
                    symbol="AAPL",
                    bar_timestamp=now,
                    action="buy",
                    price=100.0,
                    reason="test",
                    status="created",
                    payload={
                        "client_order_id": "qp-empty-ts",
                        "ibkr_submission_started_at": "",
                    },
                ),
                Signal(
                    id="sig-other-user",
                    user_id=2,
                    unique_key="uk-other-user",
                    strategy_id="s1",
                    symbol="AAPL",
                    bar_timestamp=now,
                    action="buy",
                    price=100.0,
                    reason="test",
                    status="submitted",
                    payload={
                        "client_order_id": "qp-other-user",
                        "ibkr_submission_started_at": now.isoformat(),
                    },
                ),
            ]
        )
        db.commit()

    executed_sql: list[str] = []

    @event.listens_for(engine, "after_cursor_execute")
    def _record_sql(conn, cursor, statement, parameters, context, executemany):
        executed_sql.append(statement)

    monkeypatch.setattr(runtime_module, "SessionLocal", SessionFactory)

    saved = SimpleNamespace(
        user_id=1,
        revision=1,
        ibkr_gateway_url="https://127.0.0.1:5000/v1/api",
        ibkr_account_id="DU123",
        trading_mode="paper",
        ibkr_verify_tls=True,
    )
    service = runtime_module.build_ibkr(
        Settings(_env_file=None, investor_db_path=str(db_path)),
        saved,
    )

    try:
        assert service._submission_attempted("qp-started") is True
        assert service._submission_attempted("qp-not-started") is False
        assert service._submission_attempted("qp-empty-ts") is False
        assert service._submission_attempted("qp-other-user") is False
        assert service._submission_attempted("") is False

        # Empty reference does not issue a query; the 4 non-empty checks filter in SQLite JSON.
        assert len(executed_sql) == 4
        for stmt in executed_sql:
            assert "json_extract" in stmt.lower()
            assert "signals.payload" in stmt.lower()
            assert "limit" in stmt.lower()
    finally:
        engine.dispose()
