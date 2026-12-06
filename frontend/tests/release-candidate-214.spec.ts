import { expect, test } from '@playwright/test'
import { mkdirSync } from 'node:fs'
import path from 'node:path'

const username = process.env.RELEASE211_FRONTDESK
const password = process.env.RELEASE211_PASSWORD
const evidence = path.resolve('..', 'docs', 'release-candidate-2.1.4', 'screenshots')
async function login(page: import('@playwright/test').Page) {
  await page.goto('/app')
  await page.getByLabel('Логин').fill(username!)
  await page.getByLabel('Пароль').fill(password!)
  await page.getByRole('button', { name: 'Войти', exact: true }).click()
  await expect(page.locator('.admin-shell')).toBeVisible()
}
async function shot(page: import('@playwright/test').Page, name: string) {
  mkdirSync(evidence, { recursive: true })
  await page.screenshot({ path: path.join(evidence, `${name}.png`), fullPage: true, animations: 'disabled' })
}
test.describe('2.1.4 targeted browser acceptance', () => {
  test.skip(!username || !password, 'Local synthetic account required')

  test('delayed patient response cannot replace a newer card; error has a working retry', async ({ page }) => {
    await login(page)
    const patients = await (await page.request.get('/api/admin/patients/?registry=1&page_size=50')).json() as { results: Array<{ id: number; code: string }> }
    const first = patients.results.find((item) => item.code === 'P009')!
    const second = patients.results.find((item) => item.code === 'P021')!
    let delayed = false
    await page.route(`**/api/admin/patients/${first.id}/`, async (route) => {
      delayed = true
      await new Promise((resolve) => setTimeout(resolve, 3000))
      await route.continue()
    })
    await page.goto(`/app/patients/${first.id}`, { waitUntil: 'domcontentloaded' })
    await expect(page.getByRole('status')).toBeVisible()
    await page.getByRole('navigation', { name: 'Разделы' }).getByRole('link', { name: 'Пациенты' }).click()
    await page.getByPlaceholder('Поиск по ФИО или коду').fill('P021')
    await page.locator(`a[href^="/app/patients/${second.id}"]`).first().click()
    await expect(page.locator('.admin-patient-header')).toContainText('P021')
    await expect(page.locator('.admin-patient-header')).not.toContainText('P009')
    expect(delayed).toBe(true)
    await page.waitForTimeout(3200)
    await expect(page.locator('.admin-patient-header')).toContainText('P021')
    await expect(page.locator('.admin-patient-header')).not.toContainText('P009')
    await shot(page, '13-delayed-patient-switch')
    await page.unrouteAll()
    let failed = false
    await page.route(`**/api/admin/patients/${first.id}/`, async (route) => {
      if (!failed) { failed = true; await route.fulfill({ status: 503, body: 'Synthetic server error' }) }
      else await route.continue()
    })
    await page.goto(`/app/patients/${first.id}`)
    await expect(page.getByRole('alert')).toContainText('Не удалось загрузить данные')
    expect(failed).toBe(true)
    await shot(page, '14-server-error')
    await page.getByRole('button', { name: 'Повторить' }).click()
    await expect(page.locator('.admin-patient-header')).toContainText('P009')
    await shot(page, '15-error-recovered')
  })
})
