"""Checklist 08: trials on the training window, one frozen out-of-sample evaluation."""

from datetime import UTC

import pandas as pd
import pytest
from app import api as api_module
from app.models import Strategy
from app.services import research
from fastapi.testclient import TestClient
from tests.test_auth import auth_app, csrf_header, setup  # noqa: F401

DEFINITION = {
    "name": "均线",
    "symbols": ["AAA", "BBB"],
    "timeframe": "1Day",
    "warmup_bars": 30,
    "entry": {
        "children": [
            {
                "type": "condition",
                "left": {"kind": "price", "field": "close"},
                "operator": ">",
                "right": {"kind": "indicator", "indicator": "SMA", "params": {"period": 10}},
            }
        ]
    },
    "exit": {
        "children": [
            {
                "type": "condition",
                "left": {"kind": "price", "field": "close"},
                "operator": "<",
                "right": {"kind": "indicator", "indicator": "SMA", "params": {"period": 20}},
            }
        ]
    },
    "position": {"mode": "percent_equity", "value": 8},
    "order": {"stop_loss": {"value": 5}, "take_profit": {"value": 12}},
    "risk": {"max_symbol_pct": 50},
}


def wave(seed: float, days: int = 700) -> pd.DataFrame:
    index = pd.date_range("2024-01-01 05:00", periods=days, freq="D", tz="UTC")
    import numpy as np

    closes = 100 + 10 * np.sin(np.arange(days) / (9 + seed)) + np.arange(days) * 0.02 * seed
    return pd.DataFrame(
        {
            "open": closes,
            "high": closes * 1.01,
            "low": closes * 0.99,
            "close": closes,
            "volume": 1e6,
        },
        index=index,
    )


class Broker:
    configured = True
    supports_fractional = True

    def get_bars(self, symbols, timeframe, start, end, use_cache=False, **_kwargs):
        frames = {"AAA": wave(1.0), "BBB": wave(2.0), "SPY": wave(0.5)}
        return {symbol: frames[symbol] for symbol in symbols}


@pytest.fixture
def client(auth_app, monkeypatch):  # noqa: F811
    app, sessions = auth_app
    monkeypatch.setattr(api_module, "SessionLocal", sessions)
    app.dependency_overrides[api_module.get_alpaca] = lambda: Broker()
    with TestClient(app) as test_client:
        setup(test_client)
        with sessions() as db:
            db.add(Strategy(id="s", owner_user_id=1, name="均线", definition=DEFINITION, version=4))
            db.commit()
        yield test_client


def test_neighbor_variants_change_one_parameter_at_a_time() -> None:
    variants = research.neighbor_variants(DEFINITION)
    labels = [label for label, _ in variants]
    assert (
        "SMA.period 10 → 8" in labels and "SMA.period 20 → 24" in labels and "止损 5 → 6" in labels
    )
    for _label, definition in variants:
        changed = sum(
            1
            for path in [("entry",), ("exit",), ("order",)]
            if definition[path[0]] != DEFINITION[path[0]]
        )
        assert changed == 1


