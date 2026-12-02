import { expect, test } from '@playwright/test'
import { login, ORDERS_URL } from './helpers'

test.beforeEach(async ({ page }) => {
  await login(page)
})

test('metadata explorer: lazy tree, keyboard navigation and raw JSON pane', async ({ page }) => {
  await page.goto(`${ORDERS_URL}/metadata`)
  const tree = page.getByRole('tree', { name: 'Logical metadata tree' })
  await expect(tree.getByRole('treeitem', { name: /orders/ })).toBeVisible()

  // arrow keys move focus; ArrowRight expands a collapsed branch
  const snapshots = tree.getByRole('treeitem', { name: /^Snapshots \(/ })
  await snapshots.focus()
  await page.keyboard.press('ArrowRight')
  await expect(snapshots).toHaveAttribute('aria-expanded', 'true')
  await page.keyboard.press('ArrowDown')
  await page.keyboard.press('Enter')

  // selected node shows in the URL, centre pane and the JSON inspector
  await expect(page).toHaveURL(/node=snapshot%3A\d+/)
  await expect(page.getByLabel('Selected object details').getByRole('heading', { level: 2 })).toContainText('Snapshot')
  await expect(page.getByLabel('Raw JSON inspector pane')).toContainText('snapshot-id')

  // JSON search
  await page.getByLabel(/^Search Raw JSON/).fill('sequence')
  await expect(page.getByLabel('Raw JSON inspector pane').getByText(/1\/\d+/)).toBeVisible()
})

test('snapshots: commit graph renders and a node opens the detail drawer', async ({ page }) => {
  await page.goto(`${ORDERS_URL}/snapshots`)
  const graph = page.getByTestId('snapshot-graph')
  await expect(graph).toBeVisible()
  await expect(graph.locator('.react-flow__node').first()).toBeVisible()
  expect(await graph.locator('.react-flow__node').count()).toBeGreaterThanOrEqual(3)
  await graph.locator('.react-flow__node').first().click()
  await expect(page.getByRole('dialog')).toContainText('Snapshot')
  await expect(page.getByRole('dialog')).toContainText('Manifests')
})
