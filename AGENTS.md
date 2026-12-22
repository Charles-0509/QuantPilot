# QuantPilot Agent Guidelines

Run the verification commands below before submitting changes. These commands match `.github/workflows/ci.yml`.

## Frontend (`frontend/`)

Run from `frontend/`:

```bash
npm ci
npm run lint
npm run format:check
npm run typecheck
npm test -- --run
npm run build
```

To auto-format frontend files with Prettier:

```bash
npm run format
```

### Frontend Tooling Notes

- ESLint uses v9 ESM flat config in `frontend/eslint.config.js` and runs with `--max-warnings=0`. Do not disable lint rules globally or add broad `eslint-disable` comments.
- Prettier config lives in `frontend/.prettierrc` (single quotes, no semicolons, 2-space indentation, trailing commas).
- TypeScript checks both `frontend/tsconfig.app.json` and `frontend/tsconfig.node.json` (including `vite.config.ts` and `vitest.config.ts`) with `strict`, `noUnusedLocals`, and `noUnusedParameters` enabled.
- Keep `frontend/package-lock.json` updated whenever `frontend/package.json` dependencies change so `npm ci` in CI and `Dockerfile` succeeds.

## Backend (`backend/`)

Run from the repository root with `PYTHONPATH=backend`:

```bash
PYTHONPATH=backend ruff check backend/app --select E9,F63,F7,F82,F401,F841
PYTHONPATH=backend python -m pytest backend/tests -q -p no:cacheprovider
```
