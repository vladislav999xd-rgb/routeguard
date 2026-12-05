import { expect, test } from '@playwright/test'

test('authorized synthetic AI workflow uses explicit actions and reviewed drafts', async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== 'desktop', 'The mocked authorized workflow runs once.')
  const writes: string[] = []
  const source = 'Повторный приём через 14 дней. Экстренных состояний нет.'
  const assistant = { scenario: 'Повторная запись', goal: 'Помочь записаться', opening: 'Здравствуйте.', questions: ['Удобно говорить?'], offer: 'Предложить время', closing: 'До свидания.', disclaimer: 'Организационный сценарий', source: 'template', review_required: false, next_task: null }
  const assignment = { id: 'a1', title: 'Повторный приём', kind: 'follow_up', service_id: 1, quote: 'Повторный приём через 14 дней.', due_date: '2026-12-18', date_quote: 'через 14 дней', depends_on: [], dependency_quote: null, condition: null }
  const route = { id: 1, patient_id: 1, patient_code: 'P001', patient_name: 'Тестовый Пациент', study_id: 1, study_type: 'Демонстрация', study_date: '2026-12-04', status: 'active', status_label: 'В работе', due_date: '2026-12-18', assignee: null, assignee_name: null, next_step: null, priority: {level: 'low', label:'Планово', score:0, reason:'Плановый срок'}, steps: [], tasks: [], events: [], comments: [], contacts: [], conclusion: source, call_assistant: assistant }
  await page.route('**/api/**', async (request) => {
    const path = new URL(request.request().url()).pathname
    if (request.request().method() === 'POST') writes.push(path)
    let data: unknown = {}
    if (path === '/api/session/') data = { authenticated: true, user: {username:'demo',name:'Демонстратор'}, role:'admin', workspace:{id:'demo',kind:'demo',name:'Выставка',demo_date:'2026-12-04',expires_at:null} }
    else if (path === '/api/patients/1/') data = {id:1,code:'P001',full_name:'Тестовый Пациент',birth_date:'1990-01-01',current_route:route,routes:[route]}
    else if (path === '/api/routes/1/') data = route
    else if (path === '/api/ai/route/1/deadlines/') data = {results:[]}
    else if (path === '/api/ai/catalog/') data = {results:[{id:'with_dates',title:'Диагноз и назначения со сроками',source},{id:'without_dates',title:'Назначение без срока',source:'Повторный приём.'}]}
    else if (path === '/api/employees/' || path === '/api/route-plans/') data = []
    else if (path === '/api/ai/') {
      if (request.request().method() === 'POST') expect(request.request().postDataJSON().extraction_model).toBe('Qwen/server-approved')
      data = {enabled:true,provider:'test',model:'test-only',allowed_models:['test-only','Qwen/server-approved'],controls:{enabled:true,script_model:'',extraction_model:'',request_limit:20},budget:1000,used_tokens:0,reserved_tokens:0,services:[{id:1,name:'Повторный приём'}],connection:{configured:true},history:[]}
    }
    else if (path === '/api/ai/patient/1/study/') { expect(request.request().postDataJSON().case_id).toBe('with_dates'); data = {id:2,conclusion:source} }
    else if (path === '/api/ai/study/2/extract/') data = {id:10,status:'validated',result:{assignments:[assignment],clarifications:[]}}
    else if (path === '/api/ai/study/2/clinical-context/') data = {id:13,status:'validated',result:{emergency:{value:false,quote:'Экстренных состояний нет.'}},clarification_questions:['Уточните диагноз по заключению врача.']}
    else if (path === '/api/ai/generations/10/review/') { expect(request.request().postDataJSON().confirmed).toBe(true); data = {route_id:2,status:'draft'} }
    else if (path === '/api/ai/route/1/script/') data = {id:11,status:'validated',result:{...assistant,source:'provider_draft',opening:'Здравствуйте. Это проверяемый черновик.'}}
    else if (path === '/api/ai/generations/11/approve-script/') { expect(request.request().postDataJSON().confirmed).toBe(true);data = {id:11,status:'validated',reviewed_at:'2026-12-04T10:00:00Z',reviewed_by:'Демонстратор',result:{...assistant,source:'provider_draft',opening:'Здравствуйте. Это проверяемый черновик.'}} }
    else if (path === '/api/ai/probe/') { expect(request.request().postDataJSON().expenses_approved).toBe(true);data = {id:12,status:'validated',result:{ok:true}} }
    await request.fulfill({ json: data })
  })
  await page.goto('/app/settings')
  await expect(page.getByRole('heading', {name:'Искусственный интеллект'})).toBeVisible()
  expect(writes).toEqual([])
  await expect(page.getByRole('button',{name:'Проверить реальное подключение'})).toBeDisabled()
  await page.getByLabel('Разрешаю расход API на диагностический запрос в пределах бюджета').check()
  await page.getByRole('button',{name:'Проверить реальное подключение'}).click()
  await expect(page.getByText('Фактическая проверка модели: ИИ подключён')).toBeVisible()
  expect(writes).toEqual(['/api/ai/probe/'])
  await page.goto('/app/patients/1')
  await expect(page.getByRole('heading', {name:'Маршрут из синтетического заключения'})).toBeVisible()
  expect(writes).toEqual(['/api/ai/probe/'])
  await page.getByRole('button', {name:'Подготовить черновик ИИ',exact:true}).click()
  await expect(page.getByText('Здравствуйте. Это проверяемый черновик.')).toBeVisible()
  await expect(page.getByRole('button',{name:'Подтвердить сценарий звонка'})).toBeDisabled()
  await page.getByLabel('Я проверил организационный сценарий звонка').check()
  await page.getByRole('button',{name:'Подтвердить сценарий звонка'}).click()
  await expect(page.getByText('Сценарий подтверждён сотрудником')).toBeVisible()
  await page.getByRole('button', {name:'Подготовить синтетическое заключение'}).click()
  const analysis = page.getByTestId('ai-study-workflow')
  await analysis.getByRole('button',{name:'Извлечь назначения'}).click()
  await expect(analysis.getByRole('button',{name:'Создать проверенный черновик маршрута'})).toBeDisabled()
  await analysis.getByLabel('Я проверил назначения, цитаты, сроки и зависимости').check()
  await expect(analysis.getByRole('button',{name:'Создать проверенный черновик маршрута'})).toBeDisabled()
  await analysis.getByRole('button',{name:'Извлечь диагнозы и клинический контекст'}).click()
  await expect(analysis.getByText('Уточните диагноз по заключению врача.')).toBeVisible()
  await analysis.getByRole('button',{name:'Создать проверенный черновик маршрута'}).click()
  await expect(analysis.getByRole('link',{name:'Открыть черновик маршрута'})).toHaveAttribute('href','/app/routes/2')
  expect(writes).toEqual(['/api/ai/probe/','/api/ai/route/1/script/','/api/ai/generations/11/approve-script/','/api/ai/patient/1/study/','/api/ai/study/2/extract/','/api/ai/study/2/clinical-context/','/api/ai/generations/10/review/'])
  await page.goto('/app/routes/1')
  await expect(page.getByRole('button',{name:'Подготовить черновик ИИ',exact:true})).toBeVisible()
  await page.goto('/app/settings')
  await page.getByLabel('Модель анализа заключений и проверки подключения').selectOption('Qwen/server-approved')
  await page.getByRole('button',{name:'Сохранить настройки ИИ'}).click()
  await expect(page.getByText('Настройки сохранены')).toBeVisible()
  expect(writes.at(-1)).toBe('/api/ai/')
})
