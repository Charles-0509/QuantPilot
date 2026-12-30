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
        tasks: list[dict[str, Any]] | None = None,
        insights: list[dict[str, Any]] | None = None,
        assessments: list[dict[str, Any]] | None = None,
        goals: list[dict[str, Any]] | None = None,
    ) -> None:
        self.open_prs = open_prs or []
        self.tasks = tasks or []
        self.insights = insights or []
        self.assessments = assessments or []
        self.goals = goals or []
        self.post_calls: list[tuple[str, dict[str, Any] | None]] = []
        self.tracking_updates: list[dict[str, Any]] = []
        self._task_seq = 0

    def gh_open_stitch_prs(self, repo: str) -> list[dict[str, Any]]:
        return [pr for pr in self.open_prs if feeder.is_stitch_pr(pr)]

    def stitch_list_all(self, path: str, *keys: str, max_pages: int = 20) -> list[dict[str, Any]]:
        if path.endswith("/tasks"):
            return list(self.tasks)
        if path.endswith("/insights"):
            return list(self.insights)
        if path.endswith("/assessments"):
            return list(self.assessments)
        if path.endswith("/goals"):
            return list(self.goals)
        return []

    def stitch_api(
        self,
        path: str,
        *,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
        timeout: int = 90,
    ) -> Any:
        self.post_calls.append((f"{method} {path}", payload))
        if method == "POST" and path.endswith("/tasks"):
            self._task_seq += 1
            return {"name": f"workspaces/ws1/tasks/task-{self._task_seq}"}
        return {"ok": True}

    def gh_upsert_tracking_issue(self, repo: str, payload: dict[str, Any]) -> int:
        self.tracking_updates.append(payload)
        return 999


def test_select_batch_solutions_dedupes_insights_and_ranks_priority() -> None:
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
            "confidence": {"value": 99},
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
            "name": "workspaces/ws1/assessments/a2-secondary",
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
            "title": "Dismissed insight",
            "insights": ["workspaces/ws1/insights/i3"],
            "taskCreated": False,
        },
        {
            "name": "workspaces/ws1/assessments/a4-already-tasked",
            "title": "Already tasked",
            "insights": ["workspaces/ws1/insights/i1"],
            "taskCreated": True,
        },
    ]

    picked = feeder.select_batch_solutions(
        insights=insights,
        assessments=assessments,
        tasks=[],
        started_assessments=set(),
        batch_size=6,
    )
    assert [item["name"] for item in picked] == [
        "workspaces/ws1/assessments/a2-primary",
        "workspaces/ws1/assessments/a1",
    ]


def test_run_cycle_starts_batch_waits_and_marks_ready_for_review(tmp_path: Path) -> None:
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

    # Tick 1: starts batch of 6 and marks tracking issue as building.
    res1 = feeder.run_cycle(
        runner=runner,
        repo="Charles-0509/QuantPilot",
        workspace_id="ws1",
        state_path=state_path,
        batch_size=6,
        now=now,
    )
    assert res1["action"] == "started_batch"
    assert res1["started_count"] == 6
    assert len(runner.post_calls) == 6
    assert runner.tracking_updates[-1]["state"] == "building"

    # Tick 2: 2 tasks still ACTIVE -> stays building, starts no new tasks.
    runner.tasks = [
        {"name": f"workspaces/ws1/tasks/task-{n}", "state": "ACTIVE" if n <= 2 else "COMPLETED"}
        for n in range(1, 7)
    ]
    runner.open_prs = [
        {
            "number": 110 + n,
            "author": {"login": "app/google-labs-stitch"},
            "headRefName": f"stitch/fix-{n}",
        }
        for n in range(3, 7)
    ]
    res2 = feeder.run_cycle(
        runner=runner,
        repo="Charles-0509/QuantPilot",
        workspace_id="ws1",
        state_path=state_path,
        batch_size=6,
        now=now + timedelta(minutes=10),
    )
    assert res2["action"] == "waiting_for_tasks"
    assert runner.tracking_updates[-1]["state"] == "building"
    assert len(runner.post_calls) == 6

    # Tick 3: all 6 tasks completed -> flips tracking issue to ready_for_review.
    for task in runner.tasks:
        task["state"] = "COMPLETED"
    res3 = feeder.run_cycle(
        runner=runner,
        repo="Charles-0509/QuantPilot",
        workspace_id="ws1",
        state_path=state_path,
        batch_size=6,
        now=now + timedelta(minutes=25),
    )
    assert res3["action"] == "ready_for_review"
    assert runner.tracking_updates[-1]["state"] == "ready_for_review"
    assert runner.tracking_updates[-1]["pr_numbers"] == [113, 114, 115, 116]

    # Tick 4: Cloud reviewer merged all PRs -> clears old batch and immediately launches #7.
    runner.open_prs = []
    res4 = feeder.run_cycle(
        runner=runner,
        repo="Charles-0509/QuantPilot",
        workspace_id="ws1",
        state_path=state_path,
        batch_size=6,
        now=now + timedelta(minutes=45),
    )
    assert res4["action"] == "started_batch"
    assert res4["assessment_names"] == ["workspaces/ws1/assessments/a7"]


