import { expect, test } from '@playwright/test'

const user = process.env.ADMIN21_USERNAME
const password = process.env.ADMIN21_PASSWORD

test.describe('Desktop controls and call booking', () => {
  test.skip(!user || !password, 'Requires an isolated synthetic workspace.')
  test.beforeEach(async ({ page }) => {
    await page.goto('/app')
    await page.getByLabel('Логин').fill(user!)
    await page.getByLabel('Пароль').fill(password!)
    await page.getByRole('button', { name: 'Войти', exact: true }).click()
    await expect(page.locator('.admin-shell')).toBeVisible()
  })

  test('priority totals, filter chips and calendar navigation', async ({page}) => {
    await page.goto('/app/patients')
    const cards = page.locator('.desk-stats button')
    await expect(cards.first().locator('b')).toHaveText(/\d+/)
    const totals = (await cards.locator('b').allTextContents()).map(Number)
    expect(totals.slice(1).reduce((a,b)=>a+b,0)).toEqual(totals[0])
    await cards.last().click()
    await expect(page).toHaveURL(/priority=none/)
    await page.locator('.desk-chips button').first().click()
    await expect(page).not.toHaveURL(/priority=/)
    await page.keyboard.press('/')
    await expect(page.getByPlaceholder('Поиск по ФИО или коду')).toBeFocused()
    await page.goto('/app/schedule')
    const date=page.locator('.desk-date')
    const initial=await date.innerText()
    await date.click()
    await page.locator('.desk-month button').last().click()
    await expect(date).not.toHaveText(initial)
    await page.getByRole('button',{name:'Сегодня',exact:true}).click()
    await expect(date).toHaveText(initial)
    await date.click()
    await page.keyboard.press('Escape')
    await expect(date).toBeFocused()
  })

  test('booking during a call requires consent and persists one contact and one appointment', async ({page},testInfo) => {
    test.skip(process.env.ADMIN21_MUTATIONS !== '1' || testInfo.project.name !== 'desktop', 'Isolated mutation only.')
    const routes = await (await page.request.get('/api/admin/routes/')).json()
    let route
    for (const row of routes) {
      if (row.status !== 'active') continue
      const detail=await (await page.request.get('/api/admin/routes/'+row.id+'/')).json()
      if (!detail.call_booking_step_id || !detail.contact?.allowed) continue
      const times=await (await page.request.get('/api/admin/schedule/?step='+detail.call_booking_step_id+'&available=1')).json()
      if (times.length) {route=detail;break}
    }
    expect(route).toBeTruthy()
    await page.goto('/app/patients/'+route.patient_id+'?route='+route.id)
    await page.getByRole('button',{name:'Связаться с пациентом'}).click()
    const dialog = page.getByRole('dialog',{name:'Результат контакта'})
    await expect(dialog.getByText('Личность подтверждена')).toHaveCount(0)
    await dialog.getByRole('button',{name:'Другое время'}).click()
    await dialog.locator('.call-slots button').first().click()
    await expect(dialog.locator('.call-quote')).toContainText('Вам подойдёт')
    await dialog.getByRole('button',{name:'Вопрос врачу'}).click()
    await expect(dialog.locator('.call-slots')).toHaveCount(0)
    await dialog.getByRole('button',{name:'Хочет записаться'}).click()
    await expect(dialog.getByRole('button',{name:'Выберите время'})).toBeDisabled()
    await dialog.locator('.call-slots button').first().click()
    await dialog.getByRole('button',{name:/Записать на/}).click()
    const submit=dialog.getByRole('button',{name:'Подтвердить запись'})
    await expect(submit).toBeDisabled()
    await dialog.getByLabel('Пациент согласовал дату и время').check()
    await submit.click()
    await expect(dialog).toHaveCount(0)
    const saved=await (await page.request.get('/api/admin/routes/'+route.id+'/')).json()
    expect(saved.contacts).toHaveLength(route.contacts.length+1)
    expect(saved.contacts.some((c:{outcome:string})=>c.outcome==='slot_agreed')).toBe(true)
    const step=saved.steps.find((s:{id:number})=>s.id===route.call_booking_step_id)
    expect(step.appointments.filter((a:{status:string})=>a.status==='scheduled')).toHaveLength(1)
    await expect(page.getByRole('button',{name:'Перейти к записи'})).toBeVisible()
  })
})
