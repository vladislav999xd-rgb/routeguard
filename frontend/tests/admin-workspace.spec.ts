import { expect, test, type Page } from '@playwright/test'
import { mkdirSync } from 'node:fs'
import path from 'node:path'

const username = process.env.ADMIN21_USERNAME
const password = process.env.ADMIN21_PASSWORD
const screenshots = process.env.ADMIN21_SCREENSHOTS === '1'
const mutations = process.env.ADMIN21_MUTATIONS === '1'
const registration = process.env.ADMIN21_REGISTRATION === '1'
const screenshotDir = path.resolve('..', 'docs', 'admin-workspace-2.1', 'screenshots')

async function login(page: Page) {
  await page.goto('/app')
  await page.getByLabel('Логин').fill(username!)
  await page.getByLabel('Пароль').fill(password!)
  await page.getByRole('button', { name: 'Войти', exact: true }).click()
  await expect(page.getByRole('heading', { name: /Добрый день/ })).toBeVisible()
}

async function visit(page: Page, url: string, heading: string | RegExp) {
  await page.goto(url)
  await expect(page.getByRole('heading', { name: heading }).first()).toBeVisible()
  await expect(page.locator('.admin-shell')).toBeVisible()
  await expect(page.getByText('Загрузка данных…')).toHaveCount(0)
  const width = await page.evaluate(() => ({
    document: document.documentElement.scrollWidth,
    viewport: window.innerWidth,
    offenders: [...document.querySelectorAll<HTMLElement>('*')].filter((element) => element.getBoundingClientRect().right > window.innerWidth + 2).slice(0, 5).map((element) => `${element.tagName.toLowerCase()}.${element.className?.toString().replace(/\s+/g, '.') || ''}`),
  }))
  expect(width.document, `Global horizontal overflow at ${url}, viewport ${width.viewport}; ${width.offenders.join(', ')}`).toBeLessThanOrEqual(width.viewport)
}

async function shot(page: Page, project: string, name: string) {
  mkdirSync(screenshotDir, { recursive: true })
  await page.screenshot({ path: path.join(screenshotDir, `${project}-${name}.png`), fullPage: true, animations: 'disabled' })
}

