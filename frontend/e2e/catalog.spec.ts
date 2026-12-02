import { expect, test } from '@playwright/test'
import { login, ORDERS } from './helpers'

test.beforeEach(async ({ page }) => {
  await login(page)
})

test('demo connection is listed and passes the five-stage test', async ({ page }) => {
  await page.getByRole('link', { name: 'Connections' }).click()
  const card = page.getByTestId('connection-1')
  await expect(card).toContainText('demo')
  await card.getByRole('button', { name: 'Test' }).click()
  const result = page.getByRole('region', { name: 'Connection test result' })
  await expect(result).toBeVisible()
  for (const stage of ['catalog', 'storage', 'metadata', 'manifests', 'data_files']) {
    await expect(result.locator(`[data-stage="${stage}"]`)).toHaveAttribute('data-status', 'ok')
  }
})

test('browses namespaces lazily and opens a table from the catalog tree', async ({ page }) => {
  await page.getByRole('link', { name: 'Catalog Explorer', exact: true }).click()
  const tree = page.getByRole('tree', { name: /Catalog/ })
  const sales = tree.getByRole('treeitem', { name: /sales/ })
  await expect(sales).toBeVisible()
  await sales.click() // selecting a namespace expands it (children are fetched on demand)
  await expect(sales).toHaveAttribute('aria-expanded', 'true')
  await tree.getByRole('treeitem', { name: /orders/ }).click()
  await expect(page).toHaveURL(new RegExp(`/t/${ORDERS}`))
  await expect(page.getByRole('heading', { name: 'sales.orders', level: 1 }).first()).toBeVisible()
  await expect(page.getByText('Snapshots').first()).toBeVisible()
})
