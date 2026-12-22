# QuantPilot Agent & Developer Guidelines

This repository enforces Python linting, Python formatting, backend tests, and frontend tests/builds in `.github/workflows/ci.yml`. Run the matching local checks below before pushing changes.

## Python / Backend

- **Python version**: 3.12
- **Dependencies**: Install runtime + dev tooling (including pinned `ruff==0.17.6`) with:
  ```bash
  pip install -r requirements-dev.txt
  ```
  Do **not** add `ruff` or other dev-only tools to `requirements.txt`, because `Dockerfile` installs `requirements.txt` into the production runtime image.

- **Lint** (configured in `pyproject.toml` under `[tool.ruff.lint]`):
  ```bash
  ruff check backend scripts
  ```

- **Format check** (CI enforces strict formatting):
  ```bash
  ruff format --check backend scripts
  ```
  To auto-format locally:
  ```bash
  ruff format backend scripts
  ```

- **Tests**:
  ```bash
  PYTHONPATH=backend python -m pytest backend/tests -q -p no:cacheprovider
  ```

## Frontend

- **Node version**: 22
- **Install, test, and build** (matching `.github/workflows/ci.yml`):
  ```bash
  cd frontend
  npm ci
  npm test -- --run
  npm run build
  ```

## Git History

This repository includes `.git-blame-ignore-revs` for the one-time Ruff formatting baseline commit. Configure Git locally to ignore it in `git blame`:

```bash
git config blame.ignoreRevsFile .git-blame-ignore-revs
```
