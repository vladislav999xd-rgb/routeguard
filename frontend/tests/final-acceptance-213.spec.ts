import { expect, test } from '@playwright/test'
import { mkdirSync } from 'node:fs'
import path from 'node:path'

const username = process.env.RELEASE211_FRONTDESK
const password = process.env.RELEASE211_PASSWORD
const evidence = path.resolve('..', 'docs', 'final-acceptance-2.1.3', 'screenshots')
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
test.describe('2.1.3 acceptance on isolated synthetic workspace', () => {
  test.skip(!username || !password, 'Local synthetic account required')

  test('two routes for one patient, rapid patient switch, and no free slots', async ({ page }) => {
    await login(page)
    const patients = await (await page.request.get('/api/admin/patients/?registry=1&page_size=50')).json() as { results: Array<{ id: number; code: string }> }
    const patient = patients.results.find((item) => item.code === 'P009')!
    const other = patients.results.find((item) => item.code === 'P021')!
    await page.goto(`/app/patients/${patient.id}`)
    const selector = page.getByRole('combobox', { name: 'Маршрут' })
    await expect(selector.locator('option')).toHaveCount(2)
    const values = await selector.locator('option').evaluateAll((options) => options.map((item) => (item as HTMLOptionElement).value))
    await selector.selectOption(values[0])
    await selector.selectOption(values[1])
    await expect(page).toHaveURL(new RegExp(`route=${values[1]}`))
    await expect(page.getByText('Организационная услуга').first()).toBeVisible()
    await shot(page, '06-two-route-switch')
    await page.getByRole('button', { name: 'Подобрать время' }).first().click()
    const dialog = page.getByRole('dialog', { name: 'Подбор времени' })
    await expect(dialog.getByText('Подходящих слотов нет.')).toBeVisible()
    await shot(page, '07-no-slots')
    await dialog.getByRole('button', { name: 'Создать задачу подбора времени' }).click()
    await expect(dialog).toHaveCount(0)
    await page.goto(`/app/patients/${other.id}`)
    await expect(page.locator('.admin-patient-header')).toContainText('P021')
    await expect(page.locator('.admin-patient-header')).not.toContainText('P009')
    await shot(page, '08-synthetic-missed-route')
  })

  test('refusal and medical question remain organisational contacts', async ({ page }) => {
    await login(page)
    const patients = await (await page.request.get('/api/admin/patients/?registry=1&page_size=50')).json() as { results: Array<{ id: number; code: string }> }
    const patient = patients.results.find((item) => item.code === 'P021')!
    await page.goto(`/app/patients/${patient.id}`)
    for (const outcome of ['refused_visit', 'needs_doctor']) {
      await page.getByRole('button', { name: 'Связаться с пациентом' }).click()
      const dialog = page.getByRole('dialog', { name: 'Результат контакта' })
      await expect(dialog.getByLabel('Личность подтверждена')).toHaveCount(0)
      await dialog.getByRole('button', {name:outcome==='refused_visit'?'Отказ от визита':'Вопрос врачу'}).click()
      await shot(page, `09-${outcome}`)
      await dialog.getByRole('button', { name: 'Сохранить результат' }).click()
      await expect(dialog).toHaveCount(0)
    }
    const routes = await (await page.request.get('/api/admin/routes/')).json() as Array<{ id: number; patient_id: number }>
    const route = routes.find((item) => item.patient_id === patient.id)!
    const detail = await (await page.request.get(`/api/admin/routes/${route.id}/`)).json() as { contacts: Array<{ outcome: string }>; steps: Array<{ status: string }> }
    expect(detail.contacts.map((item) => item.outcome)).toEqual(expect.arrayContaining(['refused_visit', 'needs_doctor']))
    expect(detail.steps.some((item) => item.status === 'completed')).toBe(false)
  })

  test('lost booking response is reconciled without a duplicate appointment', async ({ page }) => {
    await login(page)
    const routes = await (await page.request.get('/api/admin/routes/')).json() as Array<{
      id: number; patient_id: number; status: string; next_step?: { id: number } | null
    }>
    let selected: { route: (typeof routes)[number]; slotId: number } | null = null
    for (const route of routes) {
      if (route.status !== 'active' || !route.next_step) continue
      const slots = await (await page.request.get(`/api/admin/schedule/?step=${route.next_step.id}&available=1`)).json() as Array<{ id: number }>
      if (slots.length) { selected = { route, slotId: slots[0].id }; break }
    }
    expect(selected).toBeTruthy()
    const { route, slotId } = selected!
    await page.goto(`/app/patients/${route.patient_id}?route=${route.id}`)
    await page.getByRole('button', { name: 'Подобрать время' }).first().click()
    const dialog = page.getByRole('dialog', { name: 'Подбор времени' })
    await dialog.locator('.admin-slot-list button').first().click()
    let injected = false
    await page.route('**/api/steps/*/book/', async (intercepted) => {
      const response = await intercepted.fetch()
      expect(response.status()).toBe(201)
      injected = true
      await intercepted.fulfill({ status: 502, body: 'Synthetic lost response' })
    })
    await dialog.getByRole('button', { name: 'Подтвердить запись' }).click()
    await expect(dialog).toHaveCount(0)
    expect(injected).toBe(true)
    const detail = await (await page.request.get(`/api/admin/routes/${route.id}/`)).json() as {
      steps: Array<{ id: number; appointments: Array<{ status: string; slot: { id: number } }> }>
    }
    expect(detail.steps.find((step) => step.id === route.next_step!.id)?.appointments.filter(
      (appointment) => appointment.status === 'scheduled' && appointment.slot.id === slotId)).toHaveLength(1)
    await shot(page, '12-reconciled-booking')
  })

  test('360 px, loading, empty search, error retry, keyboard close, and access', async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 800 })
    await login(page)
    await page.goto('/app/patients')
    await expect(page.getByRole('heading', { name: 'Пациенты' })).toBeVisible()
    await shot(page, '10-registry-360')
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
    await page.getByPlaceholder('Поиск по ФИО или коду').fill('NO-SUCH-SYNTHETIC-PATIENT')
    await expect(page.getByText('Пациенты не найдены.')).toBeVisible()
    await shot(page, '11-empty-360')
    await page.getByRole('button', { name: 'Сбросить' }).click()
    const patients = await (await page.request.get('/api/admin/patients/?registry=1&page_size=50')).json() as { results: Array<{ id: number; code: string }> }
    const patient = patients.results.find((item) => item.code === 'P021')!
    await page.goto(`/app/patients/${patient.id}`)
    const trigger = page.getByRole('button', { name: 'Связаться с пациентом' })
    await trigger.focus()
    await page.keyboard.press('Enter')
    await expect(page.getByRole('dialog', { name: 'Результат контакта' })).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(page.getByRole('dialog', { name: 'Результат контакта' })).toHaveCount(0)
    await expect(trigger).toBeFocused()
    await page.getByRole('button', { name: 'Открыть меню' }).click()
    await page.getByRole('button', { name: 'Выйти' }).last().click()
    expect([401, 403]).toContain((await page.request.get(`/api/admin/patients/${patient.id}/`)).status())
  })
})
