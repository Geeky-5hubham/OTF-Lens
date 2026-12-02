import { defineConfig, devices } from '@playwright/test'

/**
 * End-to-end specs run against a real backend in demo mode.
 *
 *   # Terminal 1 (or let Playwright start it): backend with generated sample tables
 *   node e2e/start-backend.mjs
 *   # Terminal 2: Vite dev server (proxies /api -> :8000)
 *   npm run dev
 *   # Terminal 3
 *   npm run test:e2e
 *
 * Against the Docker stack instead: E2E_BASE_URL=http://localhost:8080 E2E_NO_SERVER=1 npm run test:e2e
 * Use an installed browser instead of downloading one: PW_CHANNEL=msedge (or chrome).
 */
const baseURL = process.env.E2E_BASE_URL ?? 'http://localhost:5173'
const managed = !process.env.E2E_NO_SERVER

export default defineConfig({
  testDir: './e2e',
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  timeout: 60_000,
  expect: { timeout: 15_000 },
  reporter: [['list'], ['html', { open: 'never' }]],
  use: {
    baseURL,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    channel: process.env.PW_CHANNEL || undefined,
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 900 } } }],
  webServer: managed
    ? [
        {
          command: 'node e2e/start-backend.mjs',
          url: 'http://localhost:8000/healthz',
          reuseExistingServer: true,
          timeout: 180_000,
        },
        {
          command: 'npm run dev -- --port 5173 --strictPort',
          url: 'http://localhost:5173',
          reuseExistingServer: true,
          timeout: 120_000,
        },
      ]
    : undefined,
})
