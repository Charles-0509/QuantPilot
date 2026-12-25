# AGENTS.md

Canonical local verification commands for contributors and coding agents working on QuantPilot. Every check below mirrors `.github/workflows/ci.yml` and the `verify` job in `.github/workflows/release.yml`.

## Runtime & Tooling Baseline

- Python: `3.12` (dependencies locked in `uv.lock`; Ruff, mypy, and pytest configured in `pyproject.toml`)
- Node.js: `22` (frontend workspace in `frontend/`)
- Pre-commit hooks: `.pre-commit-config.yaml` (`pre-commit install` / `pre-commit run --all-files`)

## Backend Checks (Python 3.12 + uv)

```bash
uv sync --frozen
uv run ruff check backend scripts
uv run ruff format --check backend scripts
uv run mypy backend/app
uv export --frozen --no-hashes --no-emit-project > /tmp/requirements-audit.txt
uvx pip-audit --no-deps -r /tmp/requirements-audit.txt
rm -f /tmp/requirements-audit.txt
PYTHONPATH=backend uv run python -m pytest backend/tests -n auto --dist worksteal -q -p no:cacheprovider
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
bash -n scripts/install.sh
bash -n scripts/quan
bash -n scripts/docker_smoke_test.sh
shellcheck scripts/install.sh scripts/quan scripts/docker_smoke_test.sh
```

## Repository Hygiene & Pre-commit Checks

```bash
pre-commit validate-config
pre-commit run check-yaml --all-files
pre-commit run trailing-whitespace --all-files
pre-commit run end-of-file-fixer --all-files
pre-commit run check-merge-conflict --all-files
```

## Supply-Chain Pinning Checks

Verify that every GitHub Actions `uses:` step is pinned to a 40-character commit SHA and every `Dockerfile` image reference is pinned by SHA-256 digest:

```bash
python3 scripts/verify_supply_chain_pins.py
```

## Docker Build and Startup Smoke Test

`Dockerfile` installs only runtime dependencies via `uv sync --frozen --no-dev --no-install-project` and runs as non-root user `quantpilot` (`10001:10001`).

```bash
docker build -t quantpilot:local .
./scripts/docker_smoke_test.sh quantpilot:local
```

## Release Version Parity

Release tags (`vX.Y.Z`) are validated in `.github/workflows/release.yml` before publishing: the tag version must match `backend/app/__init__.py` (`__version__`), `frontend/package.json` (`version`), and `pyproject.toml` (`project.version`), and all backend, frontend, shell, and Docker smoke checks must pass.

## Guardrails

- Do not bypass pre-commit hooks (`--no-verify`) or add `continue-on-error` to CI checks.
- Do not suppress ShellCheck, Ruff, mypy, or ESLint rules to hide warnings; fix the underlying issue instead.
