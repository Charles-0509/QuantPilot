from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "verify_supply_chain_pins.py"
DEPENDABOT_CONFIG = ROOT / ".github" / "dependabot.yml"


def test_supply_chain_pins_pass_on_repository() -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "26 GitHub Actions references" in result.stdout
    assert "3 Dockerfile image references" in result.stdout


def test_supply_chain_pins_fails_on_mutable_action_tag(tmp_path: Path) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "bad.yml").write_text(
        "name: Bad\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
        "    steps:\n      - uses: actions/checkout@v7\n",
        encoding="utf-8",
    )
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text(
        "FROM python:3.12-slim@sha256:" + ("a" * 64) + "\n",
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--workflows-dir",
            str(workflows),
            "--dockerfile",
            str(dockerfile),
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode != 0
    assert "actions/checkout@v7" in result.stderr


def test_supply_chain_pins_fails_on_mutable_docker_image_and_copy_from(tmp_path: Path) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "ok.yml").write_text(
        "name: Ok\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
        "    steps:\n      - uses: actions/checkout@" + ("a" * 40) + " # v7.0.1\n",
        encoding="utf-8",
    )
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text(
        "ARG BASE_IMG=python:3.12-slim\n"
        "FROM ${BASE_IMG} AS runtime\n"
        "COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/\n",
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--workflows-dir",
            str(workflows),
            "--dockerfile",
            str(dockerfile),
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode != 0
    assert "BASE_IMG" in result.stderr
    assert "ghcr.io/astral-sh/uv:0.13.10" in result.stderr


def test_dependabot_config_is_valid_and_complete() -> None:
    config = yaml.safe_load(DEPENDABOT_CONFIG.read_text(encoding="utf-8"))
    assert config["version"] == 2
    updates = config["updates"]
    by_ecosystem = {entry["package-ecosystem"]: entry for entry in updates}

    assert set(by_ecosystem.keys()) == {"github-actions", "docker", "uv", "npm"}
    assert by_ecosystem["github-actions"]["directory"] == "/"
    assert by_ecosystem["docker"]["directory"] == "/"
    assert by_ecosystem["uv"]["directory"] == "/"
    assert by_ecosystem["npm"]["directory"] == "/frontend"

    for ecosystem, entry in by_ecosystem.items():
        assert entry["schedule"]["interval"] == "weekly", ecosystem
        assert entry["open-pull-requests-limit"] <= 5, ecosystem
        groups = entry.get("groups") or {}
        assert groups, f"Expected non-major grouping for {ecosystem}"
        for group_cfg in groups.values():
            assert set(group_cfg["update-types"]) == {"minor", "patch"}


def test_workflow_uses_lines_have_version_comments() -> None:
    expected_counts = {
        ROOT / ".github" / "workflows" / "ci.yml": 11,
        ROOT / ".github" / "workflows" / "release.yml": 15,
    }
    pinned_with_comment = re.compile(r"^\s*(?:-\s*)?uses:\s+\S+@[0-9a-f]{40}\s+#\s+v\d+")
    for wf_path, expected in expected_counts.items():
        matches = [
            line
            for line in wf_path.read_text(encoding="utf-8").splitlines()
            if pinned_with_comment.match(line)
        ]
        assert len(matches) == expected, f"Expected {expected} pinned uses in {wf_path.name}"