def test_study_workflow_enforces_freeze_before_one_evaluation(client) -> None:
    headers = csrf_header(client)
    created = client.post(
        "/api/research/studies",
        headers=headers,
        json={
            "strategy_id": "s",
            "train_start": "2024-03-01T00:00:00Z",
            "train_end": "2025-03-01T00:00:00Z",
            "oos_end": "2025-11-30T00:00:00Z",
            "benchmark": "SPY",
        },
    )
    assert created.status_code == 202, created.text
    study_id = created.json()["id"]
    study = client.get(f"/api/research/studies/{study_id}").json()
    assert study["status"] == "exploring" and study["trial_count"] == 1
    assert study["parameters"]["dataset_sha256"]
    assert client.get(f"/api/research/studies/{study_id}/artifact").status_code == 409

    early = client.post(f"/api/research/studies/{study_id}/evaluate", headers=headers)
    assert early.status_code == 409  # must freeze first

    assert (
        client.post(
            f"/api/research/studies/{study_id}/trials", headers=headers, json={"mode": "neighbors"}
        ).status_code
        == 202
    )
    study = client.get(f"/api/research/studies/{study_id}").json()
    assert study["trial_count"] > 4
    assert study["stability"]["neighbors"] == study["trial_count"] - 1
    assert all(
        trial["dataset_sha256"] == study["parameters"]["dataset_sha256"]
        for trial in study["trials"]
    )

    base = study["trials"][0]
    frozen = client.post(
        f"/api/research/studies/{study_id}/freeze", headers=headers, json={"trial_id": base["id"]}
    )
    assert frozen.json()["status"] == "frozen"
    assert client.get(f"/api/research/studies/{study_id}/artifact").status_code == 409
    assert (
        client.post(
            f"/api/research/studies/{study_id}/trials", headers=headers, json={"mode": "neighbors"}
        ).status_code
        == 409
    )

    assert (
        client.post(f"/api/research/studies/{study_id}/evaluate", headers=headers).status_code
        == 202
    )
    study = client.get(f"/api/research/studies/{study_id}").json()
    report = study["report"]
    assert study["status"] == "evaluated"
    study_with_frozen = client.get(f"/api/research/studies/{study_id}?include_frozen=1").json()
    assert isinstance(study_with_frozen.get("frozen_definition"), dict)
    assert study_with_frozen["frozen_definition"]["symbols"] == ["AAA", "BBB"]
    assert report["trial_count"] == study["trial_count"]
    assert [row["label"] for row in report["stress"]][:3] == ["基准成本", "滑点 ×2", "滑点 ×3"]
    assert set(report["breakdown"]["answers"]) == {
        "single_symbol",
        "single_year",
        "ambiguous_trades",
    }
    assert [row["year"] for row in report["breakdown"]["years"]] == [2025], report["out_of_sample"]
    assert report["dataset_sha256"] == study["parameters"]["dataset_sha256"]
    again = client.post(f"/api/research/studies/{study_id}/evaluate", headers=headers)
    assert again.status_code == 409 and "不能重复评估" in again.json()["detail"]
    artifact = client.get(f"/api/research/studies/{study_id}/artifact")
    frames, meta = research.unpack_study_data(artifact.content)
    assert set(frames) == {"AAA", "BBB", "SPY"} and meta["timeframe"] == "1Day"


def test_breakdown_lists_every_year_and_explains_single_symbol_strategies() -> None:
    from datetime import datetime
    from types import SimpleNamespace

    frames = {"AAA": wave(1.0), "SPY": wave(0.5)}
    result = SimpleNamespace(
        trades=[{"symbol": "AAA", "pnl": 500.0, "exit_time": "2025-06-02T05:00:00+00:00"}],
        metrics={},
    )
    report = research.breakdown(
        result,
        frames,
        {"initial_cash": 100_000, "benchmark": "SPY", "symbols": ["AAA"]},
        datetime(2024, 3, 1, tzinfo=UTC),
        datetime(2025, 11, 1, tzinfo=UTC),
    )
    years = {row["year"]: row for row in report["years"]}
    assert set(years) == {2024, 2025}
    assert years[2024]["pnl"] == 0 and years[2024]["benchmark_pct"] is not None
    assert "只交易 AAA 一只股票" in report["answers"]["single_symbol"]["detail"]


