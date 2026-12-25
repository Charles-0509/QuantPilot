from __future__ import annotations

from datetime import UTC, datetime

import pandas as pd
import pytest
from app import api
from app.database import Base
from app.models import BacktestRun, Strategy
from app.schemas import BacktestRequest
from app.templates import TEMPLATES
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@pytest.mark.asyncio
async def test_queued_backtest_releases_request_connection_before_background_work(tmp_path):
    from app.schemas import BacktestSummaryRead
    from fastapi import BackgroundTasks

    database_engine = create_engine(
        f"sqlite:///{tmp_path / 'small-pool.db'}",
        pool_size=1,
        max_overflow=0,
        pool_timeout=0.1,
    )
    Base.metadata.create_all(database_engine)
    sessions = sessionmaker(bind=database_engine, expire_on_commit=False)
    with sessions() as seed:
        seed.add(
            Strategy(
                id="strategy",
                owner_user_id=1,
                name="strategy",
                definition=TEMPLATES["sma_cross"],
                is_template=False,
            )
        )
        seed.commit()

    db = sessions()
    try:
        tasks = BackgroundTasks()
        request = BacktestRequest(
            strategy_id="strategy",
            start=datetime(2025, 1, 1, tzinfo=UTC),
            end=datetime(2025, 2, 1, tzinfo=UTC),
        )
        broker = type("ConfiguredBroker", (), {"configured": True})()
        queued = api.create_backtest(request, tasks, db=db, alpaca=broker, user_id=1)
        assert len(tasks.tasks) == 1
        assert database_engine.pool.checkedout() == 0
        # A worker must be able to use the only connection while request cleanup
        # is deferred until all background tasks finish.
        with sessions() as worker:
            assert worker.get(BacktestRun, queued.id).status == "queued"
        assert BacktestSummaryRead.model_validate(queued).status == "queued"
    finally:
        db.close()
        database_engine.dispose()


def test_backtest_request_normalizes_override_symbols_and_benchmark() -> None:
    request = BacktestRequest(
        strategy_id="strategy",
        symbols=[" googl ", "msft"],
        benchmark=" qqq ",
        start=datetime(2025, 1, 1, tzinfo=UTC),
        end=datetime(2025, 2, 1, tzinfo=UTC),
    )
    assert request.symbols == ["GOOGL", "MSFT"]
    assert request.benchmark == "QQQ"


@pytest.mark.asyncio
@pytest.mark.parametrize("compare", [False, True])
async def test_background_job_batches_symbols_and_persists_result(
    monkeypatch, tmp_path, compare
) -> None:
    database_engine = create_engine(f"sqlite:///{tmp_path / 'backtest-job.db'}")
    Base.metadata.create_all(database_engine)
    sessions = sessionmaker(bind=database_engine, expire_on_commit=False)
    definition = dict(TEMPLATES["sma_cross"])
    definition["symbols"] = ["GOOGL"]
    with sessions() as db:
        strategy = Strategy(
            id="strategy-id",
            name="测试策略",
            description="",
            is_template=False,
            definition=definition,
        )
        run = BacktestRun(id="run-id", strategy_id=strategy.id, status="queued", parameters={})
        db.add_all([strategy, run])
        db.commit()

    index = pd.date_range("2025-01-01", periods=80, freq="D", tz="UTC")
    prices = pd.Series(range(100, 180), index=index, dtype=float)
    frame = pd.DataFrame(
        {
            "open": prices,
            "high": prices + 1,
            "low": prices - 1,
            "close": prices,
            "volume": 1000,
        },
        index=index,
    )

    class FakeAlpaca:
        def __init__(self) -> None:
            self.calls: list[tuple[list[str], bool]] = []

        def get_bars(self, symbols, _timeframe, _start, _end, *, use_cache=False, feed="iex"):
            self.calls.append((symbols, use_cache))
            data = {symbol: frame.copy() for symbol in symbols}
            for key, value in data.items():
                value.attrs["data_feed"] = feed
                if key == "QQQ" and feed == "iex":
                    value.iloc[-1, value.columns.get_loc("close")] -= 0.5
            return data

    fake_alpaca = FakeAlpaca()
    if compare:
        fake_alpaca._sip_history_available = True
    monkeypatch.setattr(api, "SessionLocal", sessions)
    payload = BacktestRequest(
        strategy_id="strategy-id",
        symbols=["GOOGL"],
        benchmark="QQQ",
        compare_feed=compare,
        start=index[0].to_pydatetime(),
        end=index[-1].to_pydatetime(),
    )

    await api.execute_backtest_job(
        1,
        "run-id",
        definition,
        payload.model_dump(mode="json"),
        fake_alpaca,
    )

    assert fake_alpaca.calls == [(["GOOGL", "QQQ"], True)] * (2 if compare else 1)
    with sessions() as db:
        saved = db.get(BacktestRun, "run-id")
        assert saved is not None
        assert saved.status == "completed"
        assert saved.metrics["trade_count"] >= 0
        assert saved.equity_curve
        assert saved.benchmark_curve
        assert saved.parameters["strategy_definition"] == definition
        assert saved.parameters["dataset_sha256"]
        assert saved.parameters["engine"]["source_sha256"]
        if compare:
            from app.models import BacktestArtifact
            from app.services.backtest_artifacts import replay_experiment

            assert saved.metrics["feed_comparison"]["valid"]
            replayed = replay_experiment(db.get(BacktestArtifact, "run-id").content)
            assert replayed.metrics == saved.metrics
            assert replayed.decisions == saved.decisions
    database_engine.dispose()


