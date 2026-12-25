#!/usr/bin/env python3
"""Verify that GitHub Actions workflows and Dockerfile pin immutable references.

Checks:
1. Every `uses:` reference in `.github/workflows/*.yml` and `*.yaml` pins a
   40-character hexadecimal commit SHA (or `@sha256:<64-hex>` for `docker://`
   actions; local `./` actions are allowed).
2. Every `FROM` and `COPY --from=` image reference in `Dockerfile` resolves to
   either `scratch`, an earlier named build stage, or an image pinned by
   `@sha256:<64-hex>` digest.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_DIGEST_RE = re.compile(r"@sha256:[0-9a-f]{64}$")
BLOCK_SCALAR_RE = re.compile(r":\s*[|>][+-]?\d*\s*(?:#.*)?$")
USES_LINE_RE = re.compile(r"^\s*(?:-\s*)?uses:\s*(.+)$")
ARG_RE = re.compile(r"^ARG\s+([A-Za-z_][A-Za-z0-9_]*)(?:=(.*))?$", re.IGNORECASE)
FROM_RE = re.compile(
    r"^FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+([A-Za-z0-9_.-]+))?",
    re.IGNORECASE,
)
COPY_FROM_RE = re.compile(r"^COPY\s+.*--from=(\S+)", re.IGNORECASE)
VAR_REF_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


def _strip_yaml_comment_and_quotes(raw_value: str) -> str:
    value = raw_value.strip()
    if value and value[0] in {"'", '"'}:
        quote = value[0]
        end = value.find(quote, 1)
        if end != -1:
            return value[1:end].strip()
    return value.split("#", 1)[0].strip()


def _expand_dockerfile_args(value: str, args: dict[str, str]) -> str:
    def _replace(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2)
        return args.get(name, match.group(0))

    return VAR_REF_RE.sub(_replace, value)


def _logical_dockerfile_lines(text: str) -> list[tuple[int, str]]:
    """Join backslash-continued Dockerfile instructions, keeping starting line numbers."""
    logical: list[tuple[int, str]] = []
    buffer: list[str] = []
    start_line = 0

    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        stripped = raw_line.strip()
        if not buffer:
            if not stripped or stripped.startswith("#"):
                continue
            start_line = lineno
        elif stripped.startswith("#"):
            continue

        if stripped.endswith("\\"):
            buffer.append(stripped[:-1].rstrip())
        else:
            buffer.append(stripped)
            logical.append((start_line, " ".join(part for part in buffer if part)))
            buffer = []

    if buffer:
        logical.append((start_line, " ".join(part for part in buffer if part)))

    return logical


def check_workflows(workflows_dir: Path) -> tuple[int, list[str]]:
    errors: list[str] = []
    checked_count = 0

    if not workflows_dir.is_dir():
        return 0, [f"Workflows directory not found: {workflows_dir}"]

    workflow_files = sorted(
        p for p in workflows_dir.iterdir() if p.is_file() and p.suffix in {".yml", ".yaml"}
    )
    if not workflow_files:
        return 0, [f"No workflow files found in {workflows_dir}"]

    for wf_path in workflow_files:
        block_indent: int | None = None
        for lineno, line in enumerate(wf_path.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = line.strip()
            indent = len(line) - len(line.lstrip(" "))

            if block_indent is not None:
                if stripped == "" or indent > block_indent:
                    continue
                block_indent = None

            if not stripped or stripped.startswith("#"):
                continue

            if BLOCK_SCALAR_RE.search(line):
                block_indent = indent
                continue

            match = USES_LINE_RE.match(line)
            if not match:
                continue

            ref_value = _strip_yaml_comment_and_quotes(match.group(1))
            checked_count += 1

            if ref_value.startswith("./"):
                continue

            if ref_value.startswith("docker://"):
                if not SHA256_DIGEST_RE.search(ref_value):
                    errors.append(
                        f"{wf_path}:{lineno}: unpinned Docker action reference {ref_value!r} "
                        "(expected @sha256:<64-hex-digest>)"
                    )
                continue

            if "@" not in ref_value:
                errors.append(
                    f"{wf_path}:{lineno}: unpinned action reference {ref_value!r} "
                    "(missing @<40-char-commit-sha>)"
                )
                continue

            _, ref = ref_value.rsplit("@", 1)
            if not COMMIT_SHA_RE.fullmatch(ref):
                errors.append(
                    f"{wf_path}:{lineno}: unpinned action reference {ref_value!r} "
                    "(expected 40-character lowercase commit SHA)"
                )

    return checked_count, errors


def check_dockerfile(dockerfile_path: Path) -> tuple[int, list[str]]:
    errors: list[str] = []
    checked_count = 0

    if not dockerfile_path.is_file():
        return 0, [f"Dockerfile not found: {dockerfile_path}"]

    args: dict[str, str] = {}
    known_stages: set[str] = set()

    for lineno, instruction in _logical_dockerfile_lines(
        dockerfile_path.read_text(encoding="utf-8")
    ):
        arg_match = ARG_RE.match(instruction)
        if arg_match:
            name = arg_match.group(1)
            raw_val = arg_match.group(2)
            if raw_val is not None:
                val = raw_val.strip().strip('"').strip("'")
                args[name] = _expand_dockerfile_args(val, args)
            continue

        from_match = FROM_RE.match(instruction)
        if from_match:
            raw_image = from_match.group(1)
            stage_name = from_match.group(2)
            resolved_image = _expand_dockerfile_args(raw_image, args)
            checked_count += 1

            if resolved_image.lower() != "scratch" and resolved_image.lower() not in known_stages:
                if not SHA256_DIGEST_RE.search(resolved_image):
                    errors.append(
                        f"{dockerfile_path}:{lineno}: unpinned FROM image {raw_image!r} "
                        f"(resolved: {resolved_image!r}; expected @sha256:<64-hex-digest>)"
                    )

            if stage_name:
                known_stages.add(stage_name.lower())
            continue

        copy_match = COPY_FROM_RE.match(instruction)
        if copy_match:
            raw_source = copy_match.group(1)
            resolved_source = _expand_dockerfile_args(raw_source, args)
            if resolved_source.isdigit() or resolved_source.lower() in known_stages:
                continue
            checked_count += 1
            if not SHA256_DIGEST_RE.search(resolved_source):
                errors.append(
                    f"{dockerfile_path}:{lineno}: unpinned COPY --from image {raw_source!r} "
                    f"(resolved: {resolved_source!r}; expected named stage or "
                    "@sha256:<64-hex-digest>)"
                )

    return checked_count, errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify GitHub Actions workflows and Dockerfile use immutable pins."
    )
    parser.add_argument(
        "--workflows-dir",
        type=Path,
        default=Path(".github/workflows"),
        help="Path to the GitHub Actions workflows directory (default: .github/workflows)",
    )
    parser.add_argument(
        "--dockerfile",
        type=Path,
        default=Path("Dockerfile"),
        help="Path to the Dockerfile (default: Dockerfile)",
    )
    args = parser.parse_args(argv)

    action_count, workflow_errors = check_workflows(args.workflows_dir)
    docker_count, docker_errors = check_dockerfile(args.dockerfile)
    all_errors = workflow_errors + docker_errors

    if all_errors:
        print("Supply-chain pinning verification failed:", file=sys.stderr)
        for err in all_errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print(
        f"Supply-chain pinning verified: {action_count} GitHub Actions references and "
        f"{docker_count} Dockerfile image references are immutably pinned."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
