import { expect, test, type Page } from '@playwright/test'
import { mkdirSync } from 'node:fs'
import path from 'node:path'

const username = process.env.RELEASE211_FRONTDESK
const manager = process.env.RELEASE211_MANAGER
const password = process.env.RELEASE211_PASSWORD
const mutate = process.env.RELEASE211_MUTATIONS === '1'
const screenshotDir = process.env.RELEASE211_SCREENSHOT_DIR
const savedAiRoute = Number(process.env.RELEASE211_SAVED_AI_ROUTE || 0)

async function shot(page: Page, name: string) {
  if (!screenshotDir) return
  mkdirSync(screenshotDir, { recursive: true })
  await page.screenshot({ path: path.join(screenshotDir, `${name}.png`), fullPage: true, animations: 'disabled' })
}

async function login(page: Page, name: string) {
  await page.goto('/app')
  await page.getByLabel('Логин').fill(name)
  await page.getByLabel('Пароль').fill(password!)
  await page.getByRole('button', { name: 'Войти', exact: true }).click()
  await expect(page.locator('.admin-shell')).toBeVisible()
}

async function openActivePatient(page: Page) {
  const response = await page.request.get('/api/admin/routes/')
  expect(response.status()).toBe(200)
  const routes = await response.json() as Array<{ id: number; patient_id: number; status: string }>
  const route = routes.find((row) => row.status === 'active')
  expect(route).toBeTruthy()
  await page.goto(`/app/patients/${route!.patient_id}?route=${route!.id}`)
  await expect(page.locator('.admin-patient-header')).toBeVisible()
  return route!
}

test.describe('MedMarshrut 2.1.1 browser readiness', () => {
  test.skip(!username || !manager || !password, 'Isolated synthetic front desk and manager accounts required.')

  test('logout, back navigation and role switch do not restore the previous patient view', async ({ page }, testInfo) => {
    test.skip(testInfo.project.name !== 'desktop', 'The complete role switch is checked once at desktop width.')
    await login(page, username!)
    const route = await openActivePatient(page)
    await expect(page.locator('.admin-patient-header')).toBeVisible()
    const previousPatient = await page.locator('.admin-patient-header h1').innerText()
    await page.getByRole('button', { name: 'Выйти' }).last().click()
    await expect(page.locator('.admin-patient-header')).toHaveCount(0)
    const unauthenticated = await page.request.get(`/api/admin/routes/${route.id}/`)
    expect([401, 403]).toContain(unauthenticated.status())
    await page.goBack()
    await expect(page.locator('.admin-patient-header')).toHaveCount(0)
    await page.reload()
    await expect(page.locator('.admin-patient-header')).toHaveCount(0)

    await login(page, manager!)
    await expect(page.getByRole('heading', { name: 'Аналитика маршрутов' })).toBeVisible()
    const afterSwitch = await page.evaluate(() => [document.documentElement.outerHTML,
      JSON.stringify(Object.entries(localStorage)), JSON.stringify(Object.entries(sessionStorage))].join(' '))
    expect(afterSwitch).not.toContain(previousPatient)
    expect((await page.request.get(`/api/admin/routes/${route.id}/`)).status()).toBe(403)
    await page.goto(`/app/patients/${route.patient_id}?route=${route.id}`)
    await expect(page.locator('.admin-patient-header')).toHaveCount(0)
    await expect(page.getByRole('heading', { name: 'Аналитика маршрутов' })).toBeVisible()
    await page.getByRole('button', { name: 'Выйти' }).last().click()

    await login(page, username!)
    expect((await page.request.get('/api/admin/analytics/')).status()).toBe(403)
    await expect(page.getByRole('heading', { name: /Добрый день/ })).toBeVisible()
  })

  test('direct call opening, reviewed template and adaptive reply remain usable at narrow and wide widths', async ({ page }, testInfo) => {
    test.skip(!['mobile', 'desktop'].includes(testInfo.project.name), 'Representative widths only.')
    await login(page, username!)
    await openActivePatient(page)
    await page.getByRole('button', { name: 'Связаться с пациентом' }).click()
    const dialog = page.getByRole('dialog', { name: 'Результат контакта' })
    await expect(dialog.locator('.admin-script')).toBeVisible()
    await expect(dialog.getByRole('button', { name: 'Сохранить результат' })).toBeDisabled()
    await expect(dialog.getByLabel('Личность подтверждена')).toHaveCount(0)
    await dialog.getByRole('button', { name: 'Другое время', exact:true }).click()
    await expect(dialog.getByRole('heading', { name: 'Организационный шаблон звонка' })).toBeVisible()
    await expect(dialog.locator('.admin-script')).toContainText('Я проверю расписание')
    await expect(dialog.getByRole('button', { name: 'Скопировать проверенный текст' })).toBeDisabled()
    await dialog.getByLabel('Текст проверен сотрудником').check()
    await expect(dialog.getByRole('button', { name: 'Скопировать проверенный текст' })).toBeEnabled()
    await dialog.getByRole('button', { name:'Вопрос врачу' }).click()
    await expect(dialog.getByRole('button', { name:'Скопировать проверенный текст' })).toBeDisabled()
    await expect(dialog.locator('.call-slots')).toHaveCount(0)
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth)
    expect(overflow).toBe(false)
  })

  test('contact, booking and manager aggregates reflect explicit browser actions', async ({ page }, testInfo) => {
    test.skip(!mutate || testInfo.project.name !== 'desktop', 'Mutation check uses a fresh isolated synthetic database.')
    await login(page, username!)
    const routes = await (await page.request.get('/api/admin/routes/')).json() as Array<{
      id: number; patient_id: number; status: string; next_step?: { id: number; status?: string } | null
    }>
    let selected: { route: (typeof routes)[number]; slotId: number } | null = null
    for (const route of routes) {
      if (route.status !== 'active' || !route.next_step || route.next_step.status === 'scheduled') continue
      const slotsResponse = await page.request.get(`/api/admin/schedule/?step=${route.next_step.id}&available=1`)
      if (slotsResponse.status() !== 200) continue
      const slots = await slotsResponse.json() as Array<{ id: number }>
      if (slots.length) { selected = { route, slotId: slots[0].id }; break }
    }
    expect(selected).toBeTruthy()
    const { route, slotId } = selected!
    await page.goto(`/app/patients/${route.patient_id}?route=${route.id}`)
    await expect(page.locator('.admin-patient-header')).toBeVisible()
    await shot(page, '01-patient-before-contact')
    await page.getByRole('button', { name: 'Связаться с пациентом' }).click()
    const dialog = page.getByRole('dialog', { name: 'Результат контакта' })
    await shot(page, '02-call-opening')
    await expect(dialog.getByLabel('Личность подтверждена')).toHaveCount(0)
    await dialog.getByRole('button', { name: 'Другое время', exact:true }).click()
    await shot(page, '03-adaptive-continuation')
    await dialog.getByRole('button', { name: 'Сохранить результат' }).click()
    await expect(dialog).toHaveCount(0)

    const contactResponse = await page.request.get(`/api/admin/routes/${route.id}/`)
    expect(contactResponse.status()).toBe(200)
    const afterContact = await contactResponse.json() as {
      contacts: Array<{ outcome: string }>; steps: Array<{ appointments: Array<{ slot: { id: number } }> }>
    }
    expect(afterContact.contacts.some((row) => row.outcome === 'no_suitable_time')).toBe(true)
    await page.getByRole('button', { name: 'Подобрать время' }).first().click()
    const booking = page.getByRole('dialog', { name: 'Подбор времени' })
    await expect(booking.locator('.admin-slot-list button').first()).toBeVisible()
    await booking.locator('.admin-slot-list button').first().click()
    await booking.getByRole('button', { name: 'Подтвердить запись' }).click()
    await expect(booking).toHaveCount(0)
    await shot(page, '04-booking-confirmed')
    const afterBooking = await (await page.request.get(`/api/admin/routes/${route.id}/`)).json() as typeof afterContact
    expect(afterBooking.steps.some((step) => step.appointments.some((row) => row.slot.id === slotId))).toBe(true)

    await page.getByRole('button', { name: 'Выйти' }).last().click()
    await login(page, manager!)
    const analytics = await page.request.get('/api/admin/analytics/')
    expect(analytics.status()).toBe(200)
    const result = await analytics.json() as { contact_outcomes: Record<string, number> }
    expect(result.contact_outcomes.no_suitable_time).toBeGreaterThanOrEqual(1)
    await expect(page.getByRole('heading', { name: 'Результаты контактов' })).toBeVisible()
    await shot(page, '05-manager-after-contact')
  })
})

