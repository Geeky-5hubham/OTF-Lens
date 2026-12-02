import { expect, type Page } from '@playwright/test'

export const USER = process.env.E2E_USER ?? 'admin'
export const PASSWORD = process.env.E2E_PASSWORD ?? 'admin-dev-pass-1'
/** Table ref of the demo table sales.orders (connection 1, ident "sales.orders"). */
export const ORDERS = '1~c2FsZXMub3JkZXJz'
export const ORDERS_URL = `/t/${ORDERS}`

export async function login(page: Page): Promise<void> {
  await page.goto('/login')
  await page.getByLabel('Username').fill(USER)
  await page.getByLabel('Password').fill(PASSWORD)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await expect(page.getByRole('heading', { name: /Welcome/ })).toBeVisible()
}
