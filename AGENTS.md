# AGENTS.md

Canonical local verification commands for contributors and coding agents working on QuantPilot. These commands mirror `.github/workflows/ci.yml`.

## Backend (Python 3.12 + uv)

Backend dependencies are declared in `pyproject.toml` (`requires-python = ">=3.12,<3.13"`) and locked in `uv.lock`.

```bash
uv sync --frozen
PYTHONPATH=backend uv run ruff check backend/app --select E9,F63,F7,F82,F401,F841
PYTHONPATH=backend uv run python -m pytest backend/tests -q -p no:cacheprovider
```

When changing dependencies in `pyproject.toml`, refresh the lockfile and commit both files together (`uv lock`).

## Frontend (Node 22)

```bash
cd frontend
npm ci
npm test -- --run
npm run build
```

## Docker Build and Startup Smoke Test

`Dockerfile` installs only runtime dependencies via `uv sync --frozen --no-dev --no-install-project` and runs as non-root user `quantpilot` (`10001:10001`).

```bash
docker build -t quantpilot:local .
./scripts/docker_smoke_test.sh quantpilot:local
```
