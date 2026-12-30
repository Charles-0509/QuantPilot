from __future__ import annotations

import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "stitch-loop-feeder.py"
SPEC = importlib.util.spec_from_file_location("stitch_loop_feeder", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
feeder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(feeder)


class FakeRunner:
    def __init__(
        self,
        *,
        open_prs: list[dict[str, Any]] | None = None,
        insights: list[dict[str, Any]] | None = None,
        assessments: list[dict[str, Any]] | None = None,
        goals: list[dict[str, Any]] | None = None,
        tracking_issue_body: str | None = None,
    ) -> None:
        self.open_prs = open_prs or []
        self.insights = insights or []
        self.assessments = assessments or []
        self.goals = goals or []
        self.tracking_issue_body = tracking_issue_body
        self.api_calls: list[tuple[str, dict[str, Any] | None]] = []
        self.tracking_updates: list[tuple[dict[str, Any], list[dict[str, Any]] | None]] = []

    def gh_open_stitch_prs(self, repo: str) -> list[dict[str, Any]]:
        return [pr for pr in self.open_prs if feeder.is_stitch_pr(pr)]

    def gh_find_tracking_issue(self, repo: str) -> dict[str, Any] | None:
        if self.tracking_issue_body is None:
            return None
        return {
            "number": 999,
            "title": feeder.TRACKING_ISSUE_TITLE,
            "body": self.tracking_issue_body,
        }

    def gh_upsert_tracking_issue(
        self,
        repo: str,
        payload: dict[str, Any],
        solutions: list[dict[str, Any]] | None = None,
    ) -> int:
        self.tracking_updates.append((payload, solutions))
        self.tracking_issue_body = feeder.render_tracking_issue_body(payload, solutions=solutions)
        return 999

    def stitch_list_all(self, path: str, *keys: str, max_pages: int = 20) -> list[dict[str, Any]]:
        if path.endswith("/insights"):
            return list(self.insights)
        if path.endswith("/assessments"):
            return list(self.assessments)
        if path.endswith("/goals"):
            return list(self.goals)
        return []

    def stitch_get_assessment(self, workspace_id: str, assessment_id: str) -> dict[str, Any]:
        for item in self.assessments:
            if feeder.extract_id(str(item.get("name") or item.get("id"))) == assessment_id:
                return {
                    **item,
                    "spec": {
                        "summary": f"Summary for {assessment_id}",
                        "specMarkdown": f"## Spec for {assessment_id}\n- Fix detail",
                    },
                }
        return {}

    def stitch_api(
        self,
        path: str,
        *,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
        timeout: int = 90,
    ) -> Any:
        self.api_calls.append((f"{method} {path}", payload))
        return {"success": True, "data": {}}


def test_unwrap_stitch_success_envelope_and_selection() -> None:
    wrapped = {
        "success": True,
        "data": {
            "resource": "workspaces",
            "items": [{"id": "ws1", "displayName": "QuantPilot"}],
        },
    }
    items, token = feeder.extract_list(wrapped, "workspaces")
    assert items == [{"id": "ws1", "displayName": "QuantPilot"}]
    assert token is None

    insights = [
        {
            "name": "workspaces/ws1/insights/i1",
            "state": "ACTIVE",
            "priority": {"value": "P2"},
            "confidence": {"value": 80},
        },
        {
            "name": "workspaces/ws1/insights/i2",
            "state": "ACTIVE",
            "priority": {"value": "P0"},
            "confidence": {"value": 95},
        },
        {
            "name": "workspaces/ws1/insights/i3",
            "state": "DISMISSED",
            "priority": {"value": "P0"},
        },
    ]
    assessments = [
        {
            "name": "workspaces/ws1/assessments/a1",
            "title": "P2 solution",
            "insights": ["workspaces/ws1/insights/i1"],
            "taskCreated": False,
        },
        {
            "name": "workspaces/ws1/assessments/a2-alt",
            "title": "P0 alt",
            "insights": ["workspaces/ws1/insights/i2"],
            "solutionSetInfo": {"isPrimary": False, "recommendedRank": 2},
            "taskCreated": False,
        },
        {
            "name": "workspaces/ws1/assessments/a2-primary",
            "title": "P0 primary",
            "insights": ["workspaces/ws1/insights/i2"],
            "solutionSetInfo": {"isPrimary": True, "recommendedRank": 1},
            "taskCreated": False,
        },
        {
            "name": "workspaces/ws1/assessments/a3-dismissed",
            "title": "Dismissed",
            "insights": ["workspaces/ws1/insights/i3"],
            "taskCreated": False,
        },
    ]

    picked = feeder.select_batch_solutions(
        workspace_id="ws1",
        insights=insights,
        assessments=assessments,
        processed_assessments=set(),
        batch_size=6,
    )
    assert [item["name"] for item in picked] == [
        "workspaces/ws1/assessments/a2-primary",
        "workspaces/ws1/assessments/a1",
    ]


def test_sync_issues_cycle_queues_batch_waits_for_cloud_and_advances(tmp_path: Path) -> None:
    now = datetime(2026, 12, 30, 3, 0, tzinfo=UTC)
    state_path = tmp_path / "state.json"
    insights = [
        {"name": f"workspaces/ws1/insights/i{n}", "state": "ACTIVE", "priority": "P1"}
        for n in range(1, 8)
    ]
    assessments = [
        {
            "name": f"workspaces/ws1/assessments/a{n}",
            "title": f"Fix {n}",
            "insights": [f"workspaces/ws1/insights/i{n}"],
            "taskCreated": False,
        }
        for n in range(1, 8)
    ]
    runner = FakeRunner(insights=insights, assessments=assessments)

    # Tick 1: publishes batch of 6 solutions with specs to tracking issue.
    res1 = feeder.run_cycle(
        runner=runner,
        repo="Charles-0509/QuantPilot",
        workspace_id="ws1",
        state_path=state_path,
        mode="sync-issues",
        batch_size=6,
        now=now,
    )
    assert res1["action"] == "queued_solution_batch"
    assert res1["count"] == 6
    payload1, solutions1 = runner.tracking_updates[-1]
    assert payload1["state"] == "ready_for_implementation"
    assert solutions1 is not None and len(solutions1) == 6
    assert "## Spec for a1" in solutions1[0]["spec_markdown"]

    # Tick 2: while tracking issue is still ready_for_implementation, waits cleanly.
    res2 = feeder.run_cycle(
        runner=runner,
        repo="Charles-0509/QuantPilot",
        workspace_id="ws1",
        state_path=state_path,
        mode="sync-issues",
        batch_size=6,
        now=now + timedelta(minutes=10),
    )
    assert res2["action"] == "waiting_for_cloud_agent"

    # Tick 3: cloud agent finishes and flips issue to idle -> feeder queues solution #7.
    runner.tracking_issue_body = feeder.render_tracking_issue_body(
        {
            "mode": "sync-issues",
            "state": "idle",
            "batch_id": payload1["batch_id"],
            "completed_assessments": payload1["assessment_names"],
            "pr_numbers": [],
            "updated_at": (now + timedelta(minutes=35)).isoformat(),
        }
    )
    res3 = feeder.run_cycle(
        runner=runner,
        repo="Charles-0509/QuantPilot",
        workspace_id="ws1",
        state_path=state_path,
        mode="sync-issues",
        batch_size=6,
        now=now + timedelta(minutes=40),
    )
    assert res3["action"] == "queued_solution_batch"
    assert res3["assessment_names"] == ["workspaces/ws1/assessments/a7"]


def test_autonomous_loops_mode_sets_submit_assets_and_refreshes_insights(tmp_path: Path) -> None:
    now = datetime(2026, 12, 30, 3, 0, tzinfo=UTC)
    state_path = tmp_path / "state.json"
    runner = FakeRunner(
        goals=[
            {
                "name": "workspaces/ws1/goals/g1",
                "autonomyLevel": "CREATE_SUGGESTIONS",
                "states": [],
            }
        ]
    )

    res1 = feeder.run_cycle(
        runner=runner,
        repo="Charles-0509/QuantPilot",
        workspace_id="ws1",
        state_path=state_path,
        mode="autonomous-loops",
        now=now,
    )
    assert res1["action"] == "updated_autonomy_level"
    assert runner.api_calls == [
        ("PATCH workspaces/ws1/goals/g1", {"autonomyLevel": "SUBMIT_ASSETS"})
    ]

    # Once already SUBMIT_ASSETS, refreshes insights after cooldown.
    runner.goals[0]["autonomyLevel"] = "SUBMIT_ASSETS"
    runner.api_calls.clear()
    res2 = feeder.run_cycle(
        runner=runner,
        repo="Charles-0509/QuantPilot",
        workspace_id="ws1",
        state_path=state_path,
        mode="autonomous-loops",
        now=now + timedelta(minutes=10),
    )
    assert res2["action"] == "generated_insights"
    assert runner.api_calls == [
        ("POST workspaces/ws1/insights/generate", {"goals": ["workspaces/ws1/goals/g1"]})
    ]


def test_tracking_issue_roundtrip_and_pr_filter() -> None:
    payload = {
        "mode": "sync-issues",
        "state": "ready_for_implementation",
        "batch_id": "20261230T030000Z",
        "assessment_names": ["workspaces/ws1/assessments/a1"],
        "pr_numbers": [],
        "updated_at": "2026-12-30T03:20:00+00:00",
    }
    body = feeder.render_tracking_issue_body(payload)
    assert feeder.parse_tracking_issue_state(body) == payload
    assert feeder.is_stitch_pr({"author": {"login": "app/google-labs-stitch"}, "headRefName": "x"})
    assert not feeder.is_stitch_pr(
        {"author": {"login": "app/dependabot"}, "headRefName": "dependabot/npm/vite"}
    )
