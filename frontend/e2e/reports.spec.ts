import { expect, test } from '@playwright/test'
import { login, ORDERS_URL } from './helpers'

test('reports: generate an HTML report as a background job and get a download link', async ({ page }) => {
  await login(page)
  await page.goto(`${ORDERS_URL}/reports`)
  await page.getByRole('button', { name: 'Generate report' }).click()
  const ready = page.getByTestId('artifact-ready')
  await expect(ready).toBeVisible({ timeout: 90_000 })
  await expect(ready.getByRole('link', { name: /Download/ })).toHaveAttribute('href', /\/api\/v1\/artifacts\/report-/)
})
