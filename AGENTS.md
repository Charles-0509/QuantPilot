# AGENTS.md

This file defines the canonical local verification commands for coding agents and contributors working on QuantPilot. Every check below mirrors `.github/workflows/ci.yml`.

## Runtime & Tooling Baseline

- Python: `3.12` (Ruff and pytest configuration lives in `pyproject.toml`)
- Node.js: `22` (frontend workspace lives in `frontend/`)
- Pre-commit hooks: `.pre-commit-config.yaml`

## One-Time Hook Setup

Install the pinned git pre-commit hooks once per clone:

```bash
pre-commit install
```

Run all configured hooks across the entire repository on demand:

```bash
pre-commit run --all-files
```

## CI Parity Commands

Run these commands before opening or updating a pull request:

### 1. Backend Lint & Tests (repo root)

```bash
ruff check backend/app --select E9,F63,F7,F82,F401,F841
PYTHONPATH=backend python -m pytest backend/tests -q -p no:cacheprovider
```

### 2. Frontend Tests & Build (`frontend/` directory)

```bash
cd frontend
npm ci
npm test -- --run
npm run build
```

(`npm run build` runs `tsc --noEmit -p tsconfig.app.json && vite build`.)

### 3. Shell Script Checks (repo root)

```bash
bash -n scripts/install.sh
bash -n scripts/quan
shellcheck scripts/install.sh scripts/quan
```

## Guardrails

- Do not bypass pre-commit hooks (`--no-verify`) or add `continue-on-error` to CI checks.
- Do not suppress ShellCheck rules to hide warnings; fix the underlying shell issue instead.
- Keep `backend` and `frontend` CI job names and steps intact in `.github/workflows/ci.yml`.