def test_frozen_bundle_replays_without_network_and_detects_tampering():
    import gzip
    import json

    from app.services.backtest import run_backtest
    from app.services.backtest_artifacts import pack_experiment, replay_experiment
    from test_backtest_correctness import bars, rule

    definition = rule()
    frame = bars()
    frames = {"AAA": frame, "SPY": frame}
    payload = BacktestRequest(
        strategy_id="s",
        start=frame.index[30].to_pydatetime(),
        end=frame.index[-1].to_pydatetime(),
        slippage_bps=0,
    )
    expected = run_backtest(
        definition,
        {"AAA": frame},
        slippage_bps=0,
        start=payload.start,
        benchmark=frame.loc[frame.index >= payload.start],
    )
    content, _ = pack_experiment(
        definition.model_dump(mode="json"), payload.model_dump(mode="json"), frames, {}
    )
    replay = replay_experiment(content)
    assert replay.metrics == expected.metrics
    assert replay.trades == expected.trades
    assert replay.equity_curve == expected.equity_curve
    bundle = json.loads(gzip.decompress(content))
    bundle["data"]["AAA"]["frame"]["data"][0][0] += 1
    with pytest.raises(ValueError, match="数据校验失败"):
        replay_experiment(gzip.compress(json.dumps(bundle).encode()))


def test_artifact_export_is_scoped_to_run_owner(tmp_path):
    from app.api import export_backtest_artifact
    from app.models import BacktestArtifact
    from fastapi import HTTPException

    database_engine = create_engine(f"sqlite:///{tmp_path / 'artifact.db'}")
    Base.metadata.create_all(database_engine)
    sessions = sessionmaker(bind=database_engine)
    with sessions() as db:
        db.add(BacktestRun(id="run", user_id=1, strategy_id="s", status="completed"))
        db.add(BacktestArtifact(run_id="run", content=b"private experiment"))
        db.commit()
        assert export_backtest_artifact("run", db=db, user_id=1).body == b"private experiment"
        with pytest.raises(HTTPException) as error:
            export_backtest_artifact("run", db=db, user_id=2)
        assert error.value.status_code == 404
    database_engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("compare", [False, True])
