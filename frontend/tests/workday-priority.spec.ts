import { expect, test } from '@playwright/test'

test('workday groups show matching routes, reset, navigate, and refresh after a change', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-12-07T18:59:30Z') })
  const route = (id: number, patientId: number, level: string, score: number) => ({
    id, patient_id: patientId, patient_code: `P${patientId}`, patient_name: `Синтетический пациент ${patientId}`,
    assignee_name: null, status: 'active', status_label: 'В работе', attention_reason: '', attention_label: '',
    due_date: '2026-12-10', priority: { level, score, label: level },
    next_step: { id, title: 'Повторный приём', due_date: '2026-12-10' },
    progress: { completed_required: 0, total_required: 1 }, appointment_status: 'none',
  })
  const routes = [route(11, 1, 'critical', 100), route(12, 1, 'high', 80),
    route(13, 2, 'medium', 50), route(14, 3, 'normal', 20)]
  let actionCompleted = false
  const requested: string[] = []
  await page.route('**/api/**', async (intercepted) => {
    const url = new URL(intercepted.request().url())
    let data: unknown = {}
    if (url.pathname === '/api/session/') data = {
      authenticated: true, user: { username: 'test', name: 'Тестовый сотрудник' }, role: 'front_desk',
      workspace: { id: 'synthetic', kind: 'demo', name: 'Учебное пространство', demo_date: '2026-12-05', expires_at: null },
    }
    else if (url.pathname === '/api/admin/dashboard/') {
      const filter = url.searchParams.get('priority') || 'all'
      requested.push(filter)
      const active = actionCompleted ? routes.filter((item) => item.id !== 11) : routes
      const group = (level: string) => level === 'critical' || level === 'high' ? 'high' : level === 'medium' ? 'medium' : 'low'
      data = { priority_filter: filter, summary: { patients: 3, attention: 0, tasks_due: 0,
        priority_counts: { high: active.filter((item) => group(item.priority.level) === 'high').length,
          medium: active.filter((item) => group(item.priority.level) === 'medium').length,
          low: active.filter((item) => group(item.priority.level) === 'low').length } },
        priority_routes: active.filter((item) => filter === 'all' || group(item.priority.level) === filter).slice(0, 8),
      }
    }
    else if (url.pathname === '/api/admin/tasks/') data = []
    await intercepted.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(data) })
  })

  await page.goto('/app')
  await expect(page.locator('.admin-top-date')).toContainText('7 дек.')
  await page.clock.runFor(60_000)
  await expect(page.locator('.admin-top-date')).toContainText('8 дек.')
  const cards = page.locator('.admin-priority-card')
  const rows = page.locator('.admin-queue-row')
  await expect(cards.locator('b')).toHaveText(['2', '1', '1'])
  await expect(rows).toHaveCount(4)
  for (const [index, expected] of [[0, 2], [1, 1], [2, 1]] as const) {
    await cards.nth(index).click()
    await expect(cards.nth(index)).toHaveAttribute('aria-pressed', 'true')
    await expect(rows).toHaveCount(expected)
    await expect(page.getByText('В этой группе нет маршрутов.')).toHaveCount(0)
    await cards.nth(index).click()
    await expect(cards.nth(index)).toHaveAttribute('aria-pressed', 'false')
    await expect(rows).toHaveCount(4)
  }
  await cards.nth(1).click()
  await expect(rows).toHaveCount(1)
  await rows.first().getByRole('button', { name: 'Открыть' }).click()
  await expect(page).toHaveURL(/\/app\/patients\/2\?route=13$/)

  actionCompleted = true
  await page.goto('/app')
  await expect(cards.locator('b')).toHaveText(['1', '1', '1'])
  await expect(rows).toHaveCount(3)
  await cards.first().click()
  await expect(rows).toHaveCount(1)
  expect(requested).toEqual(expect.arrayContaining(['all', 'high', 'medium', 'low']))
})
