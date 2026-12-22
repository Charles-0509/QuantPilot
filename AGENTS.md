# AGENTS.md

Instructions and exact local verification commands for contributors and coding agents working on QuantPilot. These commands mirror `.github/workflows/ci.yml`.

## Backend Checks

Requires Python 3.12.

```bash
pip install -r requirements.txt ruff
ruff check backend/app --select E9,F63,F7,F82,F401,F841
PYTHONPATH=backend python -m pytest backend/tests -q -p no:cacheprovider
```

## Frontend Checks

Requires Node 22.

```bash
cd frontend
npm ci
npm test -- --run
npm run build
```

## Docker Build, Startup Smoke Test, and In-Container Pytest

Requires Docker with Buildx support. No broker credentials or `.env` secrets are needed for the smoke test.

Build the production image locally:

```bash
docker build -t quantpilot:local .
```

Run the startup smoke test and packaging parity check (starts the container with its default `alembic upgrade head && uvicorn ...` command, polls `http://127.0.0.1:10000/api/health`, verifies `GET /` serves the built `frontend/dist/index.html`, verifies in-container `pytest` loads `pyproject.toml`, prints container logs on failure, and always removes the temporary container):

```bash
./scripts/docker_smoke_test.sh quantpilot:local
```

Run the full backend test suite inside the built container (uses `pyproject.toml` for `pythonpath`, `testpaths`, and `asyncio_mode = "auto"`):

```bash
docker run --rm quantpilot:local pytest -q -p no:cacheprovider
```

Or via Docker Compose:

```bash
docker compose run --rm quantpilot pytest -q
```