async def test_execute_backtest_job_batches_intrabar_minute_fetches_for_primary_and_compare_feed(
    monkeypatch, tmp_path, compare
) -> None:
    database_engine = create_engine(f"sqlite:///{tmp_path / 'backtest-intrabar-batch.db'}")
    Base.metadata.create_all(database_engine)
    sessions = sessionmaker(bind=database_engine, expire_on_commit=False)

    symbols = ["AAA", "BBB"]
    index = pd.date_range("2026-01-02 05:00", periods=40, freq="B", tz="UTC")
    definition = {
        "name": "IntrabarBatch",
        "symbols": symbols,
        "timeframe": "1Day",
        "warmup_bars": 30,
        "entry": {
            "children": [
                {
                    "type": "condition",
                    "left": {"kind": "price", "field": "close"},
                    "operator": "==",
                    "right": {"kind": "number", "value": 100.25},
                }
            ]
        },
        "exit": {
            "children": [
                {
                    "type": "condition",
                    "left": {"kind": "price", "field": "close"},
                    "operator": "<",
                    "right": {"kind": "number", "value": 0},
                }
            ]
        },
        "position": {"mode": "fixed_qty", "value": 10},
        "order": {"stop_loss": {"value": 5}, "take_profit": {"value": 5}},
        "risk": {"max_symbol_pct": 100, "cooldown_bars": 0},
    }
    with sessions() as db:
        strategy = Strategy(
            id="strategy-intrabar",
            name="IntrabarBatch",
            description="",
            is_template=False,
            definition=definition,
        )
        run = BacktestRun(
            id="run-intrabar", strategy_id=strategy.id, status="queued", parameters={}
        )
        db.add_all([strategy, run])
        db.commit()

    daily_frame = pd.DataFrame(
        {"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "volume": 1e6},
        index=index,
    )
    # Two ambiguous bars per symbol (4 windows total across AAA and BBB, 2 days apart -> 1 coalesced chunk).
    for sig_day in (30, 32):
        daily_frame.iloc[sig_day, daily_frame.columns.get_loc("close")] = 100.25
        daily_frame.iloc[sig_day + 1, :4] = [100.0, 110.0, 90.0, 100.0]

    minute_parts = []
    for ambig_day in (31, 33):
        bar_start = index[ambig_day] + pd.Timedelta(hours=8, minutes=30)
        m_index = pd.date_range(bar_start, periods=3, freq="1min")
        minute_parts.append(
            pd.DataFrame(
                [
                    (100.0, 110.0, 100.0, 108.0),
                    (108.0, 108.0, 90.0, 95.0),
                    (95.0, 100.0, 95.0, 100.0),
                ],
                columns=["open", "high", "low", "close"],
                index=m_index,
            ).assign(volume=1000)
        )
    minute_frame = pd.concat(minute_parts).sort_index()

    class FakeAlpaca:
        def __init__(self) -> None:
            self.minute_calls: list[tuple[list[str], str, bool]] = []

        def get_bars(self, syms, timeframe, start, end, *, use_cache=False, feed="iex"):
            if timeframe == "1Min":
                self.minute_calls.append((list(syms), feed, use_cache))
                start_ts = pd.Timestamp(start)
                end_ts = pd.Timestamp(end)
                data = {}
                for symbol in syms:
                    sliced = minute_frame.loc[
                        (minute_frame.index >= start_ts) & (minute_frame.index < end_ts)
                    ].copy()
                    sliced.attrs["data_feed"] = feed
                    data[symbol] = sliced
                return data
            data = {symbol: daily_frame.copy() for symbol in syms}
            for value in data.values():
                value.attrs["data_feed"] = feed
            return data

    fake_alpaca = FakeAlpaca()
    if compare:
        fake_alpaca._sip_history_available = True
    monkeypatch.setattr(api, "SessionLocal", sessions)
    payload = BacktestRequest(
        strategy_id="strategy-intrabar",
        symbols=symbols,
        benchmark="AAA",
        compare_feed=compare,
        slippage_bps=0,
        start=index[0].to_pydatetime(),
        end=index[-1].to_pydatetime(),
    )

    await api.execute_backtest_job(
        1,
        "run-intrabar",
        definition,
        payload.model_dump(mode="json"),
        fake_alpaca,
    )

    # 4 ambiguous windows (2 symbols x 2 nearby days) coalesce into 1 multi-symbol 1Min call per feed.
    expected_calls = (
        [(["AAA", "BBB"], "sip", False), (["AAA", "BBB"], "iex", False)]
        if compare
        else [(["AAA", "BBB"], "iex", False)]
    )
    assert fake_alpaca.minute_calls == expected_calls

    with sessions() as db:
        saved = db.get(BacktestRun, "run-intrabar")
        assert saved is not None
        assert saved.status == "completed"
        assert saved.parameters["fill_model"]["ambiguous_bars"] == 4
        assert saved.parameters["fill_model"]["resolved_bars"] == 4
        if compare:
            from app.models import BacktestArtifact
            from app.services.backtest_artifacts import replay_experiment

            assert saved.metrics["feed_comparison"]["valid"]
            replayed = replay_experiment(db.get(BacktestArtifact, "run-intrabar").content)
            assert replayed.metrics == saved.metrics
    database_engine.dispose()
