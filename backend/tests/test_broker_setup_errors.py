from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from app import api
from app.config import Settings
from app.database import Base
from app.models import Strategy
from app.schemas import BacktestRequest, EngineAction
from app.services.engine import BrokerNotConfiguredError, TradingEngine
from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


def _make_session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'broker_setup_errors.db'}")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


class _UnconfiguredBroker:
    configured = False
    paper = True
    broker_name = "alpaca"


@pytest.mark.asyncio
async def test_engine_resume_raises_typed_broker_not_configured_error():
    engine = TradingEngine(Settings(), _UnconfiguredBroker(), user_id=1)

    with pytest.raises(BrokerNotConfiguredError) as exc_info:
        await engine.resume("用户从自动交易页面开启")

    assert exc_info.value.user_message == BrokerNotConfiguredError.default_message
    assert "设置页" in exc_info.value.user_message


@pytest.mark.asyncio
async def test_resume_engine_endpoint_returns_setup_prompt_not_outage():
    engine = TradingEngine(Settings(), _UnconfiguredBroker(), user_id=1)

    with pytest.raises(HTTPException) as exc_info:
        await api.resume_engine(EngineAction(reason="用户开启"), engine)

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == BrokerNotConfiguredError.default_message
    assert exc_info.value.detail != "券商连接暂时不可用，系统将自动重试"


def test_create_backtest_returns_setup_prompt_when_broker_unconfigured(tmp_path):
    session_factory = _make_session(tmp_path)
    with session_factory() as db:
        strategy = Strategy(
            id="strat-1",
            owner_user_id=1,
            name="Test Strategy",
            description="",
            is_template=False,
            enabled=False,
            definition={"version": 1},
        )
        db.add(strategy)
        db.commit()

        payload = BacktestRequest(
            strategy_id="strat-1",
            start=datetime(2025, 1, 1, tzinfo=UTC),
            end=datetime(2025, 6, 1, tzinfo=UTC),
        )
        with pytest.raises(HTTPException) as exc_info:
            api.create_backtest(
                payload,
                BackgroundTasks(),
                db=db,
                alpaca=SimpleNamespace(configured=False),
                user_id=1,
            )

    assert exc_info.value.status_code == 400
    assert "设置页" in exc_info.value.detail
    assert exc_info.value.detail != "券商连接暂时不可用，系统将自动重试"