test('a saved GigaChat script is read from the server without a new provider request', async ({ page }, testInfo) => {
  test.skip(!username || !password || !savedAiRoute || testInfo.project.name !== 'desktop',
    'Requires an isolated synthetic route with a saved, validated real result.')
  let generationPosts = 0
  page.on('request', (request) => {
    if (request.method() === 'POST' && request.url().includes(`/admin/routes/${savedAiRoute}/communication-script/`)) generationPosts++
  })
  await login(page, username!)
  const list = await (await page.request.get('/api/admin/routes/')).json() as Array<{ id: number; patient_id: number }>
  const route = list.find((item) => item.id === savedAiRoute)
  expect(route).toBeTruthy()
  const savedResponse = await page.request.get(`/api/admin/routes/${savedAiRoute}/communication-script/`)
  expect(savedResponse.status()).toBe(200)
  const saved = await savedResponse.json() as { source: string; stale: boolean; full_text: string }
  expect(saved.source).toBe('provider_draft')
  expect(saved.stale).toBe(false)
  await page.goto(`/app/patients/${route!.patient_id}?route=${savedAiRoute}`)
  await expect(page.getByRole('button', { name: 'Связаться с пациентом' })).toBeVisible()
  await page.getByRole('button', { name: 'Связаться с пациентом' }).click()
  const dialog = page.getByRole('dialog', { name: 'Результат контакта' })
  await expect(dialog.getByLabel('Личность подтверждена')).toHaveCount(0)
  await expect(dialog.getByRole('heading', { name: 'Сценарий GigaChat' })).toBeVisible()
  await expect(dialog).toContainText('Показан ранее сохранённый результат ИИ')
  await expect(dialog.locator('.admin-script > p').first()).toContainText('Вам удобно сейчас говорить?')
  await expect(dialog.getByText('Полный сценарий для проверки')).toHaveCount(0)
  await expect(dialog.locator('.call-lead')).toContainText(saved.full_text.split('\n\n').slice(1).join(' '))
  await shot(page, '06-real-ai-s1')
  await dialog.evaluate((element) => { element.scrollTop = element.scrollHeight })
  await shot(page, '07-real-ai-s1-metadata')
  expect(generationPosts).toBe(0)
})
