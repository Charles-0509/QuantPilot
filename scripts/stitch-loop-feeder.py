#!/usr/bin/env python3
"""Autonomous local batch feeder for Google Stitch Loop.

Runs on a developer machine in a Stitch-supported region (via cron, launchd,
systemd, or ``--daemon``). Coordinates with the cloud PR review/merge agent
through open GitHub PRs and a single ``[Stitch Autopilot] Batch Status`` issue:

1. Never launches a new batch while Stitch tasks are running or Stitch PRs are open.
2. Selects a batch of 5-8 non-conflicting solutions (at most one per insight,
   ranked by insight priority/confidence and solution recommendation rank).
3. Starts the whole batch in parallel via ``POST v2alpha/workspaces/{id}/tasks``.
4. Tracks task completion and flips the GitHub tracking issue from ``building``
   to ``ready_for_review`` once all tasks in the batch finish (or time out).
5. Automatically generates solutions for untriaged insights and refreshes loop
   insights when the backlog empties.

Uses only the Python 3.12 standard library plus local ``stitch`` and ``gh`` CLIs.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import re
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]

logger = logging.getLogger("stitch-loop-feeder")

DEFAULT_REPO = "Charles-0509/QuantPilot"
DEFAULT_BATCH_SIZE = 6
DEFAULT_MAX_BATCH_WAIT_MINUTES = 90
DEFAULT_INSIGHT_COOLDOWN_HOURS = 6.0
DEFAULT_SOLUTION_COOLDOWN_MINUTES = 30.0
DEFAULT_POLL_INTERVAL_SECONDS = 300

TRACKING_ISSUE_TITLE = "[Stitch Autopilot] Batch Status"
STATE_MARKER_START = "<!-- stitch-autopilot-state:start -->"
STATE_MARKER_END = "<!-- stitch-autopilot-state:end -->"

STITCH_PR_AUTHORS = frozenset({"google-labs-stitch", "app/google-labs-stitch"})
ACTIVE_TASK_STATES = frozenset({"ACTIVE", "QUEUED", "BLOCKED", "AWAITING_USER_INPUT"})
TERMINAL_TASK_STATES = frozenset({"COMPLETED", "FAILED", "CANCELLED", "CANCELED"})
INACTIVE_INSIGHT_STATES = frozenset({"RESOLVED", "DISMISSED"})
INACTIVE_GOAL_STATES = frozenset({"DELETED", "ARCHIVED"})
BUSY_GOAL_STATES = frozenset({"ANALYZING", "CREATING_ASSETS"})

PRIORITY_RANK = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
LEVEL_RANK = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
RISK_RANK = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}
PR_URL_RE = re.compile(r"/pull/(\d+)(?:$|[/?#])")


def utcnow() -> datetime:
    return datetime.now(UTC)


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def extract_id(resource_name: str | None) -> str:
    if not resource_name:
        return ""
    return resource_name.rstrip("/").split("/")[-1]


def scored_value(field: Any, default: Any = None) -> Any:
    if isinstance(field, dict):
        if "value" in field and field["value"] is not None:
            return field["value"]
        return default
    return default if field is None else field


def unwrap_stitch_payload(raw: Any) -> Any:
    """Handle both raw REST objects and ``{ok, data}`` CLI envelopes."""
    if isinstance(raw, dict) and "data" in raw and ("ok" in raw or "meta" in raw):
        return raw["data"]
    return raw


def extract_list(payload: Any, *keys: str) -> tuple[list[dict[str, Any]], str | None]:
    unwrapped = unwrap_stitch_payload(payload)
    if isinstance(unwrapped, list):
        return [item for item in unwrapped if isinstance(item, dict)], None
    if not isinstance(unwrapped, dict):
        return [], None
    next_token = unwrapped.get("nextPageToken")
    token = str(next_token) if next_token else None
    for key in (*keys, "items"):
        value = unwrapped.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)], token
    return [], token


def is_stitch_pr(pr: dict[str, Any]) -> bool:
    author = pr.get("author")
    login = str(author.get("login") if isinstance(author, dict) else author or "").lower()
    head = str(pr.get("headRefName") or "")
    return login in STITCH_PR_AUTHORS or head.startswith("stitch/")


def is_task_active(task: dict[str, Any]) -> bool:
    if task.get("archived"):
        return False
    state = str(task.get("state") or "").upper()
    if state in TERMINAL_TASK_STATES:
        return False
    if state in ACTIVE_TASK_STATES:
        return True
    # Unknown non-empty state is treated conservatively as active.
    return bool(state)


def extract_pr_numbers_from_task(task: dict[str, Any]) -> list[int]:
    numbers: list[int] = []
    for artifact in task.get("artifacts") or []:
        if not isinstance(artifact, dict):
            continue
        pr = artifact.get("pullRequest")
        if not isinstance(pr, dict):
            continue
        url = str(pr.get("url") or "")
        match = PR_URL_RE.search(url)
        if match:
            numbers.append(int(match.group(1)))
    return numbers


def _solution_sort_key(
    solution: dict[str, Any],
    insights_by_name: dict[str, dict[str, Any]],
) -> tuple[int, float, int, int, int, int, str]:
    linked = [
        insights_by_name[name]
        for name in (solution.get("insights") or [])
        if name in insights_by_name
    ]
    best_priority = min(
        (
            PRIORITY_RANK.get(str(scored_value(item.get("priority"), "P3")).upper(), 3)
            for item in linked
        ),
        default=3,
    )
    best_confidence = max(
        (float(scored_value(item.get("confidence"), 0) or 0) for item in linked),
        default=0.0,
    )
    set_info = solution.get("solutionSetInfo") or {}
    is_primary = 0 if set_info.get("isPrimary") else 1
    rec_rank = set_info.get("recommendedRank")
    rank_val = int(rec_rank) if isinstance(rec_rank, int | float) else 999
    comp = solution.get("comparisonData") or {}
    value_level = str((comp.get("value") or {}).get("level") or "").upper()
    risk_level = str((comp.get("risk") or {}).get("level") or "").upper()
    return (
        best_priority,
        -best_confidence,
        is_primary,
        rank_val,
        LEVEL_RANK.get(value_level, 2),
        RISK_RANK.get(risk_level, 1),
        str(solution.get("name") or ""),
    )


def select_batch_solutions(
    *,
    insights: list[dict[str, Any]],
    assessments: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    started_assessments: set[str],
    batch_size: int,
) -> list[dict[str, Any]]:
    """Choose up to ``batch_size`` non-overlapping solutions (at most one per insight)."""
    insights_by_name: dict[str, dict[str, Any]] = {}
    inactive_insights: set[str] = set()
    for insight in insights:
        name = str(insight.get("name") or "")
        if not name:
            continue
        state = str(insight.get("state") or "ACTIVE").upper()
        if state in INACTIVE_INSIGHT_STATES:
            inactive_insights.add(name)
        else:
            insights_by_name[name] = insight

    tasked_assessments: set[str] = set(started_assessments)
    tasked_insights: set[str] = set()
    for task in tasks:
        for key in ("assessment", "solution"):
            ref = task.get(key)
            if isinstance(ref, str) and ref:
                tasked_assessments.add(ref)
        if is_task_active(task):
            for ins in task.get("insights") or []:
                if isinstance(ins, str) and ins:
                    tasked_insights.add(ins)

    eligible: list[dict[str, Any]] = []
    for item in assessments:
        name = str(item.get("name") or "")
        if not name:
            continue
        if item.get("taskCreated") or name in tasked_assessments:
            continue
        linked = [str(ref) for ref in (item.get("insights") or []) if ref]
        if linked and all(ref in inactive_insights for ref in linked):
            continue
        if any(ref in tasked_insights for ref in linked):
            continue
        eligible.append(item)

    eligible.sort(key=lambda item: _solution_sort_key(item, insights_by_name))

    selected: list[dict[str, Any]] = []
    claimed_insights: set[str] = set()
    for item in eligible:
        linked = [str(ref) for ref in (item.get("insights") or []) if ref]
        if linked and any(ref in claimed_insights for ref in linked):
            continue
        selected.append(item)
        claimed_insights.update(linked)
        if len(selected) >= batch_size:
            break
    return selected


def find_insights_needing_solutions(
    *,
    insights: list[dict[str, Any]],
    assessments: list[dict[str, Any]],
    recent_generated_insights: dict[str, str],
    now: datetime,
    cooldown_minutes: float = DEFAULT_SOLUTION_COOLDOWN_MINUTES,
    limit: int = DEFAULT_BATCH_SIZE,
) -> list[dict[str, Any]]:
    covered: set[str] = set()
    for item in assessments:
        for ref in item.get("insights") or []:
            if isinstance(ref, str) and ref:
                covered.add(ref)

    cutoff = now - timedelta(minutes=cooldown_minutes)
    candidates: list[dict[str, Any]] = []
    for insight in insights:
        name = str(insight.get("name") or "")
        if not name or name in covered:
            continue
        state = str(insight.get("state") or "ACTIVE").upper()
        if state in INACTIVE_INSIGHT_STATES:
            continue
        last_gen = parse_iso(recent_generated_insights.get(name))
        if last_gen is not None and last_gen > cutoff:
            continue
        candidates.append(insight)

    candidates.sort(
        key=lambda item: (
            PRIORITY_RANK.get(str(scored_value(item.get("priority"), "P3")).upper(), 3),
            -float(scored_value(item.get("confidence"), 0) or 0),
            str(item.get("name") or ""),
        )
    )
    return candidates[:limit]


def render_tracking_issue_body(payload: dict[str, Any]) -> str:
    state = payload.get("state", "idle")
    batch_id = payload.get("batch_id") or "—"
    expected = payload.get("expected_tasks", 0)
    completed = payload.get("completed_tasks", 0)
    failed = payload.get("failed_tasks", 0)
    prs = payload.get("pr_numbers") or []
    pr_text = ", ".join(f"#{num}" for num in prs) if prs else "无"
    updated_at = payload.get("updated_at") or utcnow().isoformat()
    note = payload.get("note") or ""

    lines = [
        "# Stitch Loop Autopilot — Batch Coordination Status",
        "",
        "本 Issue 由本地 `scripts/stitch-loop-feeder.py` 与云端自动审校合并 Agent 共同维护，请勿手动删除。",
        "",
        f"- **State**: `{state}`",
        f"- **Batch ID**: `{batch_id}`",
        f"- **Tasks**: `{completed}` completed / `{failed}` failed / `{expected}` expected",
        f"- **Open Stitch PRs**: {pr_text}",
        f"- **Updated (UTC)**: `{updated_at}`",
    ]
    if note:
        lines.append(f"- **Note**: {note}")
    lines.extend(
        [
            "",
            STATE_MARKER_START,
            "```json",
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
            "```",
            STATE_MARKER_END,
            "",
        ]
    )
    return "\n".join(lines)


def parse_tracking_issue_state(body: str | None) -> dict[str, Any] | None:
    if not body:
        return None
    start = body.find(STATE_MARKER_START)
    end = body.find(STATE_MARKER_END)
    if start == -1 or end == -1 or end <= start:
        return None
    block = body[start + len(STATE_MARKER_START) : end]
    block = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", block, flags=re.DOTALL)
    try:
        parsed = json.loads(block)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


class CommandError(RuntimeError):
    pass


class CommandRunner:
    """Thin subprocess wrapper for ``stitch`` and ``gh`` CLIs."""

    def __init__(self, *, stitch_bin: str = "stitch", gh_bin: str = "gh") -> None:
        self.stitch_bin = stitch_bin
        self.gh_bin = gh_bin

    def run_json(self, cmd: list[str], *, timeout: int = 90) -> Any:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            raise CommandError(
                f"Command failed ({result.returncode}): {' '.join(cmd[:4])}: {detail}"
            )
        stdout = result.stdout.strip()
        if not stdout:
            return {}
        try:
            return json.loads(stdout)
        except json.JSONDecodeError as exc:
            raise CommandError(f"Invalid JSON from {' '.join(cmd[:4])}: {stdout[:300]}") from exc

    def stitch_api(
        self,
        path: str,
        *,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
        timeout: int = 90,
    ) -> Any:
        cmd = [self.stitch_bin, "api", path, "--format", "json", "-q"]
        if method.upper() == "GET":
            cmd.append("--no-cache")
        else:
            cmd.extend(["-X", method.upper(), "-y"])
        if payload is not None:
            cmd.extend(["--json", json.dumps(payload, ensure_ascii=False)])
        return self.run_json(cmd, timeout=timeout)

    def stitch_list_all(self, path: str, *keys: str, max_pages: int = 20) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        page_token: str | None = None
        for _ in range(max_pages):
            full_path = f"{path}?pageToken={page_token}" if page_token else path
            raw = self.stitch_api(full_path)
            batch, next_token = extract_list(raw, *keys)
            items.extend(batch)
            if not next_token:
                break
            page_token = next_token
        return items

    def gh_open_stitch_prs(self, repo: str) -> list[dict[str, Any]]:
        raw = self.run_json(
            [
                self.gh_bin,
                "pr",
                "list",
                "--repo",
                repo,
                "--state",
                "open",
                "--limit",
                "100",
                "--json",
                "number,title,author,headRefName,createdAt,url",
            ]
        )
        if not isinstance(raw, list):
            return []
        return [pr for pr in raw if isinstance(pr, dict) and is_stitch_pr(pr)]

    def gh_find_tracking_issue(self, repo: str) -> dict[str, Any] | None:
        raw = self.run_json(
            [
                self.gh_bin,
                "issue",
                "list",
                "--repo",
                repo,
                "--state",
                "open",
                "--search",
                f'"{TRACKING_ISSUE_TITLE}" in:title',
                "--limit",
                "10",
                "--json",
                "number,title,body",
            ]
        )
        if not isinstance(raw, list):
            return None
        for issue in raw:
            if isinstance(issue, dict) and issue.get("title") == TRACKING_ISSUE_TITLE:
                return issue
        return None

    def gh_upsert_tracking_issue(self, repo: str, payload: dict[str, Any]) -> int | None:
        body = render_tracking_issue_body(payload)
        existing = self.gh_find_tracking_issue(repo)
        if existing is not None and existing.get("number"):
            number = int(existing["number"])
            result = subprocess.run(
                [self.gh_bin, "issue", "edit", str(number), "--repo", repo, "--body", body],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if result.returncode != 0:
                raise CommandError(
                    f"Failed to update tracking issue #{number}: {(result.stderr or result.stdout).strip()}"
                )
            return number

        result = subprocess.run(
            [
                self.gh_bin,
                "issue",
                "create",
                "--repo",
                repo,
                "--title",
                TRACKING_ISSUE_TITLE,
                "--body",
                body,
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if result.returncode != 0:
            raise CommandError(
                f"Failed to create tracking issue: {(result.stderr or result.stdout).strip()}"
            )
        match = re.search(r"/issues/(\d+)", result.stdout)
        return int(match.group(1)) if match else None


def resolve_workspace_id(
    *,
    explicit: str | None,
    repo: str,
    runner: CommandRunner,
    cwd: Path | None = None,
) -> str:
    if explicit:
        return extract_id(explicit)
    env_ws = os.environ.get("STITCH_WORKSPACE", "").strip()
    if env_ws:
        return extract_id(env_ws)

    stitch_json = (cwd or Path.cwd()) / ".stitch.json"
    if stitch_json.is_file():
        try:
            config = json.loads(stitch_json.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            config = {}
        ws = config.get("workspace") or config.get("workspaceId")
        if isinstance(ws, str) and ws.strip():
            return extract_id(ws.strip())

    workspaces = runner.stitch_list_all("workspaces", "workspaces")
    repo_lower = repo.lower()
    for ws in workspaces:
        repos = ws.get("repositories") or []
        for entry in repos:
            text = json.dumps(entry, ensure_ascii=False).lower()
            if repo_lower in text:
                ws_id = extract_id(str(ws.get("name") or ws.get("id") or ""))
                if ws_id:
                    return ws_id
    if len(workspaces) == 1:
        ws_id = extract_id(str(workspaces[0].get("name") or workspaces[0].get("id") or ""))
        if ws_id:
            return ws_id
    raise CommandError(
        f"Unable to resolve Stitch workspace for {repo}. "
        "Run `stitch config set workspace <id>` or pass --workspace <id>."
    )


def load_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {
            "current_batch": None,
            "started_assessments": [],
            "solution_generation_at": {},
            "last_insight_generation_at": None,
        }
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {
            "current_batch": None,
            "started_assessments": [],
            "solution_generation_at": {},
            "last_insight_generation_at": None,
        }
    data.setdefault("current_batch", None)
    data.setdefault("started_assessments", [])
    data.setdefault("solution_generation_at", {})
    data.setdefault("last_insight_generation_at", None)
    return data


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Cap history lists to keep state file compact over long-running operation.
    started = list(dict.fromkeys(state.get("started_assessments") or []))
    if len(started) > 500:
        state["started_assessments"] = started[-500:]
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    os.replace(tmp, path)


@contextlib.contextmanager
def single_instance_lock(lock_path: Path):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("w", encoding="utf-8")
    try:
        if fcntl is not None:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
        yield True
    finally:
        with contextlib.suppress(OSError):
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def _sync_tracking(
    *,
    runner: CommandRunner,
    repo: str,
    enabled: bool,
    dry_run: bool,
    payload: dict[str, Any],
) -> None:
    if not enabled:
        return
    if dry_run:
        logger.info(
            "[dry-run] Would update tracking issue: %s", json.dumps(payload, ensure_ascii=False)
        )
        return
    try:
        runner.gh_upsert_tracking_issue(repo, payload)
    except CommandError as exc:
        logger.warning("Tracking issue sync failed (non-fatal): %s", exc)


def run_cycle(
    *,
    runner: CommandRunner,
    repo: str,
    workspace_id: str,
    state_path: Path,
    batch_size: int = DEFAULT_BATCH_SIZE,
    max_batch_wait_minutes: int = DEFAULT_MAX_BATCH_WAIT_MINUTES,
    insight_cooldown_hours: float = DEFAULT_INSIGHT_COOLDOWN_HOURS,
    generate_insights: bool = True,
    use_tracking_issue: bool = True,
    dry_run: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    current_time = now or utcnow()
    state = load_state(state_path)

    open_prs = runner.gh_open_stitch_prs(repo)
    open_pr_numbers = sorted(int(pr["number"]) for pr in open_prs if pr.get("number") is not None)
    tasks = runner.stitch_list_all(f"workspaces/{workspace_id}/tasks", "tasks")
    tasks_by_name = {str(task.get("name") or ""): task for task in tasks if task.get("name")}
    active_tasks = [task for task in tasks if is_task_active(task)]

    # 1. Track an in-flight batch launched by this feeder.
    batch = state.get("current_batch")
    if isinstance(batch, dict) and batch.get("task_ids"):
        batch_task_ids = [str(tid) for tid in batch["task_ids"]]
        batch_tasks = [tasks_by_name[tid] for tid in batch_task_ids if tid in tasks_by_name]
        still_active = [task for task in batch_tasks if is_task_active(task)]
        completed = [
            task for task in batch_tasks if str(task.get("state") or "").upper() == "COMPLETED"
        ]
        failed = [
            task
            for task in batch_tasks
            if str(task.get("state") or "").upper() in {"FAILED", "CANCELLED", "CANCELED"}
        ]
        task_prs = sorted(
            {num for task in batch_tasks for num in extract_pr_numbers_from_task(task)}
            | set(open_pr_numbers)
        )
        started_at = parse_iso(batch.get("started_at")) or current_time
        elapsed_min = (current_time - started_at).total_seconds() / 60.0
        timed_out = elapsed_min >= max_batch_wait_minutes

        if still_active and not timed_out:
            payload = {
                "state": "building",
                "batch_id": batch.get("batch_id"),
                "workspace_id": workspace_id,
                "expected_tasks": len(batch_task_ids),
                "completed_tasks": len(completed),
                "failed_tasks": len(failed),
                "active_tasks": len(still_active),
                "task_ids": batch_task_ids,
                "pr_numbers": open_pr_numbers,
                "started_at": batch.get("started_at"),
                "updated_at": current_time.isoformat(),
                "note": f"等待 {len(still_active)} 个 Stitch 任务完成（已运行 {elapsed_min:.0f} 分钟）",
            }
            _sync_tracking(
                runner=runner,
                repo=repo,
                enabled=use_tracking_issue,
                dry_run=dry_run,
                payload=payload,
            )
            return {"action": "waiting_for_tasks", **payload}

        if open_pr_numbers:
            note = (
                "本批 Stitch 任务已全部结束，等待云端 Agent 批量审校与合并"
                if not timed_out
                else f"批次等待超过 {max_batch_wait_minutes} 分钟，先放行已生成的 {len(open_pr_numbers)} 个 PR 审校合并"
            )
            payload = {
                "state": "ready_for_review",
                "batch_id": batch.get("batch_id"),
                "workspace_id": workspace_id,
                "expected_tasks": len(batch_task_ids),
                "completed_tasks": len(completed),
                "failed_tasks": len(failed),
                "active_tasks": len(still_active),
                "task_ids": batch_task_ids,
                "pr_numbers": open_pr_numbers,
                "all_batch_pr_numbers": task_prs,
                "started_at": batch.get("started_at"),
                "updated_at": current_time.isoformat(),
                "note": note,
            }
            _sync_tracking(
                runner=runner,
                repo=repo,
                enabled=use_tracking_issue,
                dry_run=dry_run,
                payload=payload,
            )
            return {"action": "ready_for_review", **payload}

        # No open PRs left and batch tasks are terminal (or timed out): clear batch and continue.
        state["current_batch"] = None
        if not dry_run:
            save_state(state_path, state)
        _sync_tracking(
            runner=runner,
            repo=repo,
            enabled=use_tracking_issue,
            dry_run=dry_run,
            payload={
                "state": "idle",
                "batch_id": batch.get("batch_id"),
                "workspace_id": workspace_id,
                "expected_tasks": len(batch_task_ids),
                "completed_tasks": len(completed),
                "failed_tasks": len(failed),
                "pr_numbers": [],
                "updated_at": current_time.isoformat(),
                "note": "上一批已清空，准备检查下一批建议",
            },
        )

    # 2. Global gate: do not start a new batch if open Stitch PRs or external active tasks exist.
    if open_pr_numbers:
        return {
            "action": "waiting_for_open_prs",
            "pr_numbers": open_pr_numbers,
        }
    if active_tasks:
        return {
            "action": "waiting_for_external_tasks",
            "active_tasks": len(active_tasks),
        }

    # 3. Inspect insights and assessments (solutions) to assemble the next batch.
    insights = runner.stitch_list_all(f"workspaces/{workspace_id}/insights", "insights")
    assessments = runner.stitch_list_all(
        f"workspaces/{workspace_id}/assessments", "assessments", "solutions"
    )
    started_set = set(state.get("started_assessments") or [])
    candidates = select_batch_solutions(
        insights=insights,
        assessments=assessments,
        tasks=tasks,
        started_assessments=started_set,
        batch_size=batch_size,
    )

    # If we have fewer solutions than a full batch, top up solutions for untriaged insights first.
    if len(candidates) < batch_size:
        missing = find_insights_needing_solutions(
            insights=insights,
            assessments=assessments,
            recent_generated_insights=state.get("solution_generation_at") or {},
            now=current_time,
            limit=batch_size - len(candidates),
        )
        if missing:
            insight_names = [str(item["name"]) for item in missing]
            if not dry_run:
                runner.stitch_api(
                    f"workspaces/{workspace_id}/assessments:generate",
                    method="POST",
                    payload={"insights": insight_names},
                )
                gen_map = state.setdefault("solution_generation_at", {})
                for name in insight_names:
                    gen_map[name] = current_time.isoformat()
                save_state(state_path, state)
            return {
                "action": "generated_solutions",
                "insight_count": len(insight_names),
                "insights": insight_names,
                "existing_candidates": len(candidates),
                "dry_run": dry_run,
            }

    # 4. Launch a batch of tasks (equivalent to clicking Start on each selected solution).
    if candidates:
        batch_id = current_time.strftime("%Y%m%dT%H%M%SZ")
        created_task_ids: list[str] = []
        started_names: list[str] = []
        errors: list[str] = []

        for solution in candidates:
            assessment_name = str(solution["name"])
            title = str(solution.get("title") or f"Stitch solution {extract_id(assessment_name)}")
            if dry_run:
                created_task_ids.append(f"dry-run/{extract_id(assessment_name)}")
                started_names.append(assessment_name)
                continue
            try:
                resp = unwrap_stitch_payload(
                    runner.stitch_api(
                        f"workspaces/{workspace_id}/tasks",
                        method="POST",
                        payload={"assessment": assessment_name, "title": title},
                    )
                )
                task_name = str(
                    resp.get("name") or f"workspaces/{workspace_id}/tasks/{resp.get('id', '')}"
                )
                created_task_ids.append(task_name)
                started_names.append(assessment_name)
            except CommandError as exc:
                logger.error("Failed to start task for %s: %s", assessment_name, exc)
                errors.append(f"{assessment_name}: {exc}")

        if created_task_ids:
            batch_record = {
                "batch_id": batch_id,
                "started_at": current_time.isoformat(),
                "task_ids": created_task_ids,
                "assessment_names": started_names,
            }
            if not dry_run:
                state["current_batch"] = batch_record
                state["started_assessments"] = list(
                    dict.fromkeys([*(state.get("started_assessments") or []), *started_names])
                )
                save_state(state_path, state)

            _sync_tracking(
                runner=runner,
                repo=repo,
                enabled=use_tracking_issue,
                dry_run=dry_run,
                payload={
                    "state": "building",
                    "batch_id": batch_id,
                    "workspace_id": workspace_id,
                    "expected_tasks": len(created_task_ids),
                    "completed_tasks": 0,
                    "failed_tasks": 0,
                    "active_tasks": len(created_task_ids),
                    "task_ids": created_task_ids,
                    "pr_numbers": [],
                    "started_at": current_time.isoformat(),
                    "updated_at": current_time.isoformat(),
                    "note": f"已批量启动 {len(created_task_ids)} 个 Stitch Loop 任务，等待 PR 生成",
                },
            )
            return {
                "action": "started_batch",
                "batch_id": batch_id,
                "started_count": len(created_task_ids),
                "task_ids": created_task_ids,
                "assessment_names": started_names,
                "errors": errors,
                "dry_run": dry_run,
            }
        return {"action": "batch_start_failed", "errors": errors}

    # 5. Backlog is empty: trigger a new insight generation cycle if cooldown has elapsed.
    if generate_insights:
        last_gen = parse_iso(state.get("last_insight_generation_at"))
        if last_gen is None or (current_time - last_gen) >= timedelta(hours=insight_cooldown_hours):
            goals = runner.stitch_list_all(
                f"workspaces/{workspace_id}/goals", "goals", "priorities"
            )
            eligible_goals: list[str] = []
            for goal in goals:
                name = str(goal.get("name") or "")
                states = {str(item).upper() for item in (goal.get("states") or [])}
                if not name or (states & INACTIVE_GOAL_STATES) or (states & BUSY_GOAL_STATES):
                    continue
                if goal.get("blocked"):
                    continue
                eligible_goals.append(name)
            if eligible_goals:
                if not dry_run:
                    runner.stitch_api(
                        f"workspaces/{workspace_id}/insights/generate",
                        method="POST",
                        payload={"goals": eligible_goals},
                    )
                    state["last_insight_generation_at"] = current_time.isoformat()
                    save_state(state_path, state)
                return {
                    "action": "generated_insights",
                    "goals": eligible_goals,
                    "dry_run": dry_run,
                }

    return {"action": "idle"}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Batch-trigger Google Stitch Loop solutions and coordinate PR merges."
    )
    parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub repo (owner/name)")
    parser.add_argument(
        "--workspace",
        default=None,
        help="Stitch workspace ID (defaults to STITCH_WORKSPACE, .stitch.json, or auto-discovery)",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help=f"Maximum solutions to start per batch (default: {DEFAULT_BATCH_SIZE})",
    )
    parser.add_argument(
        "--max-batch-wait-minutes",
        type=int,
        default=DEFAULT_MAX_BATCH_WAIT_MINUTES,
        help="Minutes before releasing partially completed batch PRs for review",
    )
    parser.add_argument(
        "--insight-cooldown-hours",
        type=float,
        default=DEFAULT_INSIGHT_COOLDOWN_HOURS,
        help="Minimum hours between automatic insight generation runs",
    )
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=Path(
            os.environ.get(
                "STITCH_FEEDER_STATE_DIR",
                str(Path.home() / ".local/state/quantpilot-stitch-feeder"),
            )
        ),
        help="Directory for local state and lock file",
    )
    parser.add_argument("--stitch-bin", default="stitch", help="Path to stitch CLI binary")
    parser.add_argument("--gh-bin", default="gh", help="Path to gh CLI binary")
    parser.add_argument(
        "--no-generate-insights",
        action="store_true",
        help="Disable automatic insight generation when the solution backlog is empty",
    )
    parser.add_argument(
        "--no-tracking-issue",
        action="store_true",
        help="Do not create or update the GitHub Batch Status coordination issue",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview actions without starting Stitch tasks or editing GitHub",
    )
    parser.add_argument(
        "--daemon",
        action="store_true",
        help="Loop continuously instead of exiting after one check",
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=DEFAULT_POLL_INTERVAL_SECONDS,
        help=f"Polling interval in seconds for --daemon mode (default: {DEFAULT_POLL_INTERVAL_SECONDS})",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    args = build_parser().parse_args(argv)
    if args.batch_size < 1 or args.batch_size > 20:
        logger.error("--batch-size must be between 1 and 20")
        return 2

    runner = CommandRunner(stitch_bin=args.stitch_bin, gh_bin=args.gh_bin)
    state_path = args.state_dir / "state.json"
    lock_path = args.state_dir / "feeder.lock"

    def _run_once() -> int:
        with single_instance_lock(lock_path) as acquired:
            if not acquired:
                logger.info("Another stitch-loop-feeder instance is running; skipping.")
                return 0
            workspace_id = resolve_workspace_id(
                explicit=args.workspace, repo=args.repo, runner=runner
            )
            outcome = run_cycle(
                runner=runner,
                repo=args.repo,
                workspace_id=workspace_id,
                state_path=state_path,
                batch_size=args.batch_size,
                max_batch_wait_minutes=args.max_batch_wait_minutes,
                insight_cooldown_hours=args.insight_cooldown_hours,
                generate_insights=not args.no_generate_insights,
                use_tracking_issue=not args.no_tracking_issue,
                dry_run=args.dry_run,
            )
            print(json.dumps(outcome, ensure_ascii=False))
            return 0

    if not args.daemon:
        try:
            return _run_once()
        except CommandError as exc:
            logger.error("%s", exc)
            return 1

    while True:
        try:
            _run_once()
        except CommandError as exc:
            logger.error("Cycle error (will retry): %s", exc)
        time.sleep(max(30, args.interval))


if __name__ == "__main__":
    sys.exit(main())
