import json
from datetime import UTC, datetime

import httpx
import pytest
from app.database import Base
from app.models import OrderRecord, Signal, Strategy, StrategyPosition
from app.services.performance import strategy_performance
from app.services.strategy_ai import StrategyAIError, draft_strategy
from app.templates import TEMPLATES
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'perf.db'}")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)()


def order(
    oid, side, qty, price, minute, order_type="market", signal_id=None, strategy="s", symbol="SPY"
):
    stamp = datetime(2026, 11, 3, 15, minute, tzinfo=UTC)
    return OrderRecord(
        id=oid,
        user_id=1,
        strategy_id=strategy,
        signal_id=signal_id,
        client_order_id=f"qp-{oid}",
        symbol=symbol,
        side=side,
        order_type=order_type,
        qty=qty,
        filled_qty=qty,
        filled_avg_price=price,
        status="filled",
        submitted_at=stamp,
        raw={"filled_at": stamp.isoformat()},
    )


def test_fifo_attribution_separates_exit_reasons_and_cleared_ownership(tmp_path):
    db = session(tmp_path)
    when = datetime(2026, 11, 3, tzinfo=UTC)
    db.add_all(
        [
            Strategy(
                id="s",
                owner_user_id=1,
                name="布林带",
                enabled=True,
                definition={"symbols": ["SPY"]},
            ),
            Strategy(
                id="other",
                owner_user_id=1,
                name="其他",
                enabled=True,
                definition={"symbols": ["SPY"]},
            ),
            Signal(
                id="b1",
                user_id=1,
                strategy_id="s",
                symbol="SPY",
                unique_key="b1",
                bar_timestamp=when,
                action="buy",
                price=100,
                reason="跌破下轨",
            ),
            Signal(
                id="x1",
                user_id=1,
                strategy_id="s",
                symbol="SPY",
                unique_key="x1",
                bar_timestamp=when,
                action="sell",
                price=104,
                reason="回到中轨",
            ),
            order("buy1", "buy", 10, 100, 0, signal_id="b1"),
            order("stop1", "sell", 4, 98, 10, order_type="stop", signal_id="b1"),
            order("exit1", "sell", 6, 104, 20, signal_id="x1"),
            order("buy2", "buy", 5, 110, 30, signal_id="b1"),
            order("buy3", "buy", 3, 120, 40, signal_id="b1"),
            order("obuy", "buy", 2, 50, 5, strategy="other"),
            StrategyPosition(user_id=1, strategy_id="s", symbol="SPY", qty=5),
        ]
    )
    db.commit()
    result = {row["strategy_id"]: row for row in strategy_performance(db, 1, {"SPY": 112})}
    s = result["s"]
    assert s["realized_pnl"] == pytest.approx(-8 + 24)
    assert s["exit_breakdown"]["止损"] == {"count": 1, "pnl": pytest.approx(-8)}
    assert s["exit_breakdown"]["策略离场信号"]["count"] == 1
    assert (
        s["trade_list"][0]["exit_reason"] == "回到中轨"
        and s["trade_list"][0]["entry_reason"] == "跌破下轨"
    )
    assert (
        len(s["open_lots"]) == 1
        and s["open_lots"][0]["qty"] == 5
        and s["open_lots"][0]["entry_price"] == 110
    )
    assert s["unrealized_pnl"] == pytest.approx((112 - 110) * 5)
    assert s["ownership_cleared_qty"] == 3
    assert result["other"]["realized_pnl"] == 0 and result["other"]["trades"] == 0
    assert any("止损" in note for note in s["diagnosis"])


def model_reply(content):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


def test_protective_fill_closes_its_exact_lot_and_missing_basis_stays_unknown(tmp_path):
    db = session(tmp_path)
    stop = order("stop", "sell", 2, 105, 12, order_type="stop")
    stop.parent_order_id = "later"
    db.add_all(
        [
            order("earlier", "buy", 2, 100, 3),
            order("later", "buy", 2, 110, 9),
            stop,
            StrategyPosition(user_id=1, strategy_id="s", symbol="SPY", qty=2),
            StrategyPosition(user_id=1, strategy_id="missing", symbol="XYZ", qty=3),
        ]
    )
    db.commit()
    report = {
        item["strategy_id"]: item for item in strategy_performance(db, 1, {"SPY": 102, "XYZ": 120})
    }
    assert report["s"]["realized_pnl"] == -10 and report["s"]["unrealized_pnl"] == 4
    assert report["s"]["trade_list"][0]["entry_order_id"] == "later"
    assert report["missing"]["total_pnl"] is None and report["missing"]["unpriced_owned_qty"] == 3


