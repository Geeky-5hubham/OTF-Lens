import { expect, test } from '@playwright/test'
import { login, ORDERS_URL } from './helpers'

test.beforeEach(async ({ page }) => {
  await login(page)
})

test('files: filters are applied server-side and reflected in the URL', async ({ page }) => {
  await page.goto(`${ORDERS_URL}/files`)
  const table = page.getByRole('table', { name: 'Files' })
  await expect(table.locator('tbody tr[data-index]').first()).toBeVisible()
  const before = await table.locator('tbody tr[data-index]').count()

  await page.getByRole('button', { name: 'Show' }).first().click()
  await page.getByLabel('Path contains').fill('region=EU')
  await page.getByRole('button', { name: 'Apply filters' }).click()
  await expect(page).toHaveURL(/path=region%3DEU/)
  await expect.poll(async () => table.locator('tbody tr[data-index]').count()).toBeLessThan(before)

  await page.getByLabel('Group by').selectOption('partition')
  await expect(page).toHaveURL(/group_by=partition/)
  await expect(page.getByRole('table', { name: 'File groups' })).toBeVisible()
})

test('diagnostics: run a job, see the score and keep N/A checks out of the failures', async ({ page }) => {
  await page.goto(`${ORDERS_URL}/diagnostics`)
  await page.getByRole('button', { name: /Run diagnostics|Re-run diagnostics/ }).first().click()
  await expect(page.getByTestId('finding-counts')).toBeVisible({ timeout: 60_000 })
  await expect(page.getByTestId('finding-counts')).toContainText('not applicable')
  await expect(page.getByText('Scoring methodology')).toBeVisible()
  await expect(page.getByRole('img', { name: /Overall health score/ })).toBeVisible()
})

test('comparisons: snapshot diff summarises record and file changes', async ({ page }) => {
  await page.goto(`${ORDERS_URL}/compare`)
  await expect(page.getByText('Record delta')).toBeVisible()
  await expect(page.getByText(/Added files \(\d+\)/)).toBeVisible()
  await page.getByRole('tab', { name: 'Metadata JSON diff' }).click()
  await expect(page.getByText('Change tree')).toBeVisible()
})
