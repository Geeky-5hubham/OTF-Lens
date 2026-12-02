# OTF Lens frontend

React 18 + TypeScript (strict) + Vite + Tailwind + Radix-based UI components, TanStack Query/Table/Virtual, Zustand, React Router, Apache ECharts and React Flow.

## Scripts
```bash
npm install
npm run dev          # http://localhost:5173, proxies /api -> $OTFLENS_BACKEND_URL (default http://localhost:8000)
npm run lint && npm run typecheck && npm test && npm run build
npm run test:e2e     # Playwright (needs browsers: npx playwright install chromium)
```
On Windows PowerShell use `npm.cmd` if script execution is disabled.

## Structure
`src/api` typed client (cookie auth, CSRF header, `ApiError` with hint + correlation id) · `src/pages` one page per navigation entry · `src/features` metadata tree, files, storage, connections, snapshot graph · `src/components` design-system building blocks, virtualized tree, JSON viewer, charts · `src/stores` Zustand (UI prefs, selected snapshot per table) · `src/lib/nav.ts` RBAC/capability gating of the sidebar.

Design rules: no tokens or secrets in browser storage (HttpOnly cookie session; the connection form never pre-fills secrets and sends typed values once), server-side pagination everywhere, table sections shown only when `capabilities.supports` lists them.

## Tests
Vitest unit tests (`*.test.ts`): API client/error mapping, file-filter <-> URL <-> query mapping, connection form secret handling, sidebar gating. Playwright specs in `e2e/` (login, catalog, explore, analyze, reports) target the demo backend; `e2e/start-backend.mjs` seeds and starts it.

## Status
`lint`, `typecheck`, `test` (18 tests) and `build` pass. Component-level React tests and a Playwright run against the live stack have **not** been done yet (see ../HANDOFF.md).
