from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pandas as pd
import pytest
from app.api import create_draft_backtest, execute_draft_backtest_job, get_draft_backtest
from app.database import Base
from app.models import BacktestArtifact, BacktestRun, RiskSettings
from app.schemas import DraftBacktestRequest, RuleDefinition
from app.services.draft_backtest import DraftBacktestStore, draft_backtest_store
from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker


def _make_bars(closes: list[float]) -> pd.DataFrame:
    index = pd.date_range("2026-01-05 05:00", periods=len(closes), freq="D", tz="UTC")
    df = pd.DataFrame(
        {"open": closes, "high": closes, "low": closes, "close": closes, "volume": 1e6},
        index=index,
    )
    df.attrs["data_feed"] = "iex"
    return df


def _sample_definition() -> RuleDefinition:
    return RuleDefinition.model_validate(
        {
            "name": "草稿测试策略",
            "symbols": ["AAA"],
            "timeframe": "1Day",
            "warmup_bars": 30,
            "entry": {
                "children": [
                    {
                        "type": "condition",
                        "left": {"kind": "price", "field": "close"},
                        "operator": ">",
                        "right": {"kind": "number", "value": 100},
                    }
                ]
            },
            "exit": {
                "children": [
                    {
                        "type": "condition",
                        "left": {"kind": "price", "field": "close"},
                        "operator": "<",
                        "right": {"kind": "number", "value": 100},
                    }
                ]
            },
            "position": {"mode": "percent_equity", "value": 20},
            "risk": {"max_symbol_pct": 100},
        }
    )


class _StubBroker:
    configured = True
    feed = "iex"
    supports_fractional = True
    supports_options = False

    def __init__(self, frames: dict[str, pd.DataFrame]) -> None:
        self._frames = frames

    def get_bars(self, symbols, timeframe, start, end, use_cache=True, **kwargs):
        return {sym: self._frames[sym] for sym in symbols if sym in self._frames}


def test_draft_backtest_store_ttl_eviction_and_concurrency() -> None:
    store = DraftBacktestStore(
        ttl_seconds=0.0,
        max_entries_per_user=2,
        max_concurrent_per_user=1,
    )
    job1 = store.create_job(1, {"benchmark": "SPY"})
    assert job1["status"] == "queued"

    # Concurrent limit reached for user 1
    with pytest.raises(RuntimeError, match="同时最多运行 1 个草稿回测"):
        store.create_job(1, {"benchmark": "SPY"})

    # User 2 is unaffected
    job_u2 = store.create_job(2, {"benchmark": "SPY"})
    assert store.get_job(1, job_u2["id"]) is None
    assert store.get_job(2, job_u2["id"]) is not None

    # Complete job1 -> with ttl_seconds=0, next get_job evicts it
    store.mark_completed(
        1,
        job1["id"],
        metrics={"total_return_pct": 5.0},
        equity_curve=[],
        benchmark_curve=[],
        trade_count=1,
        warnings=[],
    )
    assert store.get_job(1, job1["id"]) is None


def test_create_and_execute_draft_backtest_does_not_touch_db_tables(tmp_path, monkeypatch) -> None:
    draft_backtest_store.clear()
    engine = create_engine(f"sqlite:///{tmp_path / 'draft.db'}")
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    async def no_broadcast(*_args, **_kwargs):
        return None

    import app.api as api_module

    monkeypatch.setattr(api_module.websocket_manager, "broadcast", no_broadcast)

    try:
        closes = [98.0] * 35 + [101.0, 103.0, 105.0, 99.0, 98.0]
        bars = {"AAA": _make_bars(closes), "SPY": _make_bars([100.0] * len(closes))}
        broker = _StubBroker(bars)
        payload = DraftBacktestRequest(
            definition=_sample_definition(),
            start=bars["AAA"].index[32].to_pydatetime(),
            end=bars["AAA"].index[-1].to_pydatetime(),
            initial_cash=100_000,
            benchmark="SPY",
            data_feed="iex",
        )
        bg = BackgroundTasks()
        with session_factory() as db:
            db.add(RiskSettings(user_id=1))
            db.commit()
            created = create_draft_backtest(
                payload=payload,
                background_tasks=bg,
                db=db,
                alpaca=broker,  # type: ignore[arg-type]
                user_id=1,
            )
            assert created["status"] == "queued"
            assert len(bg.tasks) == 1

            # Execute queued background task
            task = bg.tasks[0]
            asyncio.run(execute_draft_backtest_job(*task.args))

            fetched = get_draft_backtest(created["id"], user_id=1)
            assert fetched["status"] == "completed"
            assert fetched["error"] is None
            assert "total_return_pct" in fetched["metrics"]
            assert len(fetched["equity_curve"]) > 0

            # Other user cannot read this draft
            with pytest.raises(HTTPException) as exc_info:
                get_draft_backtest(created["id"], user_id=2)
            assert exc_info.value.status_code == 404

            # Verify ZERO rows written to BacktestRun or BacktestArtifact
            assert db.scalars(select(BacktestRun)).all() == []
            assert db.scalars(select(BacktestArtifact)).all() == []
    finally:
        draft_backtest_store.clear()
        engine.dispose()


def test_create_draft_backtest_validates_broker_and_timeframe_window(tmp_path) -> None:
    draft_backtest_store.clear()
    engine = create_engine(f"sqlite:///{tmp_path / 'draft-val.db'}")
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    class _UnconfiguredBroker:
        configured = False

    try:
        with session_factory() as db:
            # Unconfigured broker -> 400
            payload = DraftBacktestRequest(
                definition=_sample_definition(),
                start=datetime(2026, 1, 1, tzinfo=UTC),
                end=datetime(2026, 2, 1, tzinfo=UTC),
            )
            with pytest.raises(HTTPException) as exc_unconf:
                create_draft_backtest(
                    payload=payload,
                    background_tasks=BackgroundTasks(),
                    db=db,
                    alpaca=_UnconfiguredBroker(),  # type: ignore[arg-type]
                    user_id=1,
                )
            assert exc_unconf.value.status_code == 400

            # 5Min range > 730 days -> 422
            def_5m = _sample_definition().model_copy(update={"timeframe": "5Min"})
            payload_long = DraftBacktestRequest(
                definition=def_5m,
                start=datetime(2022, 1, 1, tzinfo=UTC),
                end=datetime(2026, 1, 1, tzinfo=UTC),
            )
            with pytest.raises(HTTPException) as exc_range:
                create_draft_backtest(
                    payload=payload_long,
                    background_tasks=BackgroundTasks(),
                    db=db,
                    alpaca=_StubBroker({}),  # type: ignore[arg-type]
                    user_id=1,
                )
            assert exc_range.value.status_code == 422
    finally:
        draft_backtest_store.clear()
        engine.dispose()
