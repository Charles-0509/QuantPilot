# Agent & Contributor Guidelines

## Backend (Python 3.12 + uv)

Backend dependencies are declared in `pyproject.toml` (`requires-python = ">=3.12,<3.13"`) and locked in `uv.lock`.

Use the same commands as `.github/workflows/ci.yml`:

```bash
# Sync runtime + dev dependencies from uv.lock
uv sync --frozen

# Lint (errors and unused code)
PYTHONPATH=backend uv run ruff check backend/app --select E9,F63,F7,F82,F401,F841

# Run backend test suite
PYTHONPATH=backend uv run python -m pytest backend/tests -q -p no:cacheprovider
```

When adding or upgrading dependencies in `pyproject.toml`, refresh the lockfile and commit both files together:

```bash
uv lock
```

### Docker production image

`Dockerfile` installs only runtime dependencies via `uv sync --frozen --no-dev --no-install-project`. Development tools (`pytest`, `pytest-asyncio`, `ruff`) are intentionally excluded from the production container image.

## Frontend (Node 22)

```bash
cd frontend
npm ci
npm test -- --run
npm run build
```