def test_run_cycle_generates_solutions_and_insights_when_empty(tmp_path: Path) -> None:
    now = datetime(2026, 12, 30, 3, 0, tzinfo=UTC)
    state_path = tmp_path / "state.json"

    # Untriaged insight without solutions -> triggers assessments:generate.
    runner = FakeRunner(
        insights=[{"name": "workspaces/ws1/insights/i1", "state": "ACTIVE", "priority": "P1"}],
        assessments=[],
        goals=[{"name": "workspaces/ws1/goals/g1", "states": []}],
    )
    res_sol = feeder.run_cycle(
        runner=runner,
        repo="Charles-0509/QuantPilot",
        workspace_id="ws1",
        state_path=state_path,
        batch_size=6,
        now=now,
    )
    assert res_sol["action"] == "generated_solutions"
    assert runner.post_calls == [
        ("POST workspaces/ws1/assessments:generate", {"insights": ["workspaces/ws1/insights/i1"]})
    ]

    # No insights left -> triggers insights/generate once per cooldown window.
    runner.insights = []
    runner.post_calls.clear()
    res_ins = feeder.run_cycle(
        runner=runner,
        repo="Charles-0509/QuantPilot",
        workspace_id="ws1",
        state_path=state_path,
        batch_size=6,
        now=now + timedelta(minutes=5),
    )
    assert res_ins["action"] == "generated_insights"
    assert runner.post_calls == [
        ("POST workspaces/ws1/insights/generate", {"goals": ["workspaces/ws1/goals/g1"]})
    ]

    # Immediately re-running within cooldown stays idle.
    runner.post_calls.clear()
    res_idle = feeder.run_cycle(
        runner=runner,
        repo="Charles-0509/QuantPilot",
        workspace_id="ws1",
        state_path=state_path,
        batch_size=6,
        now=now + timedelta(minutes=20),
    )
    assert res_idle["action"] == "idle"
    assert runner.post_calls == []


def test_tracking_issue_roundtrip_and_pr_filter() -> None:
    payload = {
        "state": "ready_for_review",
        "batch_id": "20261230T030000Z",
        "expected_tasks": 6,
        "completed_tasks": 6,
        "failed_tasks": 0,
        "pr_numbers": [101, 102],
        "updated_at": "2026-12-30T03:20:00+00:00",
    }
    body = feeder.render_tracking_issue_body(payload)
    assert feeder.parse_tracking_issue_state(body) == payload

    assert feeder.is_stitch_pr({"author": {"login": "app/google-labs-stitch"}, "headRefName": "x"})
    assert feeder.is_stitch_pr({"author": {"login": "someone"}, "headRefName": "stitch/fix-1"})
    assert not feeder.is_stitch_pr(
        {"author": {"login": "app/dependabot"}, "headRefName": "dependabot/npm/vite"}
    )
