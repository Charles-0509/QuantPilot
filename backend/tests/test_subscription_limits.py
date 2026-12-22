import asyncio
from copy import deepcopy

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.api as api_module
from app.api import (
    MAX_SUBSCRIBED_SYMBOLS,
    SUBSCRIPTION_LIMIT_DETAIL,
    add_watchlist_item,
    enable_strategy,
    restore_strategy,
    subscribed_symbol_count,
    update_strategy,
    update_watchlist,
)
from app.database import Base
from app.models import Strategy, StrategyVersion, WatchlistGroup, WatchlistItem
from app.schemas import RuleDefinition, StrategyCreate, WatchlistItemCreate, WatchlistUpdate
from app.templates import TEMPLATES


class ConfiguredAlpaca:
    configured = True

    def get_asset(self, symbol: str) -> dict[str, object]:
        return {"symbol": symbol, "tradable": True}


def _database(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'subscription-limit.db'}")
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine, expire_on_commit=False)


def _symbols(prefix: str, count: int) -> list[str]:
    return [f"{prefix}{index:02d}" for index in range(count)]


def _strategy(strategy_id: str, symbols: list[str], *, enabled: bool) -> Strategy:
    definition = deepcopy(TEMPLATES["sma_cross"])
    definition["name"] = strategy_id
    definition["symbols"] = symbols
    return Strategy(
        id=strategy_id,
        owner_user_id=7,
        name=strategy_id,
        description="",
        is_template=False,
        enabled=enabled,
        definition=definition,
    )


def test_watchlist_rejects_union_over_free_iex_limit(tmp_path) -> None:
    engine, sessions = _database(tmp_path)
    with sessions() as db:
        db.add(_strategy("enabled-strategy", _symbols("A", 16), enabled=True))
        db.commit()

        with pytest.raises(HTTPException) as captured:
            update_watchlist(
                WatchlistUpdate(symbols=_symbols("B", 16)), db, user_id=7
            )

        assert captured.value.status_code == 409
        assert captured.value.detail == SUBSCRIPTION_LIMIT_DETAIL
        assert db.query(WatchlistItem).count() == 0
    engine.dispose()


def test_enabling_strategy_rejects_watchlist_union_over_limit(tmp_path) -> None:
    engine, sessions = _database(tmp_path)
    with sessions() as db:
        candidate = _strategy("candidate-strategy", _symbols("B", 16), enabled=False)
        db.add(candidate)
        for symbol in _symbols("A", 16):
            db.add(WatchlistItem(user_id=7, symbol=symbol))
        db.commit()

        with pytest.raises(HTTPException) as captured:
            enable_strategy(candidate.id, db, ConfiguredAlpaca(), user_id=7)

        assert captured.value.status_code == 409
        assert captured.value.detail == SUBSCRIPTION_LIMIT_DETAIL
        assert candidate.enabled is False
    engine.dispose()


def test_enabled_strategy_cannot_be_edited_or_restored_past_subscription_limit(
    tmp_path,
) -> None:
    engine, sessions = _database(tmp_path)
    with sessions() as db:
        strategy = _strategy("enabled-strategy", _symbols("A", 16), enabled=True)
        db.add(strategy)
        for symbol in _symbols("A", 16):
            db.add(WatchlistItem(user_id=7, symbol=symbol))
        oversized = deepcopy(TEMPLATES["sma_cross"])
        oversized["name"] = "oversized"
        oversized["symbols"] = _symbols("B", 16)
        db.add(
            StrategyVersion(
                strategy_id=strategy.id,
                version=99,
                definition=oversized,
            )
        )
        db.commit()

        payload = StrategyCreate(definition=RuleDefinition.model_validate(oversized))
        with pytest.raises(HTTPException) as edit_error:
            update_strategy(strategy.id, payload, db, user_id=7)
        with pytest.raises(HTTPException) as restore_error:
            restore_strategy(strategy.id, 99, db, user_id=7)

        assert edit_error.value.status_code == 409
        assert edit_error.value.detail == SUBSCRIPTION_LIMIT_DETAIL
        assert restore_error.value.status_code == 409
        assert restore_error.value.detail == SUBSCRIPTION_LIMIT_DETAIL
        assert strategy.definition["symbols"] == _symbols("A", 16)
    engine.dispose()