@pytest.mark.asyncio
async def test_strategy_draft_repairs_invalid_model_output_once():
    calls = []
    valid = dict(TEMPLATES["rsi_reversion"], name="RSI 超卖反弹", symbols=["QQQ"])

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        assert request.headers["authorization"] == "Bearer secret"
        if len(calls) == 1:
            return model_reply('好的：{"definition": {"name": "坏的"}}')
        assert "校验失败" in body["messages"][-1]["content"]
        return model_reply(
            json.dumps(
                {
                    "definition": valid,
                    "explanation": ["RSI 低于 30 买入"],
                    "assumptions": ["默认 15 分钟"],
                },
                ensure_ascii=False,
            )
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        draft = await draft_strategy(
            "QQQ 超卖时买入", base_url="http://llm/v1", model="m", api_key="secret", client=client
        )
    assert len(calls) == 2 and draft["definition"]["symbols"] == ["QQQ"]
    assert draft["explanation"] == "RSI 低于 30 买入" and draft["assumptions"] == ["默认 15 分钟"]
    assert any("回测" in item for item in draft["warnings"])


@pytest.mark.asyncio
async def test_strategy_draft_rejects_paper_validation_and_reports_failure():
    bad = dict(TEMPLATES["rsi_reversion"], paper_validation={"expires_at": "2030-01-01T00:00:00Z"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: model_reply(json.dumps({"definition": bad})))
    ) as client:
        with pytest.raises(StrategyAIError):
            await draft_strategy(
                "任意", base_url="http://llm/v1", model="m", api_key="k", client=client
            )


@pytest.mark.asyncio
async def test_anthropic_messages_format_and_repair_turns():
    from app.services.strategy_ai import draft_strategy as draft

    valid = dict(TEMPLATES["rsi_reversion"], name="RSI 反弹")
    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append(
            (
                str(request.url),
                request.headers.get("x-api-key"),
                request.headers.get("anthropic-version"),
                body,
            )
        )
        assert all(m["role"] in {"user", "assistant"} for m in body["messages"]) and body["system"]
        text = "不是 JSON" if len(seen) == 1 else json.dumps({"definition": valid})
        return httpx.Response(200, json={"content": [{"type": "text", "text": text}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await draft(
            "RSI 反弹",
            provider="anthropic",
            base_url="https://api.anthropic.com",
            model="claude",
            api_key="k",
            client=client,
        )
    assert seen[0][:3] == ("https://api.anthropic.com/v1/messages", "k", "2023-06-01")
    assert [m["role"] for m in seen[1][3]["messages"]] == ["user", "assistant", "user"]
    assert result["definition"]["name"] == "RSI 反弹"


@pytest.mark.asyncio
async def test_openai_reasoning_model_retries_without_sampling_parameters():
    from app.services.strategy_ai import test_connection

    bodies = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        if "temperature" in body:
            return httpx.Response(
                400, json={"error": {"message": "Unsupported parameter: 'temperature'"}}
            )
        return model_reply("连接成功")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        reply = await test_connection(
            provider="openai",
            base_url="https://api.openai.com/v1",
            model="o3",
            api_key="k",
            client=client,
        )
    assert reply == "连接成功" and "max_tokens" not in bodies[-1] and len(bodies) == 2


@pytest.mark.asyncio
async def test_http_errors_are_reported_without_secrets():
    from app.services.strategy_ai import test_connection

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(401, json={"error": {"message": "invalid x-api-key"}})
        )
    ) as client:
        with pytest.raises(StrategyAIError, match="HTTP 401"):
            await test_connection(
                provider="anthropic",
                base_url="https://api.anthropic.com/v1",
                model="m",
                api_key="secret-k",
                client=client,
            )


@pytest.mark.asyncio
async def test_openai_responses_api_format_and_output_parsing():
    from app.services.strategy_ai import draft_strategy as draft

    valid = dict(TEMPLATES["rsi_reversion"], name="Responses 草稿")
    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append((str(request.url), request.headers["authorization"], body))
        text = "格式不对" if len(seen) == 1 else json.dumps({"definition": valid})
        return httpx.Response(
            200,
            json={
                "output": [
                    {"type": "reasoning", "summary": []},
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": text}],
                    },
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await draft(
            "RSI",
            provider="openai_responses",
            base_url="https://api.openai.com/v1",
            model="gpt",
            api_key="k",
            client=client,
        )
    url, auth, body = seen[1]
    assert url == "https://api.openai.com/v1/responses" and auth == "Bearer k"
    assert body["instructions"] and body["store"] is False and "messages" not in body
    assert [m["role"] for m in body["input"]] == ["user", "assistant", "user"]
    assert result["definition"]["name"] == "Responses 草稿"


@pytest.mark.asyncio
async def test_responses_api_reasoning_model_drops_unsupported_parameters():
    from app.services.strategy_ai import test_connection

    bodies = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        if "temperature" in body:
            return httpx.Response(
                400, json={"error": {"message": "Unsupported parameter: 'temperature'"}}
            )
        return httpx.Response(200, json={"output_text": "连接成功"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert (
            await test_connection(
                provider="openai_responses",
                base_url="https://api.openai.com/v1",
                model="o3",
                api_key="k",
                client=client,
            )
            == "连接成功"
        )
    assert "max_output_tokens" not in bodies[-1] and len(bodies) == 2


@pytest.mark.asyncio
async def test_strategy_draft_aborts_remaining_repairs_when_budget_exhausted(monkeypatch):
    from app.services import strategy_ai

    calls = 0
    now = 1000.0

    def fake_monotonic():
        return now

    monkeypatch.setattr(strategy_ai.time, "monotonic", fake_monotonic)

    def handler(request):
        nonlocal calls, now
        calls += 1
        # Simulate first LLM turn consuming the full 90s budget.
        now += 91.0
        return model_reply('{"definition": {"name": "不完整"}}')

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(StrategyAIError, match="超时.*90 秒"):
            await draft_strategy(
                "给我一个策略",
                base_url="http://llm/v1",
                model="m",
                api_key="k",
                client=client,
                timeout_seconds=90.0,
            )
    assert calls == 1


@pytest.mark.asyncio
async def test_strategy_draft_reports_clear_chinese_timeout_on_httpx_timeout():
    def handler(request):
        raise httpx.ReadTimeout("timed out", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(StrategyAIError, match="AI 生成策略超时"):
            await draft_strategy(
                "给我一个策略",
                base_url="http://llm/v1",
                model="m",
                api_key="k",
                client=client,
            )


def test_signal_query_projects_columns_skips_when_empty_and_chunks_in_clause(tmp_path):
    from datetime import timedelta

    from sqlalchemy import event

    db = session(tmp_path)
    when = datetime(2026, 11, 3, 14, 30, tzinfo=UTC)
    db.add(
        Strategy(
            id="s", owner_user_id=1, name="策略A", enabled=True, definition={"symbols": ["SPY"]}
        )
    )
    db.add(
        Signal(
            id="unlinked",
            user_id=1,
            strategy_id="s",
            symbol="SPY",
            unique_key="unlinked",
            bar_timestamp=when,
            action="buy",
            price=100,
            reason="unused",
            payload={"huge": [1] * 100},
        )
    )
    db.add(order("buy-no-sig", "buy", 1, 100, 0, signal_id=None))
    db.commit()

    signal_sqls: list[str] = []

    def before_exec(conn, cursor, statement, parameters, context, executemany):
        if "signals" in statement.lower():
            signal_sqls.append(statement)

    event.listen(db.get_bind(), "before_cursor_execute", before_exec)
    try:
        strategy_performance(db, 1, {"SPY": 101})
        assert signal_sqls == []

        extra_objs = []
        for idx in range(520):
            ts = when + timedelta(seconds=idx + 1)
            sig_id = f"sig-{idx}"
            extra_objs.append(
                Signal(
                    id=sig_id,
                    user_id=1,
                    strategy_id="s",
                    symbol="SPY",
                    unique_key=sig_id,
                    bar_timestamp=ts,
                    action="buy",
                    price=100,
                    reason=f"r-{idx}",
                    payload={"blob": idx},
                )
            )
            extra_objs.append(
                OrderRecord(
                    id=f"ord-{idx}",
                    user_id=1,
                    strategy_id="s",
                    signal_id=sig_id,
                    client_order_id=f"qp-ord-{idx}",
                    symbol="SPY",
                    side="buy",
                    order_type="market",
                    qty=1,
                    filled_qty=1,
                    filled_avg_price=100,
                    status="filled",
                    submitted_at=ts,
                    raw={"filled_at": ts.isoformat()},
                )
            )
        db.add_all(extra_objs)
        db.commit()

        signal_sqls.clear()
        strategy_performance(db, 1, {"SPY": 101})
        assert len(signal_sqls) == 2
        for sql in signal_sqls:
            lower = sql.lower()
            assert "payload" not in lower
            assert "signals.id" in lower and "signals.action" in lower and "signals.reason" in lower
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", before_exec)


@pytest.mark.asyncio
async def test_performance_endpoints_split_summary_detail_and_paginate_trades(
    tmp_path, monkeypatch
):
    from datetime import timedelta

    from app import api as api_module
    from fastapi import HTTPException

    engine_db = create_engine(f"sqlite:///{tmp_path / 'perf_api.db'}")
    Base.metadata.create_all(engine_db)
    local_session = sessionmaker(bind=engine_db, expire_on_commit=False)

    base_time = datetime(2026, 11, 3, 14, 30, tzinfo=UTC)
    with local_session() as db:
        db.add_all(
            [
                Strategy(
                    id="s1",
                    owner_user_id=1,
                    name="高频测试",
                    enabled=True,
                    definition={"symbols": ["SPY"]},
                ),
                Strategy(
                    id="s2",
                    owner_user_id=1,
                    name="低频测试",
                    enabled=True,
                    definition={"symbols": ["QQQ"]},
                ),
            ]
        )
        objs = []
        for idx in range(30):
            t_in = base_time + timedelta(minutes=idx * 10)
            t_out = t_in + timedelta(minutes=5)
            objs.append(
                OrderRecord(
                    id=f"s1-in-{idx}",
                    user_id=1,
                    strategy_id="s1",
                    client_order_id=f"c-s1-in-{idx}",
                    symbol="SPY",
                    side="buy",
                    order_type="market",
                    qty=1,
                    filled_qty=1,
                    filled_avg_price=100,
                    status="filled",
                    submitted_at=t_in,
                    raw={"filled_at": t_in.isoformat()},
                )
            )
            objs.append(
                OrderRecord(
                    id=f"s1-out-{idx}",
                    user_id=1,
                    strategy_id="s1",
                    client_order_id=f"c-s1-out-{idx}",
                    symbol="SPY",
                    side="sell",
                    order_type="market",
                    qty=1,
                    filled_qty=1,
                    filled_avg_price=102 if idx % 2 == 0 else 99,
                    status="filled",
                    submitted_at=t_out,
                    raw={"filled_at": t_out.isoformat()},
                )
            )
        # Open lot for s1
        t_open = base_time + timedelta(hours=10)
        objs.append(
            OrderRecord(
                id="s1-open",
                user_id=1,
                strategy_id="s1",
                client_order_id="c-s1-open",
                symbol="SPY",
                side="buy",
                order_type="market",
                qty=2,
                filled_qty=2,
                filled_avg_price=100,
                status="filled",
                submitted_at=t_open,
                raw={"filled_at": t_open.isoformat()},
            )
        )
        objs.append(StrategyPosition(user_id=1, strategy_id="s1", symbol="SPY", qty=2))
        db.add_all(objs)
        db.commit()

    class DummyEngine:
        async def portfolio_snapshot(self):
            return {
                "as_of": "2026-11-04T00:00:00Z",
                "status": "ok",
                "positions": [{"symbol": "SPY", "current_price": 105.0}],
            }

    class DummyAlpaca:
        configured = False
        paper = True
        broker_name = "alpaca"

    monkeypatch.setattr(api_module, "SessionLocal", local_session)
    monkeypatch.setattr(api_module.order_state, "account_scope", lambda _a: None)

    summary_resp = await api_module.performance_strategies(
        engine=DummyEngine(), alpaca=DummyAlpaca(), user_id=1
    )
    by_id = {row["strategy_id"]: row for row in summary_resp["strategies"]}
    assert set(by_id) == {"s1", "s2"}
    s1_summary = by_id["s1"]
    assert s1_summary["open_lot_count"] == 1
    assert s1_summary["trades"] == 30
    assert s1_summary["unrealized_pnl"] == pytest.approx(10.0)
    for omitted in ("curve", "mtm_curve", "trade_list", "diagnosis", "exit_breakdown", "open_lots"):
        assert omitted not in s1_summary

    with local_session() as db:
        full_rows = strategy_performance(db, 1, {"SPY": 105.0})
    full_s1 = next(row for row in full_rows if row["strategy_id"] == "s1")
    assert "curve" not in full_s1
    assert len(json.dumps(summary_resp["strategies"], default=str)) < len(
        json.dumps(full_rows, default=str)
    )

    page1 = await api_module.performance_strategy_detail(
        strategy_id="s1",
        page=1,
        page_size=25,
        engine=DummyEngine(),
        alpaca=DummyAlpaca(),
        user_id=1,
    )
    page2 = await api_module.performance_strategy_detail(
        strategy_id="s1",
        page=2,
        page_size=25,
        engine=DummyEngine(),
        alpaca=DummyAlpaca(),
        user_id=1,
    )
    assert (
        page1["total_trades"] == 30
        and page1["total_pages"] == 2
        and page1["page"] == 1
        and page1["page_size"] == 25
    )
    assert len(page1["trade_list"]) == 25 and len(page2["trade_list"]) == 5
    assert page1["trade_list"] + page2["trade_list"] == full_s1["trade_list"]
    assert page1["diagnosis"] == full_s1["diagnosis"]
    assert page1["exit_breakdown"] == full_s1["exit_breakdown"]
    assert page1["mtm_curve"] == full_s1["mtm_curve"]
    assert "curve" not in page1

    with pytest.raises(HTTPException) as exc_info:
        await api_module.performance_strategy_detail(
            strategy_id="non-existent",
            page=1,
            page_size=25,
            engine=DummyEngine(),
            alpaca=DummyAlpaca(),
            user_id=1,
        )
    assert exc_info.value.status_code == 404