test.describe('front desk workspace 2.1', () => {
  test.skip(!username || !password, 'Set ADMIN21_USERNAME and ADMIN21_PASSWORD for the isolated synthetic workspace.')

  test('five sections, profile and logout use the coordinator role', async ({ page }) => {
    await login(page)
    const sections = [
      ['/app', /Добрый день/],
      ['/app/patients', 'Пациенты'],
      ['/app/routes', 'Маршруты'],
      ['/app/schedule', 'Расписание'],
      ['/app/tasks', 'Задачи'],
      ['/app/profile', 'Мой профиль'],
    ] as const
    for (const [url, heading] of sections) await visit(page, url, heading)
    await expect(page.getByRole('navigation', { name: 'Разделы' }).getByRole('link')).toHaveCount(5)
    await expect(page.getByRole('link', { name: /Настройки|Аналитика|Клиническая база/ })).toHaveCount(0)
    await page.getByRole('button', { name: 'Выйти' }).last().click()
    await expect(page).toHaveURL(/\/$/)
    await expect(page.getByRole('heading', { name: /Довести маршрут пациента/ })).toBeVisible()
    await page.goBack()
    await expect(page.locator('.admin-shell')).toHaveCount(0)
    await page.reload()
    await expect(page.locator('.admin-shell')).toHaveCount(0)
  })

  test('clinical API endpoints are denied and administrative responses omit clinical fields', async ({ page }) => {
    await login(page)
    const list = await page.request.get('/api/admin/patients/?registry=1')
    expect(list.status()).toBe(200)
    const payload = JSON.stringify(await list.json())
    for (const forbidden of ['TEST_ONLY_PRIVATE_CLINICAL_SENTINEL_42', 'evidence_quote', 'clinical_context', 'raw_generation', 'diagnosis_text', 'conclusion_text']) {
      expect(payload.includes(forbidden)).toBe(false)
    }
    for (const url of ['/api/ai/', '/api/ai/catalog/', '/api/ai/knowledge/']) {
      const response = await page.request.get(url)
      expect([403, 404]).toContain(response.status())
    }
  })

  test('workday priority cards filter the actual queue and reset', async ({ page }, testInfo) => {
    test.skip(!['mobile', 'desktop'].includes(testInfo.project.name), 'Priority interactions are checked on narrow and wide layouts.')
    await login(page)
    const cards = page.locator('.admin-priority-card')
    await expect(cards).toHaveCount(3)
    const dashboard = await (await page.request.get('/api/admin/dashboard/')).json() as { summary: { priority_counts: Record<string, number> } }
    for (const [index, level] of ['high', 'medium', 'low'].entries()) {
      await expect(cards.nth(index).locator('b')).toHaveText(String(dashboard.summary.priority_counts[level] || 0))
    }
    const allCount = await page.locator('.admin-queue-row').count()
    await cards.first().click()
    await expect(cards.first()).toHaveAttribute('aria-pressed', 'true')
    expect(await page.locator('.admin-queue-row:not(.high):not(.critical)').count()).toBe(0)
    await cards.first().click()
    await expect(cards.first()).toHaveAttribute('aria-pressed', 'false')
    await expect(page.locator('.admin-queue-row')).toHaveCount(allCount)
  })

  test('registry search, sort, filter and pagination use server results', async ({ page }, testInfo) => {
    test.skip(testInfo.project.name !== 'desktop', 'The full registry contract is checked once at desktop width.')
    await login(page)
    await visit(page, '/app/patients', 'Пациенты')
    const registry = page.locator('.admin-patients-registry')
    const firstPageCodes = await registry.locator('tbody tr td:first-child small').allTextContents()
    expect(firstPageCodes.length).toBeGreaterThan(0)
    expect(new Set(firstPageCodes).size).toBe(firstPageCodes.length)
    await registry.getByRole('button', { name: 'Далее' }).click()
    await expect(page).toHaveURL(/page=2/)
    await expect(registry.locator('.admin-pagination b')).toHaveText(/^2 \//)
    await expect(registry.locator('tbody tr').first()).toBeVisible()
    const secondPageCodes = await registry.locator('tbody tr td:first-child small').allTextContents()
    expect(secondPageCodes.some((code) => firstPageCodes.includes(code))).toBe(false)
    await registry.getByLabel('Сортировка').selectOption('deadline')
    await expect(page).toHaveURL(/sort=deadline/)
    await registry.getByLabel('Приоритет', {exact:true}).selectOption('high')
    await expect(page).toHaveURL(/priority=high/)
    const filtered = await (await page.request.get('/api/admin/patients/?page=1&page_size=10&sort=deadline&priority=high')).json() as { results: Array<{ code: string; operational: { priority: { category: string } } }> }
    expect(filtered.results.length).toBeGreaterThan(0)
    expect(filtered.results.every((row) => row.operational.priority.category === 'high')).toBe(true)
    await expect.poll(() => registry.locator('tbody tr td:first-child small').allTextContents()).toEqual(filtered.results.map((row) => row.code))
    await registry.getByLabel('Приоритет', {exact:true}).selectOption('all')
    await registry.getByPlaceholder('Поиск по ФИО или коду').fill('P001')
    await expect(page).toHaveURL(/search=P001/)
    await expect(registry.locator('tbody tr')).toHaveCount(1)
    await expect(registry.locator('tbody tr')).toContainText('P001')
    await registry.getByRole('button', { name: 'Сбросить' }).click()
    await expect(page).not.toHaveURL(/search=|priority=|sort=|page=/)
    await expect(registry.locator('tbody tr')).toHaveCount(10)
  })

  test('returning from patient card restores registry filters, page and scroll', async ({ page }, testInfo) => {
    test.skip(testInfo.project.name !== 'mobile', 'Mobile registry provides enough scroll to check restoration.')
    await login(page)
    await visit(page, '/app/patients', 'Пациенты')
    const registry = page.locator('.admin-patients-registry')
    await registry.getByRole('button', {name:'Фильтры'}).click()
    await registry.getByLabel('Статус маршрута').selectOption('active')
    await registry.getByLabel('Сортировка').selectOption('deadline')
    await registry.getByRole('button', { name: 'Далее' }).click()
    await expect(page).toHaveURL(/page=2/)
    await expect(registry.locator('.admin-pagination b')).toHaveText(/^2 \//)
    const link = registry.getByRole('link', { name: 'Открыть' }).last()
    await expect(link).toBeVisible()
    await link.scrollIntoViewIfNeeded()
    const beforeMetrics = await page.evaluate(() => ({ scrollY: window.scrollY, scrollHeight: document.documentElement.scrollHeight, viewport: window.innerHeight, rows: document.querySelectorAll('.admin-patients-registry tbody tr').length, state: history.state?.usr }))
    const before = beforeMetrics.scrollY
    expect(before).toBeGreaterThan(0)
    const returnUrl = page.url()
    const box = await link.boundingBox()
    expect(box).toBeTruthy()
    await page.mouse.click(box!.x + box!.width / 2, box!.y + box!.height / 2)
    await expect(page.locator('.admin-patient-header')).toBeVisible()
    await page.getByRole('button', { name: 'Назад к пациентам' }).click()
    await expect(page).toHaveURL(returnUrl)
    await expect(registry.getByRole('button', {name:'Снять фильтр В работе'})).toBeVisible()
    await expect(registry.getByLabel('Сортировка')).toHaveValue('deadline')
    for (let attempt = 0; attempt < 20; attempt++) {
      if (await page.evaluate(() => window.scrollY) >= before - 80) break
      await page.waitForTimeout(200)
    }
    const afterMetrics = await page.evaluate(() => ({ scrollY: window.scrollY, scrollHeight: document.documentElement.scrollHeight, viewport: window.innerHeight, rows: document.querySelectorAll('.admin-patients-registry tbody tr').length, state: history.state?.usr }))
    expect(afterMetrics.scrollY, `scroll restore metrics: ${JSON.stringify({ beforeMetrics, afterMetrics })}`).toBeGreaterThanOrEqual(before - 80)
  })

  test('route and task selection keep the selected patient context', async ({ page }, testInfo) => {
    test.skip(testInfo.project.name !== 'desktop', 'Detailed row selection is checked once at desktop width.')
    await login(page)
    await visit(page, '/app/routes', 'Маршруты')
    const firstRoute = page.locator('.admin-routes-registry tbody tr').first()
    const link = firstRoute.getByRole('link', { name: 'Открыть' })
    const destination = await link.getAttribute('href')
    expect(destination).toMatch(/\/app\/patients\/\d+\?route=\d+/)
    await link.click()
    await expect(page).toHaveURL(new RegExp(destination!.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')))
    await expect(page.locator('.admin-patient-header')).toBeVisible()
    await visit(page, '/app/tasks', 'Задачи')
    const tasks = page.locator('.admin-task-row')
    expect(await tasks.count()).toBeGreaterThan(1)
    const selectedCode = (await tasks.nth(1).innerText()).match(/P\d{3}/)?.[0]
    expect(selectedCode).toBeTruthy()
    await tasks.nth(1).click()
    await expect(page.locator('.admin-tasks-grid aside')).toContainText(selectedCode!)
  })

  test('contact dialog closes with Escape and returns keyboard focus', async ({ page }, testInfo) => {
    test.skip(testInfo.project.name !== 'desktop', 'Dialog keyboard behaviour is checked once.')
    await login(page)
    const routes = await (await page.request.get('/api/admin/routes/')).json() as Array<{ id: number; patient_id: number; status: string }>
    const route = routes.find((row) => row.status === 'active')
    expect(route).toBeTruthy()
    await page.goto(`/app/patients/${route!.patient_id}?route=${route!.id}`)
    const trigger = page.getByRole('button', { name: 'Связаться с пациентом' })
    await expect(trigger).toBeVisible()
    await trigger.focus()
    await trigger.press('Enter')
    const dialog = page.getByRole('dialog', { name: 'Результат контакта' })
    await expect(dialog).toBeVisible()
    await dialog.getByLabel('Результат разговора').focus()
    await page.keyboard.press('Escape')
    await expect(dialog).toHaveCount(0)
    await expect(trigger).toBeFocused()
  })

  test('coordinator DOM, storage, network and console contain no clinical payload', async ({ page }, testInfo) => {
    test.skip(testInfo.project.name !== 'desktop', 'The browser data boundary is checked once.')
    const unsafe: string[] = []
    const errors: string[] = []
    page.on('console', (message) => { if (message.type() === 'error') errors.push(message.type()) })
    page.on('pageerror', () => errors.push('pageerror'))
    page.on('response', (response) => {
      if (!response.url().includes('/api/admin/')) return
      void response.text().then((body) => {
        if (/TEST_ONLY_PRIVATE_CLINICAL_SENTINEL_42|evidence_quote|clinical_context|raw_generation|conclusion_text/i.test(body)) unsafe.push('admin response')
      }).catch(() => undefined)
    })
    await login(page)
    for (const [url, heading] of [
      ['/app', /Добрый день/], ['/app/patients', 'Пациенты'], ['/app/routes', 'Маршруты'],
      ['/app/schedule', 'Расписание'], ['/app/tasks', 'Задачи'],
    ] as const) {
      await visit(page, url, heading)
      const browserData = await page.evaluate(async () => ({
        html: document.documentElement.outerHTML,
        local: Object.entries(localStorage).flat().join(' '),
        session: Object.entries(sessionStorage).flat().join(' '),
        cache: 'caches' in window ? (await caches.keys()).join(' ') : '',
      }))
      expect(/TEST_ONLY_PRIVATE_CLINICAL_SENTINEL_42|evidence_quote|clinical_context|raw_generation|conclusion_text/i.test(Object.values(browserData).join(' '))).toBe(false)
    }
    await page.waitForLoadState('networkidle')
    expect(unsafe).toHaveLength(0)
    expect(errors).toHaveLength(0)
  })

  test('capture twelve real coordinator screens and states', async ({ page }, testInfo) => {
    test.skip(!screenshots || !['desktop', 'mobile'].includes(testInfo.project.name), 'Explicit desktop/mobile release screenshots only.')
    const project = testInfo.project.name
    await login(page)

    await visit(page, '/app', /Добрый день/)
    await shot(page, project, '01-workday')
    await visit(page, '/app/patients', 'Пациенты')
    await shot(page, project, '02-patients')
    await page.getByPlaceholder('Поиск по ФИО или коду').fill('P001')
    await expect(page.locator('.admin-registry tbody tr').first()).toBeVisible()
    await page.locator('.admin-registry tbody tr').first().getByRole('link', { name: 'Открыть' }).click()
    await expect(page.locator('.admin-patient-header h1')).toBeVisible()
    const patientUrl = page.url()
    await shot(page, project, '03-patient-card')

    await visit(page, '/app/routes', 'Маршруты')
    await shot(page, project, '04-routes')
    await page.goto(patientUrl)
    await expect(page.locator('.admin-timeline')).toBeVisible()
    await shot(page, project, '05-route-detail')

    await visit(page, '/app/schedule', 'Расписание')
    await shot(page, project, '06-schedule')

    const routeResponse = await page.request.get('/api/admin/routes/')
    expect(routeResponse.status()).toBe(200)
    const routes = await routeResponse.json() as Array<{ id: number; patient_id: number; status: string; next_step?: { id: number; status?: string } | null }>
    const bookable = routes.find((route) => route.status === 'active' && route.next_step)
    expect(bookable, 'Synthetic workspace must contain an active route with a next step').toBeTruthy()
    await page.goto(`/app/patients/${bookable!.patient_id}?route=${bookable!.id}`)
    await expect(page.getByRole('button', { name: 'Подобрать время' }).first()).toBeVisible()
    await page.getByRole('button', { name: 'Подобрать время' }).first().click()
    await expect(page.getByRole('dialog', { name: 'Подбор времени' })).toBeVisible()
    await shot(page, project, '07-booking')
    await page.getByRole('dialog', { name: 'Подбор времени' }).getByRole('button', { name: 'Закрыть' }).click()

    await visit(page, '/app/tasks', 'Задачи')
    await shot(page, project, '08-tasks')
    await page.goto(`/app/patients/${bookable!.patient_id}?route=${bookable!.id}`)
    await page.getByRole('button', { name: 'Связаться с пациентом' }).click()
    const contact = page.getByRole('dialog', { name: 'Результат контакта' })
    await expect(contact.getByLabel('Личность подтверждена')).toHaveCount(0)
    await expect(contact.getByRole('heading', { name: 'Организационный шаблон звонка' })).toBeVisible()
    await shot(page, project, '09-call-assistant')
    await contact.getByRole('button', { name: 'Перезвонить', exact:true }).click()
    await expect(contact.getByLabel('Когда перезвонить')).toBeVisible()
    await shot(page, project, '10-contact-result')
    await contact.getByRole('button', { name: 'Закрыть' }).click()

    await visit(page, '/app/patients/new', 'Регистрация пациента')
    await shot(page, project, '11-registration')
    await visit(page, '/app/profile', 'Мой профиль')
    await shot(page, project, '12-profile')
  })

  test('callback, medical escalation and a clinically allowed booking persist', async ({ page }, testInfo) => {
    test.skip(!mutations || testInfo.project.name !== 'desktop', 'Run after screenshots on the isolated synthetic workspace only.')
    await login(page)
    const response = await page.request.get('/api/admin/routes/')
    expect(response.status()).toBe(200)
    const routes = await response.json() as Array<{ id: number; patient_id: number; status: string; next_step?: { id: number; status?: string } | null }>
    let selected: { route: (typeof routes)[number]; slotId: number } | null = null
    for (const route of routes) {
      if (route.status !== 'active' || !route.next_step || route.next_step.status === 'scheduled') continue
      const slotsResponse = await page.request.get(`/api/admin/schedule/?step=${route.next_step.id}&available=1`)
      if (slotsResponse.status() !== 200) continue
      const slots = await slotsResponse.json() as Array<{ id: number }>
      if (slots.length) { selected = { route, slotId: slots[0].id }; break }
    }
    expect(selected, 'No synthetic active route offers a clinically allowed free slot').toBeTruthy()
    const { route, slotId } = selected!
    await page.goto(`/app/patients/${route.patient_id}?route=${route.id}`)
    await expect(page.locator('.admin-patient-header')).toBeVisible()

    await page.getByRole('button', { name: 'Связаться с пациентом' }).click()
    let dialog = page.getByRole('dialog', { name: 'Результат контакта' })
    await expect(dialog.getByLabel('Личность подтверждена')).toHaveCount(0)
    await dialog.getByRole('button', { name: 'Перезвонить', exact:true }).click()
    const callbackAt = new Date(Date.now() + 30 * 24 * 60 * 60 * 1000).toISOString().slice(0, 16)
    await dialog.getByLabel('Когда перезвонить').fill(callbackAt)
    await dialog.getByRole('button', { name: 'Сохранить результат' }).click()
    await expect(dialog).toHaveCount(0)
    let detail = await (await page.request.get(`/api/admin/routes/${route.id}/`)).json() as { contacts: Array<{ outcome: string }>; tasks: Array<{ kind: string; status: string }>; steps: Array<{ appointments: Array<{ slot: { id: number } }> }> }
    expect(detail.contacts.some((contact) => contact.outcome === 'callback')).toBe(true)
    expect(detail.tasks.some((task) => task.kind === 'callback' && task.status === 'open')).toBe(true)

    await page.getByRole('button', { name: 'Связаться с пациентом' }).click()
    dialog = page.getByRole('dialog', { name: 'Результат контакта' })
    await expect(dialog.getByLabel('Личность подтверждена')).toHaveCount(0)
    await dialog.getByRole('button', { name: 'Вопрос врачу', exact:true }).click()
    await dialog.getByRole('button', { name: 'Сохранить результат' }).click()
    await expect(dialog).toHaveCount(0)
    detail = await (await page.request.get(`/api/admin/routes/${route.id}/`)).json()
    expect(detail.contacts.some((contact) => contact.outcome === 'needs_doctor')).toBe(true)

    await page.getByRole('button', { name: 'Подобрать время' }).first().click()
    const booking = page.getByRole('dialog', { name: 'Подбор времени' })
    await expect(booking.locator('.admin-slot-list button').first()).toBeVisible()
    await booking.locator('.admin-slot-list button').first().click()
    await expect(booking.getByRole('button', { name: 'Подтвердить запись' })).toBeEnabled()
    await booking.getByRole('button', { name: 'Подтвердить запись' }).click()
    await expect(booking).toHaveCount(0)
    detail = await (await page.request.get(`/api/admin/routes/${route.id}/`)).json()
    expect(detail.steps.some((step) => step.appointments.some((appointment) => appointment.slot.id === slotId))).toBe(true)
  })

  test('synthetic registration validates input, rejects duplicates and creates no route', async ({ page }, testInfo) => {
    test.skip(!registration || testInfo.project.name !== 'desktop', 'Run once on an isolated synthetic workspace only.')
    await login(page)
    await visit(page, '/app/patients/new', 'Регистрация пациента')
    const csrf = (await page.context().cookies()).find((cookie) => cookie.name === 'csrftoken')?.value
    expect(Boolean(csrf)).toBe(true)
    const headers = { 'X-CSRFToken': csrf! }
    const invalid = await page.request.post('/api/patients/', { data: { full_name: 'X', birth_date: '1990-01-01' }, headers })
    expect(invalid.status()).toBe(400)
    const name = `Тестовая Пациентка Автоматизация ${Date.now()}`
    await page.getByLabel('ФИО пациента').fill(name)
    await page.getByLabel('Дата рождения').fill('1990-01-01')
    await page.getByRole('button', { name: 'Сохранить', exact: true }).click()
    await expect(page.locator('.admin-patient-header h1')).toHaveText(name)
    const id = Number(new URL(page.url()).pathname.split('/').pop())
    expect(id).toBeGreaterThan(0)
    const detail = await (await page.request.get(`/api/admin/patients/${id}/`)).json() as { full_name: string; routes: unknown[] }
    expect(detail.full_name).toBe(name)
    expect(detail.routes).toHaveLength(0)
    const duplicate = await page.request.post('/api/patients/', { data: { full_name: name, birth_date: '1990-01-01' }, headers })
    expect(duplicate.status()).toBe(409)
    const search = await (await page.request.get(`/api/admin/patients/?search=${encodeURIComponent(name)}`)).json() as { count: number }
    expect(search.count).toBe(1)
  })
})
