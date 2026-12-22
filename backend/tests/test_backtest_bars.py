from __future__ import annotations

from datetime import UTC, datetime

import pandas as pd
import pytest
from app.api import get_backtest_bars
from app.database import Base
from app.models import BacktestArtifact, BacktestRun
from app.schemas import BacktestRequest
from app.services.backtest_artifacts import pack_experiment
from app.templates import TEMPLATES
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


def _sample_frame(start_price: float = 100.0, periods: int = 12) -> pd.DataFrame:
    index = pd.date_range("2025-02-01", periods=periods, freq="D", tz="UTC")
    prices = pd.Series([start_price + i for i in range(periods)], index=index, dtype=float)
    frame = pd.DataFrame(
        {
            "open": prices,
            "high": prices + 2.5,
            "low": prices - 1.5,
            "close": prices + 1.0,
            "volume": [10000 + i * 250 for i in range(periods)],
        },
        index=index,
    )
    frame.attrs["data_feed"] = "sip"
    return frame


def _seed_db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'bars.db'}")
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)


def test_get_backtest_bars_returns_frozen_ohlcv_for_authorized_user(tmp_path) -> None:
    engine, sessions = _seed_db(tmp_path)
    definition = dict(TEMPLATES["sma_cross"])
    definition["symbols"] = ["GOOGL", "AAPL"]
    definition["timeframe"] = "1Day"
    payload = BacktestRequest(
        strategy_id="strategy-1",
        symbols=["GOOGL", "AAPL"],
        start=datetime(2025, 2, 1, tzinfo=UTC),
        end=datetime(2025, 2, 15, tzinfo=UTC),
    )
    frames = {
        "GOOGL": _sample_frame(170.0),
        "AAPL": _sample_frame(220.0),
        "SPY": _sample_frame(500.0),
    }
    artifact_bytes, metadata = pack_experiment(
        definition,
        payload.model_dump(mode="json"),
        frames,
        {},
        data_feed="sip",
        feed_by_symbol={"GOOGL": "sip", "AAPL": "iex", "SPY": "sip"},
    )

    with sessions() as db:
        db.add(
            BacktestRun(
                id="run-1",
                user_id=1,
                strategy_id="strategy-1",
                status="completed",
                parameters=metadata,
            )
        )
        db.add(BacktestArtifact(run_id="run-1", content=artifact_bytes))
        db.commit()

        googl_bars = get_backtest_bars("run-1", symbol=" googl ", db=db, user_id=1)
        assert len(googl_bars) == 12
        assert googl_bars[0]["symbol"] == "GOOGL"
        assert googl_bars[0]["open"] == 170.0
        assert googl_bars[0]["high"] == 172.5
        assert googl_bars[0]["low"] == 168.5
        assert googl_bars[0]["close"] == 171.0
        assert googl_bars[0]["volume"] == 10000.0
        assert googl_bars[0]["feed"] == "sip"
        assert googl_bars[0]["timeframe"] == "1Day"
        assert googl_bars[0]["timestamp"].startswith("2025-02-01")

        aapl_bars = get_backtest_bars("run-1", symbol="AAPL", db=db, user_id=1)
        assert len(aapl_bars) == 12
        assert aapl_bars[0]["symbol"] == "AAPL"
        assert aapl_bars[0]["open"] == 220.0

        # Stored artifact and metadata remain unmodified
        saved_artifact = db.get(BacktestArtifact, "run-1")
        assert saved_artifact is not None
        assert saved_artifact.content == artifact_bytes
    engine.dispose()


def test_get_backtest_bars_returns_404_for_unauthorized_missing_or_legacy_runs(tmp_path) -> None:
    engine, sessions = _seed_db(tmp_path)
    definition = dict(TEMPLATES["sma_cross"])
    definition["symbols"] = ["GOOGL"]
    payload = BacktestRequest(
        strategy_id="strategy-1",
        symbols=["GOOGL"],
        start=datetime(2025, 2, 1, tzinfo=UTC),
        end=datetime(2025, 2, 15, tzinfo=UTC),
    )
    artifact_bytes, metadata = pack_experiment(
        definition,
        payload.model_dump(mode="json"),
        {"GOOGL": _sample_frame(170.0), "SPY": _sample_frame(500.0)},
        {},
    )

    with sessions() as db:
        db.add(
            BacktestRun(
                id="run-with-artifact",
                user_id=1,
                strategy_id="strategy-1",
                status="completed",
                parameters=metadata,
            )
        )
        db.add(BacktestArtifact(run_id="run-with-artifact", content=artifact_bytes))
        db.add(
            BacktestRun(
                id="legacy-run",
                user_id=1,
                strategy_id="strategy-1",
                status="completed",
                parameters={},
            )
        )
        db.commit()

        # Unauthorized user
        with pytest.raises(HTTPException) as err:
            get_backtest_bars("run-with-artifact", symbol="GOOGL", db=db, user_id=2)
        assert err.value.status_code == 404

        # Missing run
        with pytest.raises(HTTPException) as err:
            get_backtest_bars("nonexistent", symbol="GOOGL", db=db, user_id=1)
        assert err.value.status_code == 404

        # Legacy run without BacktestArtifact
        with pytest.raises(HTTPException) as err:
            get_backtest_bars("legacy-run", symbol="GOOGL", db=db, user_id=1)
        assert err.value.status_code == 404

        # Missing symbol in snapshot
        with pytest.raises(HTTPException) as err:
            get_backtest_bars("run-with-artifact", symbol="NVDA", db=db, user_id=1)
        assert err.value.status_code == 404

        # Option contract symbol rejected
        with pytest.raises(HTTPException) as err:
            get_backtest_bars("run-with-artifact", symbol="GOOGL250321C00180000", db=db, user_id=1)
        assert err.value.status_code == 404
    engine.dispose()
