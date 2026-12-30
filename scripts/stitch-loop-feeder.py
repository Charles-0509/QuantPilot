#!/usr/bin/env python3
"""Autonomous local Stitch Loop feeder using official CLI endpoints only.

Runs on a machine in a Stitch-supported region (via cron, launchd, systemd, or
``--daemon``). Because ``@google/stitch`` CLI intentionally restricts ``tasks``
and ``activities`` endpoints, this feeder uses only officially supported Loop
resources (``workspaces``, ``goals``/``loops``, ``insights``, ``assessments``/
``solutions``) and coordinates with the cloud Antigravity scheduled agent via
GitHub PRs and a single ``[Stitch Autopilot] Batch Status`` issue.

Two supported modes:
- ``sync-issues`` (default): selects a batch of 5-8 non-conflicting Stitch
  solutions (at most one per insight), fetches their full ``specMarkdown``, and
  publishes them to ``[Stitch Autopilot] Batch Status`` with
  ``state: "ready_for_implementation"``. The cloud Antigravity agent reviews,
  implements, verifies against ``AGENTS.md``, pushes to ``main``, and resets
  the issue to ``idle`` so this feeder launches the next batch.
- ``autonomous-loops``: sets active loops' ``autonomyLevel`` to
  ``SUBMIT_ASSETS`` via ``PATCH workspaces/{id}/goals/{goalId}`` and keeps
  insights/solutions replenished so Stitch Loop submits PRs natively for the
  cloud agent to review and merge.

Uses only the Python 3.12+ standard library plus local ``stitch`` and ``gh`` CLIs.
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
DEFAULT_MODE = "sync-issues"
DEFAULT_BATCH_SIZE = 6
DEFAULT_INSIGHT_COOLDOWN_HOURS = 6.0
DEFAULT_SOLUTION_COOLDOWN_MINUTES = 30.0
DEFAULT_POLL_INTERVAL_SECONDS = 300
MAX_SPEC_CHARS_PER_SOLUTION = 6000

TRACKING_ISSUE_TITLE = "[Stitch Autopilot] Batch Status"
STATE_MARKER_START = "<!-- stitch-autopilot-state:start -->"
STATE_MARKER_END = "<!-- stitch-autopilot-state:end -->"

STITCH_PR_AUTHORS = frozenset({"google-labs-stitch", "app/google-labs-stitch"})
INACTIVE_INSIGHT_STATES = frozenset({"RESOLVED", "DISMISSED"})
INACTIVE_GOAL_STATES = frozenset({"DELETED", "ARCHIVED"})
BUSY_GOAL_STATES = frozenset({"ANALYZING", "CREATING_ASSETS"})

PRIORITY_RANK = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
LEVEL_RANK = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
RISK_RANK = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}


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
    """Handle raw REST objects and ``{success|ok, data}`` CLI envelopes."""
    if (
        isinstance(raw, dict)
        and "data" in raw
        and ("success" in raw or "ok" in raw or "meta" in raw)
    ):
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
        str(solution.get("name") or solution.get("id") or ""),
    )


def canonical_resource_name(item: dict[str, Any], workspace_id: str, collection: str) -> str:
    name = str(item.get("name") or "").strip()
    if name:
        return name
    item_id = str(item.get("id") or "").strip()
    return f"workspaces/{workspace_id}/{collection}/{item_id}" if item_id else ""


def select_batch_solutions(
    *,
    workspace_id: str,
    insights: list[dict[str, Any]],
    assessments: list[dict[str, Any]],
    processed_assessments: set[str],
    batch_size: int,
) -> list[dict[str, Any]]:
    """Choose up to ``batch_size`` non-overlapping solutions (at most one per insight)."""
    insights_by_name: dict[str, dict[str, Any]] = {}
    inactive_insights: set[str] = set()
    for insight in insights:
        name = canonical_resource_name(insight, workspace_id, "insights")
        if not name:
            continue
        state = str(insight.get("state") or "ACTIVE").upper()
        if state in INACTIVE_INSIGHT_STATES:
            inactive_insights.add(name)
        else:
            insights_by_name[name] = insight

    processed_ids = {extract_id(ref) for ref in processed_assessments if ref}
    eligible: list[dict[str, Any]] = []
    for item in assessments:
        name = canonical_resource_name(item, workspace_id, "assessments")
        if not name:
            continue
        if (
            item.get("taskCreated")
            or name in processed_assessments
            or extract_id(name) in processed_ids
        ):
            continue
        linked = [str(ref) for ref in (item.get("insights") or []) if ref]
        if linked and all(ref in inactive_insights for ref in linked):
            continue
        eligible.append({**item, "name": name})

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
    workspace_id: str,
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
                covered.add(extract_id(ref))

    cutoff = now - timedelta(minutes=cooldown_minutes)
    candidates: list[dict[str, Any]] = []
    for insight in insights:
        name = canonical_resource_name(insight, workspace_id, "insights")
        if not name or name in covered or extract_id(name) in covered:
            continue
        state = str(insight.get("state") or "ACTIVE").upper()
        if state in INACTIVE_INSIGHT_STATES:
            continue
        last_gen = parse_iso(recent_generated_insights.get(name))
        if last_gen is not None and last_gen > cutoff:
            continue
        candidates.append({**insight, "name": name})

    candidates.sort(
        key=lambda item: (
            PRIORITY_RANK.get(str(scored_value(item.get("priority"), "P3")).upper(), 3),
            -float(scored_value(item.get("confidence"), 0) or 0),
            str(item.get("name") or ""),
        )
    )
    return candidates[:limit]


def summarize_solution_for_issue(
    solution: dict[str, Any],
    insights_by_name: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    spec = solution.get("spec") or {}
    summary = str(spec.get("summary") or "").strip()
    markdown = str(spec.get("specMarkdown") or "").strip()
    if len(markdown) > MAX_SPEC_CHARS_PER_SOLUTION:
        markdown = markdown[:MAX_SPEC_CHARS_PER_SOLUTION].rstrip() + "\n...(truncated)"
    comp = solution.get("comparisonData") or {}
    linked_insights = []
    for ref in solution.get("insights") or []:
        ins = insights_by_name.get(ref) or {}
        linked_insights.append(
            {
                "name": ref,
                "title": str(ins.get("title") or extract_id(ref)),
                "priority": str(scored_value(ins.get("priority"), "P3")),
            }
        )
    return {
        "name": str(solution.get("name") or ""),
        "id": extract_id(str(solution.get("name") or "")),
        "title": str(solution.get("title") or extract_id(str(solution.get("name") or ""))),
        "summary": summary,
        "spec_markdown": markdown,
        "value": (comp.get("value") or {}).get("level"),
        "scope": (comp.get("scope") or {}).get("level"),
        "risk": (comp.get("risk") or {}).get("level"),
        "insights": linked_insights,
    }


def render_tracking_issue_body(
    payload: dict[str, Any],
    solutions: list[dict[str, Any]] | None = None,
) -> str:
    state = payload.get("state", "idle")
    mode = payload.get("mode", DEFAULT_MODE)
    batch_id = payload.get("batch_id") or "—"
    prs = payload.get("pr_numbers") or []
    pr_text = ", ".join(f"#{num}" for num in prs) if prs else "无"
    updated_at = payload.get("updated_at") or utcnow().isoformat()
    note = payload.get("note") or ""

    lines = [
        "# Stitch Loop Autopilot — Batch Coordination Status",
        "",
        "本 Issue 由本地 `scripts/stitch-loop-feeder.py` 与云端自动审校/实现合并 Agent 共同维护，请勿手动删除。",
        "",
        f"- **Mode**: `{mode}`",
        f"- **State**: `{state}`",
        f"- **Batch ID**: `{batch_id}`",
        f"- **Batch Solutions**: `{len(payload.get('assessment_names') or [])}`",
        f"- **Open Stitch PRs**: {pr_text}",
        f"- **Updated (UTC)**: `{updated_at}`",
    ]
    if note:
        lines.append(f"- **Note**: {note}")

    if solutions:
        lines.extend(["", "## Queued Stitch Solutions", ""])
        for idx, item in enumerate(solutions, start=1):
            lines.append(f"### {idx}. {item['title']} (`{item['id']}`)")
            meta = []
            if item.get("value"):
                meta.append(f"Value: `{item['value']}`")
            if item.get("scope"):
                meta.append(f"Scope: `{item['scope']}`")
            if item.get("risk"):
                meta.append(f"Risk: `{item['risk']}`")
            if item.get("insights"):
                ins_desc = ", ".join(
                    f"[{ins['priority']}] {ins['title']}" for ins in item["insights"]
                )
                meta.append(f"Insights: {ins_desc}")
            if meta:
                lines.append("- " + " · ".join(meta))
            if item.get("summary"):
                lines.extend(["", item["summary"]])
            if item.get("spec_markdown"):
                lines.extend(
                    [
                        "",
                        "<details><summary>Spec Markdown</summary>",
                        "",
                        item["spec_markdown"],
                        "",
                        "</details>",
                    ]
                )
            lines.append("")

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
    """Thin subprocess wrapper for official ``stitch`` and ``gh`` CLIs."""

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

    def stitch_get_assessment(self, workspace_id: str, assessment_id: str) -> dict[str, Any]:
        raw = self.stitch_api(f"workspaces/{workspace_id}/assessments/{assessment_id}")
        unwrapped = unwrap_stitch_payload(raw)
        return unwrapped if isinstance(unwrapped, dict) else {}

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

    def gh_upsert_tracking_issue(
        self,
        repo: str,
        payload: dict[str, Any],
        solutions: list[dict[str, Any]] | None = None,
    ) -> int | None:
        body = render_tracking_issue_body(payload, solutions=solutions)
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
                detail = (result.stderr or result.stdout).strip()
                raise CommandError(f"Failed to update tracking issue #{number}: {detail}")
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
            detail = (result.stderr or result.stdout).strip()
            raise CommandError(f"Failed to create tracking issue: {detail}")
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
    defaults: dict[str, Any] = {
        "processed_assessments": [],
        "solution_generation_at": {},
        "last_insight_generation_at": None,
    }
    if not path.is_file():
        return defaults
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return defaults
    for key, value in defaults.items():
        data.setdefault(key, value)
    return data


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    processed = list(dict.fromkeys(state.get("processed_assessments") or []))
    if len(processed) > 1000:
        state["processed_assessments"] = processed[-1000:]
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


def _maybe_generate_insights(
    *,
    runner: CommandRunner,
    workspace_id: str,
    state: dict[str, Any],
    state_path: Path,
    current_time: datetime,
    insight_cooldown_hours: float,
    dry_run: bool,
) -> dict[str, Any] | None:
    last_gen = parse_iso(state.get("last_insight_generation_at"))
    if last_gen is not None and (current_time - last_gen) < timedelta(hours=insight_cooldown_hours):
        return None
    goals = runner.stitch_list_all(f"workspaces/{workspace_id}/goals", "goals", "priorities")
    eligible_goals: list[str] = []
    for goal in goals:
        name = canonical_resource_name(goal, workspace_id, "goals")
        states = {str(item).upper() for item in (goal.get("states") or [])}
        if not name or (states & INACTIVE_GOAL_STATES) or (states & BUSY_GOAL_STATES):
            continue
        if goal.get("blocked"):
            continue
        eligible_goals.append(name)
    if not eligible_goals:
        return None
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


def run_cycle(
    *,
    runner: CommandRunner,
    repo: str,
    workspace_id: str,
    state_path: Path,
    mode: str = DEFAULT_MODE,
    batch_size: int = DEFAULT_BATCH_SIZE,
    insight_cooldown_hours: float = DEFAULT_INSIGHT_COOLDOWN_HOURS,
    generate_insights: bool = True,
    dry_run: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    current_time = now or utcnow()
    state = load_state(state_path)

    # 1. Respect any open Stitch PRs first: let the cloud agent review/merge them before advancing.
    open_prs = runner.gh_open_stitch_prs(repo)
    open_pr_numbers = sorted(int(pr["number"]) for pr in open_prs if pr.get("number") is not None)
    if open_pr_numbers:
        return {
            "action": "waiting_for_open_prs",
            "mode": mode,
            "pr_numbers": open_pr_numbers,
        }

    # 2. Mode: autonomous-loops — keep active loops set to SUBMIT_ASSETS and replenish insights.
    if mode == "autonomous-loops":
        goals = runner.stitch_list_all(f"workspaces/{workspace_id}/goals", "goals", "priorities")
        updated_goals: list[str] = []
        for goal in goals:
            name = canonical_resource_name(goal, workspace_id, "goals")
            states = {str(item).upper() for item in (goal.get("states") or [])}
            if not name or (states & INACTIVE_GOAL_STATES) or goal.get("blocked"):
                continue
            if str(goal.get("autonomyLevel") or "").upper() != "SUBMIT_ASSETS":
                goal_id = extract_id(name)
                if not dry_run:
                    runner.stitch_api(
                        f"workspaces/{workspace_id}/goals/{goal_id}",
                        method="PATCH",
                        payload={"autonomyLevel": "SUBMIT_ASSETS"},
                    )
                updated_goals.append(name)
        if updated_goals:
            return {
                "action": "updated_autonomy_level",
                "mode": mode,
                "autonomy_level": "SUBMIT_ASSETS",
                "goals": updated_goals,
                "dry_run": dry_run,
            }
        if generate_insights:
            generated = _maybe_generate_insights(
                runner=runner,
                workspace_id=workspace_id,
                state=state,
                state_path=state_path,
                current_time=current_time,
                insight_cooldown_hours=insight_cooldown_hours,
                dry_run=dry_run,
            )
            if generated is not None:
                return {"mode": mode, **generated}
        return {"action": "idle", "mode": mode}

    # 3. Mode: sync-issues — check whether the cloud agent is still processing the current batch.
    tracking_issue = runner.gh_find_tracking_issue(repo)
    tracking_state = parse_tracking_issue_state(
        str(tracking_issue.get("body") or "") if tracking_issue else None
    )
    if tracking_state:
        completed = tracking_state.get("completed_assessments") or []
        if completed and not dry_run:
            state["processed_assessments"] = list(
                dict.fromkeys([*(state.get("processed_assessments") or []), *completed])
            )
            save_state(state_path, state)
        if tracking_state.get("state") in {
            "ready_for_implementation",
            "in_progress",
            "ready_for_review",
        }:
            return {
                "action": "waiting_for_cloud_agent",
                "mode": mode,
                "batch_id": tracking_state.get("batch_id"),
                "state": tracking_state.get("state"),
            }

    # 4. Fetch insights & solutions (assessments) using only official CLI endpoints.
    insights = runner.stitch_list_all(f"workspaces/{workspace_id}/insights", "insights")
    assessments = runner.stitch_list_all(
        f"workspaces/{workspace_id}/assessments", "assessments", "solutions"
    )
    insights_by_name = {
        canonical_resource_name(item, workspace_id, "insights"): item
        for item in insights
        if canonical_resource_name(item, workspace_id, "insights")
    }
    processed_set = set(state.get("processed_assessments") or [])
    candidates = select_batch_solutions(
        workspace_id=workspace_id,
        insights=insights,
        assessments=assessments,
        processed_assessments=processed_set,
        batch_size=batch_size,
    )

    # Top up solutions for untriaged insights when we don't yet have a full batch.
    if len(candidates) < batch_size:
        missing = find_insights_needing_solutions(
            workspace_id=workspace_id,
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
                "mode": mode,
                "insight_count": len(insight_names),
                "insights": insight_names,
                "existing_candidates": len(candidates),
                "dry_run": dry_run,
            }

    # 5. Publish the selected batch of solutions to the GitHub tracking issue.
    if candidates:
        batch_id = current_time.strftime("%Y%m%dT%H%M%SZ")
        enriched: list[dict[str, Any]] = []
        for item in candidates:
            detail = item
            spec = item.get("spec") or {}
            if not spec.get("specMarkdown"):
                assessment_id = extract_id(str(item["name"]))
                try:
                    fetched = runner.stitch_get_assessment(workspace_id, assessment_id)
                    if fetched:
                        detail = {**item, **fetched, "name": item["name"]}
                except CommandError as exc:
                    logger.warning("Could not fetch full spec for %s: %s", assessment_id, exc)
            enriched.append(summarize_solution_for_issue(detail, insights_by_name))

        assessment_names = [item["name"] for item in enriched]
        payload = {
            "mode": mode,
            "state": "ready_for_implementation",
            "batch_id": batch_id,
            "workspace_id": workspace_id,
            "assessment_names": assessment_names,
            "completed_assessments": list(
                dict.fromkeys(
                    [
                        *(
                            (tracking_state.get("completed_assessments") or [])
                            if tracking_state
                            else []
                        )
                    ]
                )
            )[-200:],
            "pr_numbers": [],
            "updated_at": current_time.isoformat(),
            "note": f"已从 Stitch Loop 同步 {len(enriched)} 个高优先级方案，等待云端 Agent 批量审校、实现、验证并合入 main",
        }
        if not dry_run:
            runner.gh_upsert_tracking_issue(repo, payload, solutions=enriched)
            state["processed_assessments"] = list(
                dict.fromkeys([*(state.get("processed_assessments") or []), *assessment_names])
            )
            save_state(state_path, state)
        return {
            "action": "queued_solution_batch",
            "mode": mode,
            "batch_id": batch_id,
            "count": len(enriched),
            "titles": [item["title"] for item in enriched],
            "assessment_names": assessment_names,
            "dry_run": dry_run,
        }

    # 6. Backlog empty: refresh loop insights once per cooldown window.
    if generate_insights:
        generated = _maybe_generate_insights(
            runner=runner,
            workspace_id=workspace_id,
            state=state,
            state_path=state_path,
            current_time=current_time,
            insight_cooldown_hours=insight_cooldown_hours,
            dry_run=dry_run,
        )
        if generated is not None:
            return {"mode": mode, **generated}

    return {"action": "idle", "mode": mode}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Official-CLI Stitch Loop autopilot feeder coordinating with the cloud agent."
    )
    parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub repo (owner/name)")
    parser.add_argument(
        "--workspace",
        default=None,
        help="Stitch workspace ID (defaults to STITCH_WORKSPACE, .stitch.json, or auto-discovery)",
    )
    parser.add_argument(
        "--mode",
        choices=("sync-issues", "autonomous-loops"),
        default=DEFAULT_MODE,
        help="sync-issues: publish solution specs for cloud agent; autonomous-loops: set SUBMIT_ASSETS",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help=f"Maximum solutions per batch (default: {DEFAULT_BATCH_SIZE})",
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
        "--dry-run",
        action="store_true",
        help="Preview actions without mutating Stitch or GitHub",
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
                mode=args.mode,
                batch_size=args.batch_size,
                insight_cooldown_hours=args.insight_cooldown_hours,
                generate_insights=not args.no_generate_insights,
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
