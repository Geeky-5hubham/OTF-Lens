# Contributing

## Getting started (new teammate)
```powershell
git clone <repo-url> ; cd <folder>
.\scripts\setup-dev.ps1 -Run        # venv + deps + private demo data, then starts the app (http://localhost:5173, admin / admin-dev-pass-1)
.\scripts\setup-dev.ps1 -Check      # the same gates CI runs
```
Needs Python 3.12+ and Node 20+. Your database, demo data and keys live in `.demo/` (git-ignored); never commit it. For the AI chat set
`OTFLENS_LLM_*` (see API.md) in your own shell with your own key.

## Team workflow
* `main` is always green. Work on a branch (`feature/<short-name>`, `fix/<short-name>`), push it, open a pull request (a checklist is pre-filled), get one review, then squash-merge.
* Keep PRs small and single-purpose; rebase on `main` before merging (`git pull --rebase origin main`).
* Don't edit generated or machine-specific files (`dist/`, `.demo/`, `.share/`, `.env`). Secrets never go in git: if one slips in, rotate it, don't just delete it.
* Pairing on the same running app: use `.\scripts\share-lan.ps1` (see DOCKER.md); everyone still codes in their own clone.

## Rules
1. `pip install -e backend[dev]`, run `pytest` and `ruff check` / `mypy` before pushing; frontend: `npm run lint typecheck test build`.
2. Keep the platform **read-only**: no code may write to table storage. Planners are simulations.
3. No hardcoded credentials, no mock data in application code paths (Demo Mode generates real tables in a separate warehouse).
4. Every new endpoint needs RBAC (`perm(...)`), standardized errors with hints, and a test in `tests/test_api.py` or the relevant service test.
5. Every new diagnostic needs a fixture that triggers it and one that passes; unsupported checks must return `NOT_APPLICABLE`/`SKIPPED`, never `FAIL`.
6. Vendor facts (Teradata, engine syntax) live in YAML with a source - never in code.
7. Update `FEATURE_MATRIX.md`, `CHANGELOG.md` and the docs in the same PR; do not mark a feature complete unless it is verified.
8. Commit style: imperative subject, body explains why. Database changes need an Alembic migration (`alembic revision --autogenerate`).
