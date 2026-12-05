import { expect, test } from '@playwright/test'

test('three saved synthetic results remain readable without Cloud.ru', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  await page.route('https://**', route => route.abort())
  await page.goto('/static/app/exhibition-demo.html')
  await expect(page.getByRole('heading', { name: 'МедМаршрут' })).toBeVisible()
  await expect(page.locator('[data-scenario="exact"]')).toContainText('Консультация эндокринолога')
  await expect(page.locator('[data-scenario="exact"]')).toContainText('2026-12-10')
  await expect(page.locator('[data-scenario="relative"]')).toContainText('2026-12-14')
  await expect(page.locator('[data-scenario="missed"]')).toContainText('Я проверю доступное время')
  await expect(page.locator('[data-scenario="missed"]')).not.toContainText('записаны на')
  expect(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth)).toBe(false)
  expect(errors).toEqual([])
})

test('exhibition conclusions can be selected in the existing authorized interface', async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== 'desktop', 'Selection is checked once; the saved page covers responsive layouts.')
  const exact = 'СИНТЕТИЧЕСКИЙ УЧЕБНЫЙ ПРИМЕР. Консультация эндокринолога 10.12.2026. Общий анализ крови 08.12.2026.'
  const relative = 'СИНТЕТИЧЕСКИЙ УЧЕБНЫЙ ПРИМЕР. Контрольное исследование через 10 дней.'
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url()).pathname
    let data: unknown = {}
    if (url === '/api/session/') data = { authenticated: true, user: { username: 'demo', name: 'Демонстратор' }, role: 'admin', workspace: { id: 'demo', kind: 'demo', name: 'Выставка', demo_date: '2026-12-04', expires_at: null } }
    else if (url === '/api/patients/1/') data = { id: 1, code: 'P001', full_name: 'Синтетический пациент', birth_date: '1990-01-01', current_route: null, routes: [] }
    else if (url === '/api/ai/catalog/') data = { results: [
      { id: 'demo_explicit_dates', title: 'Показ: два назначения с точными датами', source: exact },
      { id: 'with_dates', title: 'Показ: относительный срок', source: relative },
    ] }
    else if (url === '/api/ai/') data = { services: [] }
    else if (url === '/api/route-plans/' || url === '/api/employees/') data = []
    await route.fulfill({ json: data })
  })
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  await page.goto('/app/patients/1')
  const workflow = page.getByTestId('ai-study-workflow')
  await workflow.getByLabel('Учебное заключение').selectOption('demo_explicit_dates')
  await workflow.getByText('Посмотреть выбранный пример').click()
  await expect(workflow.getByText(exact)).toBeVisible()
  await workflow.getByLabel('Учебное заключение').selectOption('with_dates')
  await expect(workflow.getByText(relative)).toBeVisible()
  expect(errors).toEqual([])
})

test('missed visit, callback, history and analytics work on the live local demo', async ({ page }, testInfo) => {
  test.skip(!['mobile', 'desktop'].includes(testInfo.project.name), 'Critical exhibit route runs on narrow and wide layouts.')
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  await page.goto('/')
  await page.getByRole('button', { name: /Открыть демо/ }).first().click()
  await expect(page.getByRole('heading', { name: 'Рабочий день' })).toBeVisible()
  await page.goto('/app/patients')
  await page.getByPlaceholder('ФИО или код пациента').fill('P001')
  await expect(page.getByText('1 пациентов')).toBeVisible()
  await page.getByRole('link', { name: 'Открыть', exact: true }).first().click()
  await expect(page.getByText('Неявка', { exact: true }).first()).toBeVisible()
  await expect(page.getByText('Помощник координатора')).toBeVisible()
  const assistant = page.locator('.detail-side .sticky')
  await assistant.getByLabel('Результат разговора').selectOption('callback')
  const callback = new Date(Date.now() + 24 * 60 * 60 * 1000)
  await assistant.getByLabel('Когда перезвонить').fill(new Date(callback.getTime() - callback.getTimezoneOffset() * 60_000).toISOString().slice(0, 16))
  await assistant.getByLabel('Комментарий').fill('Синтетический повторный звонок для выставки')
  await assistant.getByRole('button', { name: 'Сохранить результат' }).click()
  await expect(assistant.getByRole('status')).toHaveText('Результат сохранён')
  await page.getByText('История действий', { exact: true }).first().click()
  await expect(page.locator('.history').first()).toBeVisible()
  await page.getByText('Контакты', { exact: true }).first().click()
  await expect(page.getByText('Синтетический повторный звонок для выставки')).toBeVisible()
  await page.goto('/app/tasks')
  await expect(page.getByRole('heading', { name: 'Задачи' })).toBeVisible()
  await page.goto('/app/analytics')
  await expect(page.getByRole('heading', { name: 'Аналитика' })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth)).toBe(false)
  expect(errors).toEqual([])
})
