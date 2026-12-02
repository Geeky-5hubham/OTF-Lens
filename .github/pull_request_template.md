## What and why
<!-- What does this change, and why? Link the issue if there is one. -->

## Checklist (see CONTRIBUTING.md)
- [ ] `.\scripts\setup-dev.ps1 -Check` passes (ruff, mypy, pytest, frontend lint/typecheck/test)
- [ ] Still read-only: nothing writes to table storage
- [ ] No credentials, keys or customer data in code, tests, logs or screenshots
- [ ] New endpoint: RBAC (`perm(...)`), standard errors with hints, a test
- [ ] New diagnostic: one fixture that triggers it, one that passes
- [ ] Docs updated (`FEATURE_MATRIX.md`, `CHANGELOG.md`, API/SECURITY where relevant); nothing marked "done" that is not verified
- [ ] Database change: Alembic migration included

## How I tested it
<!-- Commands run, screenshots for UI changes, what you could NOT verify -->
