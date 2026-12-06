import { expect, test, type Page } from '@playwright/test'
import { mkdirSync } from 'node:fs'
import path from 'node:path'

const username = process.env.ADMIN21_USERNAME
const manager = process.env.ADMIN21_MANAGER
const password = process.env.ADMIN21_PASSWORD
const capture = process.env.WORKFLOW21_SCREENSHOTS === '1'
const output = path.resolve('..', 'docs', 'intelligent-workflow-2.1', 'screenshots')

async function login(page: Page, name: string) {
  await page.goto('/app')
  await page.getByLabel('Логин').fill(name)
  await page.getByLabel('Пароль').fill(password!)
  await page.getByRole('button', { name: 'Войти', exact: true }).click()
  await expect(page.locator('.admin-shell')).toBeVisible()
}

async function screenshot(page: Page, name: string, project: string) {
  if (!capture) return
  mkdirSync(output, { recursive: true })
  await page.screenshot({ path: path.join(output, `${project}-${name}.png`), fullPage: true, animations: 'disabled' })
}

test.describe('intelligent organisational workflow', () => {
  test.skip(!username || !password, 'Set isolated synthetic workspace credentials.')

  test('contact details, identity gate, response continuation and reconciliation are visible', async ({ page }, testInfo) => {
    await login(page, username!)
    const routes = await (await page.request.get('/api/admin/routes/')).json() as Array<{id: number; patient_id: number; status: string}>
    const route = routes.find((row) => row.status === 'active')
    expect(route).toBeTruthy()
    await page.goto(`/app/patients/${route!.patient_id}?route=${route!.id}`)
    await expect(page.getByRole('heading', { name: 'Связь с пациентом' })).toBeVisible()
    await screenshot(page, 'patient-route', testInfo.project.name)
    await page.getByRole('button', { name: 'Записи', exact: true }).click()
    await expect(page.getByRole('heading', { name: 'Записи' })).toBeVisible()
    await screenshot(page, 'appointment-reconciliation', testInfo.project.name)
    await page.getByRole('button', { name: 'Маршрут', exact: true }).click()
    await page.getByRole('button', { name: 'Связаться с пациентом' }).click()
    const dialog = page.getByRole('dialog', { name: 'Результат контакта' })
    await expect(dialog.getByRole('heading', { name: 'Организационный шаблон звонка' })).toHaveCount(0)
    await screenshot(page, 'identity-gate', testInfo.project.name)
    await dialog.getByLabel('Личность подтверждена').check()
    await expect(dialog.getByRole('heading', { name: 'Организационный шаблон звонка' })).toBeVisible()
    await dialog.getByLabel('Результат разговора').selectOption('already_booked')
    await expect(dialog).toContainText('проверю сведения о записи')
    await screenshot(page, 'response-continuation', testInfo.project.name)
    await dialog.getByRole('button', { name: 'Закрыть' }).click()
  })

  test('manager sees aggregates and cannot access front desk patient API', async ({ page }, testInfo) => {
    test.skip(!manager, 'Set manager username.')
    await login(page, manager!)
    await expect(page.getByRole('heading', { name: 'Аналитика маршрутов' })).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Как рассчитаны показатели' })).toBeVisible()
    await screenshot(page, 'manager-analytics', testInfo.project.name)
    const response = await page.request.get('/api/admin/patients/')
    expect(response.status()).toBe(403)
    await page.goto('/app/patients')
    await expect(page.getByRole('heading', { name: 'Аналитика маршрутов' })).toBeVisible()
  })
})