def test_add_watchlist_item_enforces_limit_and_allows_overlap_at_30(tmp_path, monkeypatch) -> None:
    engine, sessions = _database(tmp_path)
    monkeypatch.setattr(api_module, "SessionLocal", sessions)
    with sessions() as db:
        group = WatchlistGroup(user_id=7, name="自选", position=0)
        db.add(group)
        db.flush()
        db.add(_strategy("enabled-strategy", _symbols("A", 20), enabled=True))
        for position, symbol in enumerate(_symbols("B", 10)):
            db.add(
                WatchlistItem(
                    user_id=7, symbol=symbol, group_id=group.id, position=position
                )
            )
        db.commit()

        assert subscribed_symbol_count(db, 7) == MAX_SUBSCRIBED_SYMBOLS
        assert subscribed_symbol_count(db, 7, "C00") == MAX_SUBSCRIBED_SYMBOLS + 1

        with pytest.raises(HTTPException) as captured:
            asyncio.run(
                add_watchlist_item(
                    WatchlistItemCreate(symbol="C00", group_id=group.id),
                    ConfiguredAlpaca(),
                    user_id=7,
                )
            )
        assert captured.value.status_code == 409
        assert captured.value.detail == SUBSCRIPTION_LIMIT_DETAIL
        assert db.query(WatchlistItem).count() == 10

        groups = asyncio.run(
            add_watchlist_item(
                WatchlistItemCreate(symbol="A00", group_id=group.id),
                ConfiguredAlpaca(),
                user_id=7,
            )
        )
        db.expire_all()
        assert "A00" in groups[0]["symbols"]
        assert subscribed_symbol_count(db, 7) == MAX_SUBSCRIBED_SYMBOLS
    engine.dispose()


def test_watchlist_replacement_and_strategy_updates_allow_exact_30_unique_symbols(
    tmp_path,
) -> None:
    engine, sessions = _database(tmp_path)
    with sessions() as db:
        enabled = _strategy("enabled-strategy", _symbols("A", 15), enabled=True)
        candidate = _strategy(
            "candidate-strategy",
            _symbols("A", 5) + _symbols("C", 5),
            enabled=False,
        )
        db.add_all([enabled, candidate])
        for symbol in _symbols("Z", 15):
            db.add(WatchlistItem(user_id=7, symbol=symbol))
        db.commit()

        # Replacing 15 old watchlist symbols with 15 new ones (5 overlapping + 10 new)
        # must ignore the old watchlist rows and stay within the 30-symbol limit.
        replacement = _symbols("A", 5) + _symbols("B", 10)
        assert update_watchlist(WatchlistUpdate(symbols=replacement), db, user_id=7) == replacement
        assert subscribed_symbol_count(db, 7) == 25

        # Enabling a strategy with 5 overlapping and 5 new symbols hits exactly 30.
        enabled_candidate = enable_strategy(candidate.id, db, ConfiguredAlpaca(), user_id=7)
        assert enabled_candidate.enabled is True
        assert subscribed_symbol_count(db, 7) == MAX_SUBSCRIBED_SYMBOLS

        # Editing and restoring an enabled strategy excludes its own old symbols,
        # allowing a swap of 5 symbols at exactly 30 total unique symbols.
        swapped = deepcopy(TEMPLATES["sma_cross"])
        swapped["name"] = "swapped"
        swapped["symbols"] = _symbols("A", 5) + _symbols("D", 5)
        db.add(
            StrategyVersion(
                strategy_id=candidate.id,
                version=99,
                definition=deepcopy(swapped),
            )
        )
        db.commit()

        updated = update_strategy(
            candidate.id,
            StrategyCreate(definition=RuleDefinition.model_validate(swapped)),
            db,
            user_id=7,
        )
        assert updated.definition["symbols"] == swapped["symbols"]
        assert subscribed_symbol_count(db, 7) == MAX_SUBSCRIBED_SYMBOLS

        restored = restore_strategy(candidate.id, 99, db, user_id=7)
        assert restored.definition["symbols"] == swapped["symbols"]
        assert subscribed_symbol_count(db, 7) == MAX_SUBSCRIBED_SYMBOLS
    engine.dispose()
