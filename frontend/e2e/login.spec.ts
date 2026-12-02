import { expect, test } from '@playwright/test'
import { login, PASSWORD, USER } from './helpers'

test.describe('login', () => {
  test('rejects wrong credentials with a clear message', async ({ page }) => {
    await page.goto('/login')
    await page.getByLabel('Username').fill(USER)
    await page.getByLabel('Password').fill('definitely-wrong-1')
    await page.getByRole('button', { name: 'Sign in', exact: true }).click()
    await expect(page.getByRole('alert')).toBeVisible()
    await expect(page).toHaveURL(/\/login/)
  })

  test('signs in, keeps no token in browser storage, and signs out', async ({ page }) => {
    await login(page)
    const stored = await page.evaluate(() => JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage }))
    expect(stored).not.toMatch(/access_token|eyJ[A-Za-z0-9_-]{20,}/)
    expect(stored).not.toContain(PASSWORD)
    await page.getByRole('button', { name: 'User menu' }).click()
    await page.getByRole('menuitem', { name: 'Sign out' }).click()
    await expect(page).toHaveURL(/\/login/)
  })

  test('redirects anonymous visitors to the login page', async ({ page }) => {
    await page.goto('/catalog')
    await expect(page).toHaveURL(/\/login/)
  })
})
