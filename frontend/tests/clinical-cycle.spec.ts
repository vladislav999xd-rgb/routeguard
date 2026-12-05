import { expect, test } from '@playwright/test'

test('synthetic no-deadline route requires explicit simulated medical review', async ({page},info)=>{
  test.skip(info.project.name !== 'desktop','Run the mocked clinical cycle once; responsive layout is covered separately.')
  const source='СИНТЕТИЧЕСКИЙ ПРИМЕР. Экстренных состояний нет. Повторный приём.'
  const item={id:'follow-up',title:'Повторный приём',kind:'follow_up',service_id:1,quote:'Повторный приём.',due_date:null,date_quote:null,depends_on:[],dependency_quote:null,condition:null}
  const proposal={id:20,assignment_id:'follow-up',reviewer:null,result:{deadline_source:'clinical_guideline',earliest_date:'2026-12-09',latest_date:'2026-12-11',evidence_quote:'СИНТЕТИЧЕСКОЕ ТЕСТОВОЕ ПРАВИЛО: 5–7 дней. Не официальная КР.',source_url:null,guideline_id:'SYNTHETIC-TEST-ONLY',guideline_version:'test',guideline_section:'Тестовая фикстура',missing_information:[],approval_status:'awaiting_medical_review',applicability_status:'applicable'}}
  const writes:string[]=[]
  await page.route('**/api/**',async route=>{
    const path=new URL(route.request().url()).pathname
    if(route.request().method()==='POST')writes.push(path)
    let data:unknown={}
    if(path==='/api/session/')data={authenticated:true,user:{username:'demo',name:'Демонстратор'},role:'admin',workspace:{id:'demo',kind:'demo',name:'Выставка',demo_date:'2026-12-04',expires_at:null}}
    else if(path==='/api/patients/1/')data={id:1,code:'P001',full_name:'Синтетический Пациент',birth_date:'1990-01-01',current_route:null,routes:[]}
    else if(path==='/api/route-plans/' || path==='/api/employees/')data=[]
    else if(path==='/api/ai/')data={services:[{id:1,name:'Повторный приём'}]}
    else if(path==='/api/ai/catalog/')data={results:[{id:'with_dates',title:'Со сроками',source},{id:'without_dates',title:'Назначение без срока',source}]}
    else if(path==='/api/ai/patient/1/study/'){expect(route.request().postDataJSON().case_id).toBe('without_dates');data={id:2,conclusion:source}}
    else if(path==='/api/ai/study/2/extract/')data={id:10,status:'validated',result:{assignments:[item],warnings:['follow-up: missing_deadline'],clarifications:[]}}
    else if(path==='/api/ai/study/2/clinical-context/')data={id:11,status:'validated',result:{emergency:{value:false,quote:'Экстренных состояний нет.'}}}
    else if(path==='/api/ai/generations/10/deadlines/')data={results:[proposal]}
    else if(path==='/api/ai/deadlines/20/approve/'){
      expect(route.request().postDataJSON()).toEqual({selected_date:'2026-12-10',simulation:true})
      data={...proposal,reviewer:'Демонстратор',result:{...proposal.result,approval_status:'simulated_medical_approval'}}
    }else if(path==='/api/ai/generations/10/review/'){
      expect(route.request().postDataJSON()).toEqual({assignments:[item],confirmed:true})
      data={route_id:2,status:'draft'}
    }
    await route.fulfill({json:data})
  })
  await page.goto('/app/patients/1')
  const workflow=page.getByTestId('ai-study-workflow')
  await workflow.getByLabel('Учебное заключение').selectOption('without_dates')
  await workflow.getByRole('button',{name:'Подготовить синтетическое заключение'}).click()
  await workflow.getByRole('button',{name:'Извлечь назначения',exact:true}).click()
  await workflow.getByRole('button',{name:'Извлечь диагнозы и клинический контекст'}).click()
  const create=workflow.getByRole('button',{name:'Создать проверенный черновик маршрута'})
  await workflow.getByLabel('Я проверил назначения, цитаты, сроки и зависимости').check()
  await expect(create).toBeDisabled()
  await workflow.getByRole('button',{name:'Проверить источники сроков'}).click()
  await workflow.getByText('Посмотреть основание').click()
  await expect(workflow.getByText(/СИНТЕТИЧЕСКОЕ ТЕСТОВОЕ ПРАВИЛО/)).toBeVisible()
  await workflow.getByLabel('Дата, выбранная медицинским специалистом').fill('2026-12-10')
  await workflow.getByLabel('Учебная имитация подтверждения на синтетических данных').check()
  await workflow.getByRole('button',{name:'Имитировать подтверждение'}).click()
  await expect(workflow.getByText('Учебная имитация подтверждения',{exact:true})).toBeVisible()
  await expect(create).toBeEnabled()
  await create.click()
  await expect(workflow.getByRole('link',{name:'Открыть черновик маршрута'})).toHaveAttribute('href','/app/routes/2')
  expect(writes).toHaveLength(6)
})
