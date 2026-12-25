# AGENTS.md

Canonical local verification commands for contributors and coding agents working on QuantPilot. Every check below mirrors `.github/workflows/ci.yml`.

## Runtime & Tooling Baseline

- Python: `3.12` (dependencies locked in `uv.lock`; Ruff and pytest configured in `pyproject.toml`)
- Node.js: `22` (frontend workspace in `frontend/`)
- Pre-commit hooks: `.pre-commit-config.yaml` (`pre-commit install` / `pre-commit run --all-files`)

## Backend Checks (Python 3.12 + uv)

```bash
uv sync --frozen
uv run ruff check backend scripts
uv run ruff format --check backend scripts
uv export --frozen --no-hashes --no-emit-project > /tmp/requirements-audit.txt
uvx pip-audit --no-deps -r /tmp/requirements-audit.txt
rm -f /tmp/requirements-audit.txt
PYTHONPATH=backend uv run python -m pytest backend/tests -q -p no:cacheprovider
```

When changing dependencies in `pyproject.toml`, refresh the lockfile (`uv lock`) and commit both files together.

## Frontend Checks (Node 22)

```bash
cd frontend
npm ci
npm audit --omit=dev --audit-level=high
npm audit --audit-level=critical
npm run lint
npm run format:check
npm run typecheck
npm test -- --run
npm run build
```

## Shell Script Checks

```bash
bash -n scripts/install.sh scripts/quan scripts/docker_smoke_test.sh
shellcheck scripts/install.sh scripts/quan scripts/docker_smoke_test.sh
```

## Docker Build and Startup Smoke Test

`Dockerfile` installs only runtime dependencies via `uv sync --frozen --no-dev --no-install-project` and runs as non-root user `quantpilot` (`10001:10001`).

```bash
docker build -t quantpilot:local .
./scripts/docker_smoke_test.sh quantpilot:local
```

## Guardrails

- Do not bypass pre-commit hooks (`--no-verify`) or add `continue-on-error` to CI checks.
- Do not suppress ShellCheck, Ruff, or ESLint rules to hide warnings; fix the underlying issue instead.
