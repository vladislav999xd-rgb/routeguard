import { expect, test } from '@playwright/test'
import { mkdirSync } from 'node:fs'
import path from 'node:path'
import { execFileSync } from 'node:child_process'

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

  test('one synthetic missed-visit story through contact, booking, reviewer, and analytics', async ({ page }, testInfo) => {
    test.skip(testInfo.project.name !== 'desktop' || !process.env.REHEARSAL214_MEDICAL || !process.env.REHEARSAL214_MANAGER || !process.env.REHEARSAL214_MEDICAL_PASSWORD || !process.env.REHEARSAL214_DB, 'Isolated rehearsal fixture required')
    const patientId = Number(process.env.REHEARSAL214_PATIENT_ID)
    const routeId = Number(process.env.REHEARSAL214_ROUTE_ID)
    const slotId = Number(process.env.REHEARSAL214_SLOT_ID)
    const initial = await page.request.get(`/api/admin/routes/${routeId}/`)
    expect([401, 403]).toContain(initial.status())
    await page.goto('/app')
    await page.getByLabel('Логин').fill(process.env.REHEARSAL214_MANAGER!)
    await page.getByLabel('Пароль').fill(password!)
    await page.getByRole('button', { name: 'Войти', exact: true }).click()
    await expect(page.getByRole('heading', { name: 'Аналитика маршрутов' })).toBeVisible()
    const baseline = await (await page.request.get('/api/admin/analytics/')).json() as { restored_appointments: number; contact_outcomes: Record<string, number> }
    await page.getByRole('button', { name: 'Выйти' }).last().click()
    await login(page)
    const before = await (await page.request.get(`/api/admin/routes/${routeId}/`)).json() as {
      appointment_reconciliation: Array<{ state: string; booking_actor: string | null }>; tasks: Array<{ kind: string; status: string }>
    }
    expect(before.appointment_reconciliation).toHaveLength(2)
    expect(before.appointment_reconciliation[0].state).toBe('missed')
    expect(before.appointment_reconciliation[1]).toMatchObject({ state: 'dependency_conflict', booking_actor: 'doctor' })
    expect(before.tasks.some((task) => task.status === 'open')).toBe(true)
    await page.goto(`/app/patients/${patientId}?route=${routeId}`)
    await expect(page.locator('.admin-patient-header')).toContainText('P021')
    await shot(page, '01-missed-visit-task')
    await page.getByRole('button', { name: 'Связаться с пациентом' }).click()
    const contact = page.getByRole('dialog', { name: 'Результат контакта' })
    await expect(contact.getByLabel('Личность подтверждена')).toHaveCount(0)
    await expect(contact.locator('.admin-script')).toBeVisible()
    await shot(page, '02-reviewed-template')
    await contact.getByRole('button', { name: 'Хочет записаться', exact:true }).click()
    await contact.getByRole('button', { name: 'Сохранить результат' }).click()
    await expect(contact).toHaveCount(0)
    await shot(page, '03-contact-saved')
    await page.getByRole('button', { name: 'Подобрать время' }).first().click()
    const booking = page.getByRole('dialog', { name: 'Подбор времени' })
    await expect(booking.locator('.admin-slot-list button').first()).toBeVisible()
    await booking.locator('.admin-slot-list button').first().click()
    await shot(page, '04-slot-selected')
    await booking.getByRole('button', { name: 'Подтвердить запись' }).click()
    await expect(booking).toHaveCount(0)
    const afterBooking = await (await page.request.get(`/api/admin/routes/${routeId}/`)).json() as { steps: Array<{ appointments: Array<{ slot: { id: number }; status: string }> }> }
    expect(afterBooking.steps.some((step) => step.appointments.some((a) => a.slot.id === slotId && a.status === 'scheduled'))).toBe(true)
    await shot(page, '05-booking-confirmed')
    await page.getByRole('button', { name: 'Выйти' }).last().click()
    await page.goto('/app')
    await page.getByLabel('Логин').fill(process.env.REHEARSAL214_MEDICAL!)
    await page.getByLabel('Пароль').fill(process.env.REHEARSAL214_MEDICAL_PASSWORD!)
    await page.getByRole('button', { name: 'Войти', exact: true }).click()
    await expect(page.getByRole('button', { name: 'Выйти' }).last()).toBeVisible()
    await page.goto(`/app/routes/${routeId}`)
    await expect(page.getByRole('button', { name: 'Отметить выполненным' }).first()).toBeVisible()
    await shot(page, '06-medical-reviewer-before')
    await page.getByRole('button', { name: 'Отметить выполненным' }).first().click()
    await expect(page.getByText('Нельзя подтвердить выполнение до времени запланированного посещения.')).toBeVisible()
    execFileSync(process.platform === 'win32' ? 'py' : 'python3', [
      ...(process.platform === 'win32' ? ['-3.12'] : []),
      path.resolve('tests', 'fixtures', 'advance_rehearsal_214.py'),
    ], { cwd: path.resolve('..'), env: process.env, stdio: 'pipe' })
    await page.reload()
    await expect(page.getByRole('button', { name: 'Отметить выполненным' }).first()).toBeVisible()
    await page.getByRole('button', { name: 'Отметить выполненным' }).first().click()
    await expect(page.getByText('Шаг выполнен', { exact: true })).toBeVisible()
    await shot(page, '07-medical-reviewer-after')
    await page.getByRole('button', { name: 'Выйти' }).last().click()
    await page.goto('/app')
    await page.getByLabel('Логин').fill(process.env.REHEARSAL214_MANAGER!)
    await page.getByLabel('Пароль').fill(password!)
    await page.getByRole('button', { name: 'Войти', exact: true }).click()
    await expect(page.getByRole('button', { name: 'Выйти' }).last()).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Аналитика маршрутов' })).toBeVisible()
    const final = await (await page.request.get('/api/admin/analytics/')).json() as { restored_appointments: number; contact_outcomes: Record<string, number> }
    expect(final.restored_appointments).toBeGreaterThan(baseline.restored_appointments)
    expect(final.contact_outcomes.reached).toBeGreaterThan(baseline.contact_outcomes.reached || 0)
    await shot(page, '08-manager-analytics')
  })
})
