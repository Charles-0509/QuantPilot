from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
RELEASE_WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"


def load_workflow() -> dict:
    return yaml.safe_load(RELEASE_WORKFLOW.read_text(encoding="utf-8"))


def get_on_config(workflow: dict) -> dict:
    # PyYAML 1.1 parses bare `on:` as boolean True
    return workflow.get("on") or workflow.get(True)


def test_release_workflow_triggers_and_least_privilege_permissions() -> None:
    workflow = load_workflow()
    on_cfg = get_on_config(workflow)
    assert on_cfg["push"]["tags"] == ["v[0-9]+.[0-9]+.[0-9]+"]

    # Root permissions must be read-only
    assert workflow["permissions"] == {"contents": "read"}

    jobs = workflow["jobs"]
    assert set(jobs.keys()) == {"verify", "publish-image", "publish-release"}

    assert jobs["verify"]["permissions"] == {"contents": "read"}

    assert jobs["publish-image"]["needs"] == "verify"
    assert jobs["publish-image"]["permissions"] == {
        "contents": "read",
        "packages": "write",
        "id-token": "write",
        "attestations": "write",
    }

    assert jobs["publish-release"]["needs"] == ["verify", "publish-image"]
    assert jobs["publish-release"]["permissions"] == {
        "contents": "write",
        "id-token": "write",
        "attestations": "write",
    }


def test_release_workflow_avoids_inline_shell_interpolation_of_ref_name() -> None:
    workflow = load_workflow()
    for job_name, job in workflow["jobs"].items():
        for step in job["steps"]:
            run_script = step.get("run", "")
            assert "${{" not in run_script, (
                f"Job {job_name!r} step {step.get('name')!r} contains inline expression in run script"
            )


def test_release_workflow_image_metadata_and_attestations() -> None:
    workflow = load_workflow()
    image_steps = workflow["jobs"]["publish-image"]["steps"]

    meta_step = next(
        s for s in image_steps if s.get("uses", "").startswith("docker/metadata-action@")
    )
    assert meta_step["with"]["images"] == "ghcr.io/charles-0509/quantpilot"
    tags = meta_step["with"]["tags"]
    assert "type=semver,pattern={{version}}" in tags
    assert "type=semver,pattern={{major}}.{{minor}}" in tags
    assert "type=raw,value=latest" in tags

    build_step = next(
        s for s in image_steps if s.get("uses", "").startswith("docker/build-push-action@")
    )
    assert build_step["with"]["platforms"] == "linux/amd64,linux/arm64"
    assert build_step["with"]["file"] == "./Dockerfile"
    assert build_step["with"]["push"] is True

    build_args = build_step["with"].get("build-args")
    assert isinstance(build_args, str)
    build_arg_lines = [line.strip() for line in build_args.splitlines() if line.strip()]
    assert "QUANTPILOT_RELEASE=${{ github.ref_name }}" in build_arg_lines
    assert "OCI_IMAGE_REVISION=${{ github.sha }}" in build_arg_lines
    assert "OCI_IMAGE_SOURCE=${{ github.server_url }}/${{ github.repository }}" in build_arg_lines

    image_attest = next(
        s for s in image_steps if s.get("uses", "").startswith("actions/attest-build-provenance@")
    )
    assert image_attest["with"]["subject-name"] == "ghcr.io/charles-0509/quantpilot"
    assert image_attest["with"]["push-to-registry"] is True

    release_steps = workflow["jobs"]["publish-release"]["steps"]
    release_attest = next(
        s for s in release_steps if s.get("uses", "").startswith("actions/attest-build-provenance@")
    )
    for asset in ("install.sh", "quan", "docker-compose.yml", "SHA256SUMS"):
        assert f"dist/release/{asset}" in release_attest["with"]["subject-path"]


