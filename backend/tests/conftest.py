from __future__ import annotations

from datetime import datetime

import pytest
from app.config import Settings
from app.database import Base
from app.models import EngineState, RiskSettings
from app.services import engine as engine_module
from app.services import risk as risk_module
from app.services.engine import TradingEngine
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from tests.test_short_and_options import NOW, Broker


@pytest.fixture()
def env(tmp_path, monkeypatch):
    database = create_engine(f"sqlite:///{tmp_path / 'short-options.db'}")
    Base.metadata.create_all(database)
    sessions = sessionmaker(bind=database, expire_on_commit=False)
    monkeypatch.setattr(engine_module, "SessionLocal", sessions)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)

    monkeypatch.setattr(engine_module, "datetime", FixedDateTime)
    monkeypatch.setattr(risk_module, "datetime", FixedDateTime)

    async def no_broadcast(*_args, **_kwargs):
        return None

    monkeypatch.setattr(engine_module.websocket_manager, "broadcast", no_broadcast)
    broker = Broker()
    engine = TradingEngine(
        Settings(_env_file=None, investor_db_path=str(tmp_path / "unused.db")),
        broker,
        user_id=7,
    )
    with sessions() as db:
        db.add_all(
            [EngineState(user_id=7, status="running", reason="test"), RiskSettings(user_id=7)]
        )
        db.commit()
    yield engine, broker, sessions
    database.dispose()