def test_training_claim_invalidates_parallel_freeze_request(tmp_path):
    from datetime import datetime

    from app.database import Base
    from app.models import ResearchStudy
    from fastapi import HTTPException
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    engine = create_engine(f"sqlite:///{tmp_path / 'claim.db'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, autoflush=False, expire_on_commit=False)
    now = datetime.now(UTC)
    with sessions() as db:
        db.add(
            ResearchStudy(
                id="test",
                user_id=1,
                strategy_id="s",
                status="exploring",
                train_start=now,
                train_end=now,
                oos_end=now,
            )
        )
        db.commit()
    with sessions() as first, sessions() as second:
        current = first.get(ResearchStudy, "test")
        stale = second.get(ResearchStudy, "test")
        api_module._transition_study(first, current, "training")
        with pytest.raises(HTTPException) as error:
            api_module._transition_study(second, stale, "frozen")
        assert error.value.status_code == 409
        assert second.get(ResearchStudy, "test").status == "training"
    engine.dispose()


def test_years_use_unsampled_equity_and_do_not_hide_ambiguous_entries():
    from app.services.backtest import BacktestResult

    frames = {"AAA": wave(1.0), "BBB": wave(1.0), "SPY": wave(0.5)}
    result = BacktestResult(
        metrics={
            "intrabar_ambiguous": 2,
            "intrabar_resolved": 1,
            "intrabar_scenarios": {
                "optimistic": {"total_return_pct": 8.0},
                "conservative": {"total_return_pct": 5.0},
            },
        },
        equity_curve=[],
        benchmark_curve=[],
        trades=[{"symbol": "AAA", "pnl": 5, "exit_time": "2025-04-01T14:30:00Z"}],
        year_marks={2024: (70, 110), 2025: (105, 121)},
    )
    report = research.breakdown(
        result,
        frames,
        {"initial_cash": 100, "benchmark": "SPY", "symbols": ["AAA", "BBB"]},
        pd.Timestamp("2024-01-01", tz="UTC"),
        pd.Timestamp("2026-01-01", tz="UTC"),
    )
    assert [row["pnl"] for row in report["years"]] == [-30, 35]
    assert [row["return_pct"] for row in report["years"]] == [-30, 50]
    assert [row["benchmark_pct"] for row in report["years"]] == [10, 10]
    assert report["years"][0]["trades"] == 0
    assert report["symbols"][1]["trades"] == 0 and report["symbols"][1]["symbol"] == "BBB"
    assert report["symbols"][1]["excess_contribution_pct"] == pytest.approx(
        -report["symbols"][1]["buy_hold_pct"] / 2, abs=0.001
    )
    assert report["ambiguous_bars"] == 1
    assert report["answers"]["ambiguous_trades"]["answer"]
    assert report["scenario_spread_pct"] == 3


def test_loss_concentration_does_not_pick_the_best_year_or_include_profitable_trades():
    from app.services.backtest import BacktestResult

    trades = [
        {"symbol": key, "exit_time": f"{year}-03-03T15:00:00Z", "pnl": pnl}
        for key, year, pnl in [("AAA", 2024, -20), ("BBB", 2025, -90), ("CCC", 2025, 10)]
    ]
    result = BacktestResult({}, [], [], trades, year_marks={2024: (980, 1000), 2025: (900, 1000)})
    data = research.breakdown(
        result,
        {},
        {"initial_cash": 1000, "benchmark": "SPY"},
        pd.Timestamp("2024-01-01", tz="UTC"),
        pd.Timestamp("2026-01-01", tz="UTC"),
    )
    assert data["concentration_basis"] == "loss"
    assert data["top5_trades_share"] == 1 and data["top_trade_count"] == 2
    assert "BBB" in data["answers"]["single_symbol"]["detail"]
    assert "2025" in data["answers"]["single_year"]["detail"]
    assert "80.0%" in data["answers"]["single_year"]["detail"]


def test_list_get_and_artifact_defer_unused_json_columns_and_count_trials_in_sql(
    auth_app,  # noqa: F811
    monkeypatch,
) -> None:
    from datetime import datetime, timedelta

    from app.models import ResearchArtifact, ResearchStudy
    from sqlalchemy import event, text

    app, sessions = auth_app
    monkeypatch.setattr(api_module, "SessionLocal", sessions)
    app.dependency_overrides[api_module.get_alpaca] = lambda: Broker()

    with TestClient(app) as test_client:
        setup(test_client)
        now = datetime(2025, 1, 1, tzinfo=UTC)
        sample_trial = {
            "id": "t1",
            "label": "原始参数",
            "kind": "base",
            "definition": DEFINITION,
            "definition_hash": "h1",
            "dataset_sha256": "d1",
            "metrics": {"total_return_pct": 1.0},
        }
        with sessions() as db:
            db.add(Strategy(id="s", owner_user_id=1, name="均线", definition=DEFINITION, version=4))
            db.add_all(
                [
                    ResearchStudy(
                        id="study-null",
                        user_id=1,
                        strategy_id="s",
                        strategy_version=4,
                        status="preparing",
                        train_start=now,
                        train_end=now,
                        oos_end=now,
                        parameters={"p": 0},
                        base_definition=DEFINITION,
                        trials=[],
                        frozen_definition=DEFINITION,
                        report={"ok": True},
                        created_at=now,
                        updated_at=now,
                    ),
                    ResearchStudy(
                        id="study-zero",
                        user_id=1,
                        strategy_id="s",
                        strategy_version=4,
                        status="preparing",
                        train_start=now,
                        train_end=now,
                        oos_end=now,
                        parameters={"p": 1},
                        base_definition=DEFINITION,
                        trials=[],
                        frozen_definition=DEFINITION,
                        report={"ok": True},
                        created_at=now + timedelta(seconds=1),
                        updated_at=now + timedelta(seconds=1),
                    ),
                    ResearchStudy(
                        id="study-one",
                        user_id=1,
                        strategy_id="s",
                        strategy_version=4,
                        status="exploring",
                        train_start=now,
                        train_end=now,
                        oos_end=now,
                        parameters={"base_trial_id": "t1"},
                        base_definition=DEFINITION,
                        trials=[sample_trial],
                        frozen_definition=DEFINITION,
                        report={"ok": True},
                        created_at=now + timedelta(seconds=2),
                        updated_at=now + timedelta(seconds=2),
                    ),
                    ResearchStudy(
                        id="study-many",
                        user_id=1,
                        strategy_id="s",
                        strategy_version=4,
                        status="evaluated",
                        train_start=now,
                        train_end=now,
                        oos_end=now,
                        parameters={"base_trial_id": "t1"},
                        base_definition=DEFINITION,
                        trials=[
                            sample_trial,
                            {**sample_trial, "id": "t2"},
                            {**sample_trial, "id": "t3"},
                        ],
                        frozen_trial_id="t1",
                        frozen_definition=DEFINITION,
                        report={"summary": "ok"},
                        created_at=now + timedelta(seconds=3),
                        updated_at=now + timedelta(seconds=3),
                    ),
                ]
            )
            db.add(ResearchArtifact(study_id="study-many", content=b"gz-bytes"))
            db.commit()
            db.execute(text("UPDATE research_studies SET trials = 'null' WHERE id = 'study-null'"))
            db.commit()
            engine = db.get_bind()

        executed_sql: list[str] = []

        def capture_sql(_conn, _cursor, statement, _parameters, _context, _executemany):
            executed_sql.append(statement)

        event.listen(engine, "before_cursor_execute", capture_sql)
        try:
            # 1. GET /api/research/studies: defers all 4 JSON blobs, computes trial_count in SQL, zero lazy loads.
            executed_sql.clear()
            list_res = test_client.get("/api/research/studies")
            assert list_res.status_code == 200
            items = list_res.json()
            assert [item["id"] for item in items] == [
                "study-many",
                "study-one",
                "study-zero",
                "study-null",
            ]
            assert [item["trial_count"] for item in items] == [3, 1, 0, 0]
            assert all(isinstance(item["trial_count"], int) for item in items)
            expected_summary_keys = {
                "id",
                "strategy_id",
                "strategy_version",
                "status",
                "train_start",
                "train_end",
                "oos_end",
                "parameters",
                "trial_count",
                "frozen_trial_id",
                "frozen_at",
                "error",
                "created_at",
                "updated_at",
            }
            assert all(set(item.keys()) == expected_summary_keys for item in items)

            study_queries = [sql for sql in executed_sql if "research_studies" in sql]
            assert len(study_queries) == 1, (
                f"Expected single query without lazy loads, got: {study_queries}"
            )
            list_sql = study_queries[0]
            select_clause = list_sql.split("FROM")[0]
            assert "json_array_length" in select_clause.lower()
            assert "base_definition" not in select_clause
            assert "frozen_definition" not in select_clause
            assert "report" not in select_clause
            # Ensure research_studies.trials only appears inside json_array_length(...), never as a raw projected column.
            stripped_select = select_clause.lower().replace(
                "json_array_length(research_studies.trials)", ""
            )
            assert "trials" not in stripped_select

            # 2. GET /api/research/studies/{study_id}: defers base_definition and frozen_definition.
            executed_sql.clear()
            detail_res = test_client.get("/api/research/studies/study-many")
            assert detail_res.status_code == 200
            detail = detail_res.json()
            assert detail["id"] == "study-many"
            assert detail["trial_count"] == 3
            assert len(detail["trials"]) == 3
            assert all("definition" not in trial for trial in detail["trials"])
            assert detail["report"] == {"summary": "ok"}

            detail_queries = [sql for sql in executed_sql if "research_studies" in sql]
            assert len(detail_queries) == 1, (
                f"Expected single query without lazy loads, got: {detail_queries}"
            )
            detail_select = detail_queries[0].split("FROM")[0]
            assert "base_definition" not in detail_select
            assert "frozen_definition" not in detail_select
            assert "trials" in detail_select
            assert "report" in detail_select

            # 3. GET /api/research/studies/{study_id}/artifact: defers all 4 JSON blobs on ownership check.
            executed_sql.clear()
            artifact_res = test_client.get("/api/research/studies/study-many/artifact")
            assert artifact_res.status_code == 200
            assert artifact_res.content == b"gz-bytes"

            artifact_study_queries = [sql for sql in executed_sql if "research_studies" in sql]
            assert len(artifact_study_queries) == 1
            artifact_select = artifact_study_queries[0].split("FROM")[0]
            for col in ("base_definition", "trials", "frozen_definition", "report"):
                assert col not in artifact_select
        finally:
            event.remove(engine, "before_cursor_execute", capture_sql)
