import { expect, test } from '@playwright/test'

test('knowledge sources require explicit expert confirmation and rule drafts preserve evidence', async ({page},testInfo)=>{
  test.skip(testInfo.project.name!=='desktop','Knowledge tool mocked once; layout regressions cover all sizes.')
  const writes:string[]=[]
  const doc={id:1,identifier:'SYNTHETIC-TEST',version:'test-1',title:'СИНТЕТИЧЕСКАЯ ФИКСТУРА, НЕ КР',approval_year:2026,section:'Тестовый раздел',icd_codes:['Z00.0'],current:true,expert_verified:false,source_url:'https://cr.minzdrav.gov.ru/',checksum:'a'.repeat(64),source_text:'СИНТЕТИЧЕСКАЯ ФИКСТУРА. Проверяемый интервал 1–2 месяца после события.',rules:[] as unknown[]}
  await page.route('**/api/**',async request=>{
    const path=new URL(request.request().url()).pathname
    if(request.request().method()==='POST')writes.push(path)
    let data:unknown={}
    if(path==='/api/session/')data={authenticated:true,user:{username:'expert',name:'Учебный эксперт'},role:'admin',workspace:{id:'demo',kind:'demo',name:'Учебная база',demo_date:'2026-12-04',expires_at:null},capabilities:{knowledge:true}}
    else if(path==='/api/ai/')data={enabled:false,provider:'test',model:'',budget:1000,used_tokens:0,reserved_tokens:0,connection:{configured:false},history:[]}
    else if(path==='/api/ai/knowledge/')data={results:[doc]}
    else if(path==='/api/ai/knowledge/terms/')data={results:[]}
    else if(path==='/api/ai/knowledge/documents/1/')data=doc
    else if(path==='/api/ai/knowledge/documents/1/approve/'){
      expect(request.request().postDataJSON().confirmed).toBe(true)
      doc.expert_verified=true;data={...doc}
    }else if(path==='/api/ai/knowledge/documents/1/rules/'){
      const payload=request.request().postDataJSON()
      expect(payload.evidence_quote).toBe('Проверяемый интервал 1–2 месяца после события.')
      expect(payload).not.toHaveProperty('expert_verified')
      data={id:2,...payload,expert_verified:false};doc.rules=[data]
    }
    await request.fulfill({json:data})
  })
  await page.goto('/app/settings')
  await expect(page.getByRole('heading',{name:'База клинических рекомендаций'})).toBeVisible()
  expect(writes).toEqual([])
  await page.getByLabel('Поиск по диагнозу, коду МКБ-10 или тексту').fill('Z00.0')
  await page.getByRole('button',{name:'Найти документы'}).click()
  await page.getByRole('button',{name:/СИНТЕТИЧЕСКАЯ ФИКСТУРА, НЕ КР/}).click()
  await page.getByText('Текст, источник и контрольная сумма',{exact:true}).click()
  await expect(page.getByText(doc.source_text,{exact:true})).toBeVisible()
  await expect(page.getByRole('button',{name:'Утвердить источник',exact:true})).toBeDisabled()
  await page.getByLabel('Я проверил официальный источник, версию и цитаты; действие выполняет медицинский эксперт').check()
  await page.getByRole('button',{name:'Утвердить источник',exact:true}).click()
  await expect(page.getByText('Источник проверен медицинским экспертом',{exact:false})).toBeVisible()
  await page.getByText('Создать черновик правила по цитате',{exact:true}).click()
  await page.getByLabel('Идентификатор правила',{exact:true}).fill('TEST-RULE')
  await page.getByLabel('Точное название назначения',{exact:true}).fill('Контрольная консультация')
  await page.getByLabel('Коды диагноза МКБ-10',{exact:true}).fill('Z00.0')
  await page.getByLabel('Ключ документированного события отсчёта',{exact:true}).fill('event:start')
  await page.getByLabel('Минимальный интервал',{exact:true}).fill('1')
  await page.getByLabel('Максимальный интервал',{exact:true}).fill('2')
  await page.getByRole('combobox',{name:'Единица',exact:true}).selectOption('months')
  await page.getByLabel('Дословная цитата из раздела',{exact:true}).fill('Проверяемый интервал 1–2 месяца после события.')
  await page.getByRole('button',{name:'Сохранить непроверенный черновик правила'}).click()
  await expect(page.getByText('Непроверенный черновик',{exact:true})).toBeVisible()
  expect(writes).toEqual(['/api/ai/knowledge/documents/1/approve/','/api/ai/knowledge/documents/1/rules/'])
})
