"""Checklist 08: trials on the training window, one frozen out-of-sample evaluation."""

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app import api as api_module
from app.models import Strategy
from app.services import research
from tests.test_auth import auth_app, csrf_header, setup  # noqa: F401

DEFINITION = {
    "name": "均线", "symbols": ["AAA", "BBB"], "timeframe": "1Day", "warmup_bars": 30,
    "entry": {"children": [{"type": "condition", "left": {"kind": "price", "field": "close"}, "operator": ">",
                            "right": {"kind": "indicator", "indicator": "SMA", "params": {"period": 10}}}]},
    "exit": {"children": [{"type": "condition", "left": {"kind": "price", "field": "close"}, "operator": "<",
                           "right": {"kind": "indicator", "indicator": "SMA", "params": {"period": 20}}}]},
    "position": {"mode": "percent_equity", "value": 8},
    "order": {"stop_loss": {"value": 5}, "take_profit": {"value": 12}},
    "risk": {"max_symbol_pct": 50},
}


def wave(seed: float, days: int = 700) -> pd.DataFrame:
    index = pd.date_range("2024-01-01 05:00", periods=days, freq="D", tz="UTC")
    import numpy as np
    closes = 100 + 10 * np.sin(np.arange(days) / (9 + seed)) + np.arange(days) * 0.02 * seed
    return pd.DataFrame({"open": closes, "high": closes * 1.01, "low": closes * 0.99, "close": closes,
                         "volume": 1e6}, index=index)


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
    assert "SMA.period 10 → 8" in labels and "SMA.period 20 → 24" in labels and "止损 5 → 6" in labels
    for _label, definition in variants:
        changed = sum(1 for path in [("entry",), ("exit",), ("order",)] if definition[path[0]] != DEFINITION[path[0]])
        assert changed == 1


def test_study_workflow_enforces_freeze_before_one_evaluation(client) -> None:
    headers = csrf_header(client)
    created = client.post("/api/research/studies", headers=headers, json={
        "strategy_id": "s", "train_start": "2024-03-01T00:00:00Z", "train_end": "2025-03-01T00:00:00Z",
        "oos_end": "2025-11-30T00:00:00Z", "benchmark": "SPY"})
    assert created.status_code == 202, created.text
    study_id = created.json()["id"]
    study = client.get(f"/api/research/studies/{study_id}").json()
    assert study["status"] == "exploring" and study["trial_count"] == 1
    assert study["parameters"]["dataset_sha256"]

    early = client.post(f"/api/research/studies/{study_id}/evaluate", headers=headers)
    assert early.status_code == 409  # must freeze first

    assert client.post(f"/api/research/studies/{study_id}/trials", headers=headers,
                       json={"mode": "neighbors"}).status_code == 202
    study = client.get(f"/api/research/studies/{study_id}").json()
    assert study["trial_count"] > 4
    assert study["stability"]["neighbors"] == study["trial_count"] - 1
    assert all(trial["dataset_sha256"] == study["parameters"]["dataset_sha256"] for trial in study["trials"])

    base = study["trials"][0]
    frozen = client.post(f"/api/research/studies/{study_id}/freeze", headers=headers, json={"trial_id": base["id"]})
    assert frozen.json()["status"] == "frozen"
    assert client.post(f"/api/research/studies/{study_id}/trials", headers=headers,
                       json={"mode": "neighbors"}).status_code == 409

    assert client.post(f"/api/research/studies/{study_id}/evaluate", headers=headers).status_code == 202
    study = client.get(f"/api/research/studies/{study_id}").json()
    report = study["report"]
    assert study["status"] == "evaluated"
    assert report["trial_count"] == study["trial_count"]
    assert [row["label"] for row in report["stress"]][:3] == ["基准成本", "滑点 ×2", "滑点 ×3"]
    assert set(report["breakdown"]["answers"]) == {"single_symbol", "single_year", "ambiguous_trades"}
    assert [row["year"] for row in report["breakdown"]["years"]] == [2025], report["out_of_sample"]
    assert report["dataset_sha256"] == study["parameters"]["dataset_sha256"]
    again = client.post(f"/api/research/studies/{study_id}/evaluate", headers=headers)
    assert again.status_code == 409 and "不能重复评估" in again.json()["detail"]
    artifact = client.get(f"/api/research/studies/{study_id}/artifact")
    frames, meta = research.unpack_study_data(artifact.content)
    assert set(frames) == {"AAA", "BBB", "SPY"} and meta["timeframe"] == "1Day"


def test_breakdown_lists_every_year_and_explains_single_symbol_strategies() -> None:
    from types import SimpleNamespace
    from datetime import datetime, timezone
    frames = {"AAA": wave(1.0), "SPY": wave(0.5)}
    result = SimpleNamespace(trades=[{"symbol": "AAA", "pnl": 500.0, "exit_time": "2025-06-02T05:00:00+00:00"}],
                             metrics={})
    report = research.breakdown(result, frames, {"initial_cash": 100_000, "benchmark": "SPY", "symbols": ["AAA"]},
                                datetime(2024, 3, 1, tzinfo=timezone.utc), datetime(2025, 11, 1, tzinfo=timezone.utc))
    years = {row["year"]: row for row in report["years"]}
    assert set(years) == {2024, 2025}
    assert years[2024]["pnl"] == 0 and years[2024]["benchmark_pct"] is not None
    assert "只交易 AAA 一只股票" in report["answers"]["single_symbol"]["detail"]