def test_verify_version_parity_step_passes_and_fails_accurately(tmp_path: Path) -> None:
    workflow = load_workflow()
    verify_steps = workflow["jobs"]["verify"]["steps"]
    parity_step = next(
        s for s in verify_steps if s.get("name") == "Validate tag format and version parity"
    )
    assert parity_step["env"]["RELEASE_TAG"] == "${{ github.ref_name }}"

    script = parity_step["run"]

    # Extract current version from backend/app/__init__.py
    init_text = (ROOT / "backend" / "app" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'__version__\s*=\s*"([^"]+)"', init_text)
    assert match is not None
    current_version = match.group(1)

    # Matching tag succeeds and prints all four versions
    env = os.environ.copy()
    env["RELEASE_TAG"] = f"v{current_version}"
    ok = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert ok.returncode == 0, ok.stderr
    assert "Git tag version:" in ok.stdout
    assert "Backend __version__:" in ok.stdout
    assert "Frontend package.json:" in ok.stdout
    assert "pyproject.toml version:" in ok.stdout

    # Mismatched tag fails and prints all versions
    env["RELEASE_TAG"] = "v9.9.9"
    mismatch = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert mismatch.returncode != 0
    assert "9.9.9" in mismatch.stderr
    assert current_version in mismatch.stderr
    assert f"pyproject={current_version}" in mismatch.stderr

    # Mismatched pyproject.toml fails even when tag, backend, and frontend match
    (tmp_path / "backend" / "app").mkdir(parents=True)
    (tmp_path / "frontend").mkdir()
    shutil.copy2(
        ROOT / "backend" / "app" / "__init__.py",
        tmp_path / "backend" / "app" / "__init__.py",
    )
    shutil.copy2(
        ROOT / "frontend" / "package.json",
        tmp_path / "frontend" / "package.json",
    )
    pyproject_text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    drifted_pyproject = re.sub(
        r'^(version\s*=\s*")[^"]+(")',
        r"\g<1>0.0.1\g<2>",
        pyproject_text,
        count=1,
        flags=re.MULTILINE,
    )
    assert drifted_pyproject != pyproject_text
    (tmp_path / "pyproject.toml").write_text(drifted_pyproject, encoding="utf-8")

    env["RELEASE_TAG"] = f"v{current_version}"
    pyproject_mismatch = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert pyproject_mismatch.returncode != 0
    assert "pyproject=0.0.1" in pyproject_mismatch.stderr
    assert f"tag={current_version}" in pyproject_mismatch.stderr

    # Malformed tag fails
    for bad_tag in ("1.7.1", "v1.7.1-rc1", "v1.7", "v1.7.1; echo pwned"):
        env["RELEASE_TAG"] = bad_tag
        bad = subprocess.run(
            ["bash", "-euo", "pipefail", "-c", script],
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        assert bad.returncode != 0, f"Expected {bad_tag!r} to fail"


def test_release_workflow_verify_runs_shell_checks() -> None:
    workflow = load_workflow()
    verify_steps = workflow["jobs"]["verify"]["steps"]

    for step in verify_steps:
        assert not step.get("continue-on-error"), (
            f"verify step {step.get('name')!r} must not set continue-on-error"
        )

    syntax_step = next(s for s in verify_steps if s.get("name") == "Check shell script syntax")
    shellcheck_step = next(
        s for s in verify_steps if s.get("name") == "Lint shell scripts with ShellCheck"
    )

    for script_path in ("scripts/install.sh", "scripts/quan", "scripts/docker_smoke_test.sh"):
        assert f"bash -n {script_path}" in syntax_step["run"]
        assert script_path in shellcheck_step["run"]
    assert "shellcheck" in shellcheck_step["run"]


def test_release_workflow_verify_runs_docker_smoke_test() -> None:
    workflow = load_workflow()
    verify_steps = workflow["jobs"]["verify"]["steps"]

    buildx_idx, _ = next(
        (i, s)
        for i, s in enumerate(verify_steps)
        if s.get("uses", "").startswith("docker/setup-buildx-action@")
    )
    build_idx, build_step = next(
        (i, s)
        for i, s in enumerate(verify_steps)
        if s.get("uses", "").startswith("docker/build-push-action@")
    )
    metadata_idx, metadata_step = next(
        (i, s) for i, s in enumerate(verify_steps) if s.get("name") == "Verify container metadata"
    )
    smoke_idx, smoke_step = next(
        (i, s)
        for i, s in enumerate(verify_steps)
        if "./scripts/docker_smoke_test.sh" in s.get("run", "")
    )

    assert buildx_idx < build_idx < metadata_idx < smoke_idx

    build_with = build_step["with"]
    assert build_with["file"] == "./Dockerfile"
    assert build_with["load"] is True
    assert build_with["push"] is False
    assert build_with["cache-from"] == "type=gha"
    assert "type=gha" in build_with["cache-to"]
    image_tag = build_with["tags"]
    assert isinstance(image_tag, str) and image_tag

    assert metadata_step["env"]["EXPECTED_RELEASE"] == "${{ github.ref_name }}"
    assert metadata_step["env"]["EXPECTED_REVISION"] == "${{ github.sha }}"
    metadata_run = metadata_step["run"]
    assert image_tag in metadata_run
    assert "org.opencontainers.image.version" in metadata_run
    assert "org.opencontainers.image.revision" in metadata_run
    assert "org.opencontainers.image.source" in metadata_run
    assert "org.opencontainers.image.created" in metadata_run
    assert "Expected non-root user" in metadata_run

    assert f"./scripts/docker_smoke_test.sh {image_tag}" in smoke_step["run"]


def test_package_release_assets_and_sha256sums_step(tmp_path: Path) -> None:
    workflow = load_workflow()
    release_steps = workflow["jobs"]["publish-release"]["steps"]
    package_step = next(
        s
        for s in release_steps
        if s.get("name") == "Package release assets and generate SHA256SUMS"
    )

    # Copy required repo files into isolated tmpdir to run the exact workflow step
    (tmp_path / "scripts").mkdir()
    shutil.copy2(ROOT / "scripts" / "install.sh", tmp_path / "scripts" / "install.sh")
    shutil.copy2(ROOT / "scripts" / "quan", tmp_path / "scripts" / "quan")
    shutil.copy2(ROOT / "docker-compose.yml", tmp_path / "docker-compose.yml")

    result = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", package_step["run"]],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr

    release_dir = tmp_path / "dist" / "release"
    assert (release_dir / "install.sh").is_file()
    assert (release_dir / "quan").is_file()
    assert (release_dir / "docker-compose.yml").is_file()
    assert (release_dir / "SHA256SUMS").is_file()

    verify = subprocess.run(
        ["sha256sum", "-c", "SHA256SUMS"],
        cwd=release_dir,
        text=True,
        capture_output=True,
        check=False,
    )
    assert verify.returncode == 0, verify.stderr
