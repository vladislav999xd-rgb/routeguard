import { useEffect, useState } from 'react'
import { api, post, Session } from './api'
import { ClinicalDeadlines, RouteClinicalDeadlines } from './ClinicalDeadlines'

type Generation = { id: number; status: string; result: unknown; clarification_questions?: string[]; model?: string; input_tokens?: number; output_tokens?: number; duration_ms?: number; estimated_cost?: string; reservation_status?: string; error_code?: string; validation_issue?: string | null; reviewed_at?: string | null; reviewer?: string | null; initiator?: string; additional_tokens?: number; returned_model?: string; model_identity_warning?: string | null }
type Script = { goal: string; opening: string; questions: string[]; offer: string; closing: string; source?: string }

export const canUseAi = (session: Session | null) => Boolean(session?.authenticated && session.role === 'admin' && session.workspace?.kind === 'demo')

type Assignment = { id: string; title: string; quote: string; due_date: string | null; date_quote: string | null; condition: string | null; depends_on: string[]; dependency_quote?: string | null; service_id: number | null }
const statusLabel = (status: string) => ({validated:'Анализ завершён · требуется проверка сотрудником',rejected:'Анализ не завершён',pending:'Выполняется анализ',approved:'Подтверждено сотрудником',ready_unverified:'Конфигурация готова; модель ещё не проверена',disabled:'Внешний ИИ выключен',not_configured:'Подключение не настроено',available:'ИИ подключён',unavailable:'Ошибка подключения',missing_key:'На сервере не указан API-ключ',invalid_configuration:'Ошибка конфигурации сервера',invalid_endpoint:'Некорректный адрес провайдера',https_required:'Для провайдера требуется HTTPS',connection_failed:'Ошибка подключения',provider_unavailable:'Ошибка подключения',authentication_failed:'Ошибка подключения',rate_limited:'Превышен лимит',payment_required:'Превышен финансовый лимит',invalid_response:'Ошибка ответа модели',invalid_usage:'Ошибка учёта токенов',invalid_extraction:'Требуется уточнение результата анализа'} as Record<string,string>)[status] ?? 'Требуется проверка администратора'
function GenerationMeta({row}:{row:Generation}) {
  const tokens = (row.input_tokens ?? 0) + (row.output_tokens ?? 0) + (row.additional_tokens ?? 0)
  return <p className="muted">Модель: {row.returned_model || row.model || 'Не указана'} · {row.duration_ms ?? 0} мс · {tokens} токенов · расчётная стоимость {row.estimated_cost ?? '—'} ₽</p>
}
function ClinicalContextView({value}:{value:unknown}) {
  const row = value as Generation
  const facts = (row.result ?? {}) as Record<string,{value:unknown;quote:string}>
  const labels:Record<string,string> = {primary_diagnosis:'Основной диагноз из документа',comorbid_diagnoses:'Сопутствующие диагнозы',icd_codes:'Коды МКБ',age_category:'Возрастная категория',stage:'Стадия',therapy_changes:'Документированные изменения терапии',medical_events:'Медицинские события',assignment_conditions:'Условия назначений',emergency:'Признак экстренного случая'}
  return <details><summary>Документированный клинический контекст и цитаты</summary><p>{statusLabel(row.status)}</p>{Object.entries(facts).map(([key,fact])=><article className="script" key={key}><b>{labels[key] ?? 'Документированный факт'}</b><p>{Array.isArray(fact.value)?fact.value.join(', '):typeof fact.value==='boolean'?(fact.value?'Да':'Нет'):String(fact.value)}</p><blockquote>{fact.quote}</blockquote></article>)}{Object.keys(facts).length===0&&<p className="muted">Подтверждённые клинические сведения не извлечены. Отсутствующие данные не заполняются автоматически.</p>}</details>
}
function ClinicalQuestions({row}:{row:Generation}) {
  return row.clarification_questions?.length ? <div className="notice" role="status"><b>Требуется уточнение</b><ul>{row.clarification_questions.map(question=><li key={question}>{question}</li>)}</ul></div> : null
}
export function AiStudyWorkflow({ patientId }: { patientId: number }) {
  const [study, setStudy] = useState<{ id: number; conclusion: string } | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [catalog, setCatalog] = useState<Array<{id:string;title:string;source:string}>>([])
  const [caseId, setCaseId] = useState('with_dates')
  useEffect(()=>{void api<{results:Array<{id:string;title:string;source:string}>}>('/ai/catalog/').then(data=>setCatalog(data.results ?? [])).catch(reason=>setError((reason as Error).message))},[])
  const create = async () => {
    setBusy(true); setError('')
    try { setStudy(await post(`/ai/patient/${patientId}/study/`,{case_id:caseId})) }
    catch (reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }
  return <section className="panel" data-testid="ai-study-workflow"><h2>Маршрут из синтетического заключения</h2><p className="muted">Выберите неизменяемый учебный пример. Это синтетические данные, а не медицинский документ. Подтверждение создаёт черновик маршрута.</p><label>Учебное заключение<select value={caseId} disabled={busy} onChange={event=>{setCaseId(event.target.value);setStudy(null)}}>{catalog.map(item=><option key={item.id} value={item.id}>{item.title}</option>)}</select></label>{!study && <><details><summary>Посмотреть выбранный пример</summary><p>{catalog.find(item=>item.id===caseId)?.source ?? 'Загрузка каталога…'}</p></details><button className="button secondary" disabled={busy || !catalog.some(item=>item.id===caseId)} onClick={create}>{busy ? 'Подготовка…' : 'Подготовить синтетическое заключение'}</button></>}{error && <p className="form-message error" role="alert">{error}</p>}{study && <AiExtractionAction key={study.id} studyId={study.id} source={study.conclusion} allowReview />}</section>
}
export function AiExtractionAction({ studyId, source, allowReview = false }: { studyId: number; source: string; allowReview?: boolean }) {
  const [generation, setGeneration] = useState<Generation | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [assignments, setAssignments] = useState<Assignment[]>([])
  const [services, setServices] = useState<Array<{id:number;name:string}>>([])
  const [confirmed, setConfirmed] = useState(false)
  const [routeId, setRouteId] = useState<number | null>(null)
  const [approvedDeadlineIds, setApprovedDeadlineIds] = useState<string[]>([])
  const [clinicalContext, setClinicalContext] = useState<unknown>(null)
  useEffect(() => { if (allowReview) void api<{services:Array<{id:number;name:string}>}>('/ai/').then((r) => setServices(r.services ?? [])).catch(() => undefined) }, [allowReview])
  const extract = async (retry = false) => {
    setBusy(true); setError('')
    try { const row = await post<Generation>(`/ai/study/${studyId}/extract/`, retry ? {retry:true,request_key:crypto.randomUUID()} : {}); setGeneration(row); setAssignments((row.result as {assignments?:Assignment[]})?.assignments ?? []); setConfirmed(false);setApprovedDeadlineIds([]) }
    catch (reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }
  const result = generation?.result as { assignments?: Assignment[]; clarifications?: string[]; warnings?: string[]; rejected_assignments?: Array<{id:string;reason:string}> } | undefined
  const clinicalFacts = (clinicalContext as Generation | null)?.result as {emergency?: {value?: boolean;quote?: string}} | undefined
  const clinicalReady = (clinicalContext as Generation | null)?.status === 'validated' && clinicalFacts?.emergency?.value === false
  const extractClinicalContext = async () => {
    setBusy(true);setError('')
    try { setClinicalContext(await post(`/ai/study/${studyId}/clinical-context/`)) }
    catch(reason) {setError((reason as Error).message)} finally {setBusy(false)}
  }
  const review = async () => {
    if (!generation || !confirmed) return
    setBusy(true); setError('')
    try { const r = await post<{route_id:number}>(`/ai/generations/${generation.id}/review/`, { assignments, confirmed }); setRouteId(r.route_id) }
    catch (reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }
  const update = (id: string, patch: Partial<Assignment>) => setAssignments((items) => items.map((item) => item.id === id ? {...item, ...patch} : item))
const reviewPanel = allowReview && generation?.status === 'validated' && <div className="ai-action"><h3>Проверка сотрудником</h3>{assignments.map((item) => <fieldset key={item.id}><legend>{item.title}</legend><blockquote>{item.quote}</blockquote><label>Услуга<select value={item.service_id ?? ''} onChange={(e) => update(item.id, {service_id: e.target.value ? Number(e.target.value) : null})}><option value="">Уточнить услугу</option>{services.map((service) => <option key={service.id} value={service.id}>{service.name}</option>)}</select></label><label>Срок из заключения<input type="date" value={item.due_date ?? ''} disabled={!item.date_quote} onChange={(e) => update(item.id, {due_date: e.target.value || null})} /></label>{!item.date_quote && <small className="muted">Срок отсутствует. Требуется уточнение врача; черновик нельзя подтвердить.</small>}</fieldset>)}<label><input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />Я проверил назначения, цитаты, сроки и зависимости</label><button className="button primary" disabled={busy || !confirmed || !clinicalReady || Boolean(routeId) || Boolean(result?.rejected_assignments?.length) || !assignments.length || assignments.some((i) => (!i.due_date && !approvedDeadlineIds.includes(i.id)) || !i.service_id || i.condition)} onClick={review}>Создать проверенный черновик маршрута</button>{routeId && <a className="button secondary" href={`/app/routes/${routeId}`}>Открыть черновик маршрута</a>}</div>
return <section className="panel"><h2>Разбор синтетического заключения</h2><p className="muted">Извлечённые назначения требуют проверки сотрудником. Каждый пункт сопоставьте с исходной цитатой. Подтверждается полный список назначений.</p><details><summary>Исходное заключение</summary><p>{source}</p></details><button className="button secondary" disabled={busy} onClick={() => void extract()}>{busy ? 'Выполняется анализ…' : 'Извлечь назначения'}</button><button className="button secondary" disabled={busy} onClick={() => void extractClinicalContext()}>Извлечь диагнозы и клинический контекст</button>{generation?.status === 'validated' && !clinicalReady && <p className="notice" role="status">Требуется медицинское подтверждение: плановый характер помощи должен подтверждаться исходной цитатой. Неизвестный или экстренный случай направляется медицинскому специалисту.</p>}{clinicalContext !== null && <><p role="status">{statusLabel((clinicalContext as Generation).status)}</p><GenerationMeta row={clinicalContext as Generation}/><ClinicalContextView value={clinicalContext}/><ClinicalQuestions row={clinicalContext as Generation}/></>}{generation?.status === 'rejected' && <button className="button secondary" disabled={busy} onClick={() => void extract(true)}>Повторить анализ с новым резервом</button>}{error && <p className="form-message error" role="alert">{error}</p>}{generation && <><p role="status">{statusLabel(generation.status)}</p><GenerationMeta row={generation}/></>}{result?.assignments?.map((item) => <article className="script" key={item.id}><h3>{item.title}</h3><blockquote>{item.quote}</blockquote><p><b>Срок:</b> {item.due_date ?? 'Не указан — уточнить у врача'}</p>{item.date_quote && <p className="muted">Основание срока: «{item.date_quote}»</p>}{item.condition && <p>Условие: {item.condition}</p>}<p className="muted">Зависимости: {item.depends_on.length ? item.depends_on.join(', ') : 'Не заданы'}</p>{item.dependency_quote && <blockquote>Основание зависимости: {item.dependency_quote}</blockquote>}</article>)}{Boolean(result?.rejected_assignments?.length) && <div className="notice" role="alert"><b>Модель предложила неподтверждённое назначение</b><p>Оно не принято как достоверное. Проверьте остальные назначения и исходное заключение. До нового анализа черновик маршрута создать нельзя.</p><ul>{result?.rejected_assignments?.map((item) => <li key={item.id}>Предложение {item.id}: {item.reason}</li>)}</ul></div>}{Boolean(result?.warnings?.length) && <div className="notice" role="status"><b>Предупреждения проверки</b><ul>{result?.warnings?.map((warning) => <li key={warning}>{warning}</li>)}</ul></div>}{Boolean(result?.clarifications?.length) && <div className="notice"><b>Требуется уточнение</b><ul>{result?.clarifications?.map((q) => <li key={q}>{q}</li>)}</ul></div>}{generation?.status === 'validated' && <ClinicalDeadlines generationId={generation.id} onApproved={(id) => setApprovedDeadlineIds((ids) => [...new Set([...ids,id])])} />}{reviewPanel}</section>
}

export function AiScriptAction({ routeId }: { routeId: number }) {
  const [generation, setGeneration] = useState<Generation | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [confirmed, setConfirmed] = useState(false)
  const generate = async (retry = false) => {
    setBusy(true); setError('')
    try { setGeneration(await post<Generation>(`/ai/route/${routeId}/script/`, retry ? {retry:true,request_key:crypto.randomUUID()} : {})); setConfirmed(false) }
    catch (reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }
  const script = generation?.result as Script | undefined
  const approve = async () => {
    if (!generation || !confirmed) return
    setBusy(true);setError('')
    try { setGeneration(await post<Generation>(`/ai/generations/${generation.id}/approve-script/`, {confirmed:true})) }
    catch(reason) {setError((reason as Error).message)} finally {setBusy(false)}
  }
  return <div className="ai-action"><button className="button secondary" disabled={busy} onClick={() => void generate()}>{busy ? 'Выполняется анализ…' : generation ? 'Обновить черновик ИИ' : 'Подготовить черновик ИИ'}</button>{generation?.status === 'rejected' && <button className="button secondary" disabled={busy} onClick={() => void generate(true)}>Повторить сценарий с новым резервом</button>}<small className="muted">Только синтетические данные. Перед разговором проверьте текст.</small>{error && <p className="form-message error" role="alert">{error}</p>}{generation && <><p role="status">{statusLabel(generation.error_code || generation.status)}</p><GenerationMeta row={generation}/></>}{script && typeof script.opening === 'string' && <div className="script"><span className="assistant-source provider_draft">{script.source === 'template' ? 'Резервный шаблон' : generation?.reviewed_at ? 'Сценарий подтверждён сотрудником' : 'Черновик ИИ · требуется проверка'}</span><p><b>Цель:</b> {script.goal}</p><p>{script.opening}</p><ul>{script.questions?.map((q) => <li key={q}>{q}</li>)}</ul><p>{script.offer}</p><p>{script.closing}</p>{script.source !== 'template' && !generation?.reviewed_at && <><label><input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} />Я проверил организационный сценарий звонка</label><button className="button secondary" disabled={busy || !confirmed} onClick={() => void approve()}>Подтвердить сценарий звонка</button></>}</div>}{generation?.error_code && <p className="muted">Генерация недоступна. Используйте проверенный шаблон выше.</p>}<RouteClinicalDeadlines routeId={routeId} /></div>
}

type Controls = { enabled:boolean;script_model:string;extraction_model:string;request_limit:number }
function AiControls({controls,models,onSaved}:{controls:Controls;models:string[];onSaved:()=>void}) {
  const [values,setValues] = useState(controls)
  useEffect(() => setValues(controls), [controls.enabled, controls.script_model, controls.extraction_model, controls.request_limit])
  const [busy,setBusy] = useState(false)
  const [message,setMessage] = useState('')
  const save = async () => { setBusy(true);setMessage('');try { await post('/ai/',values);setMessage('Настройки сохранены');onSaved() } catch(reason) {setMessage((reason as Error).message)} finally {setBusy(false)} }
  return <div className="ai-action"><h3>Настройки демонстрации</h3><label><input type="checkbox" checked={values.enabled} onChange={(e)=>setValues({...values,enabled:e.target.checked})}/>Разрешить ИИ в этом пространстве</label>{(['script_model','extraction_model'] as const).map((field)=><label key={field}>{field==='script_model'?'Модель сценариев звонка':'Модель анализа заключений и проверки подключения'}<select value={values[field]} onChange={(e)=>setValues({...values,[field]:e.target.value})}><option value="">Серверная модель по умолчанию</option>{models.map(model=><option key={model} value={model}>{model}</option>)}</select></label>)}<label>Лимит запросов пространства<input type="number" min="0" max="10000" value={values.request_limit} onChange={(e)=>setValues({...values,request_limit:Number(e.target.value)})}/></label><button className="button secondary" disabled={busy} onClick={save}>Сохранить настройки ИИ</button>{message&&<p role="status">{message}</p>}</div>
}
export function AiSettings() {
  const [data, setData] = useState<Record<string, unknown> | null>(null)
  const [error, setError] = useState('')
  const [expensesApproved, setExpensesApproved] = useState(false)
  const [probing, setProbing] = useState(false)
  const [probeResult, setProbeResult] = useState<Generation | null>(null)
  const load = () => api<Record<string, unknown>>('/ai/').then(setData).catch((reason: Error) => setError(reason.message))
  useEffect(() => { void load() }, [])
  const probe = async () => {
    if (!expensesApproved) return
    setProbing(true);setError('')
    try { setProbeResult(await post<Generation>('/ai/probe/', {expenses_approved:true,request_key:crypto.randomUUID()})); await load() }
    catch(reason) {setError((reason as Error).message)} finally {setProbing(false)}
  }
  const history = (data?.history ?? []) as Array<Generation & {created_at:string;model:string;input_tokens:number;output_tokens:number;estimated_cost:string}>
  const connection = data?.connection as Record<string, unknown> | undefined
  const lastProbe = probeResult ?? data?.last_probe as Generation | undefined
const historyPanel = <>{data?.controls ? <AiControls controls={data.controls as Controls} models={(data.allowed_models ?? []) as string[]} onSaved={()=>{void load()}}/> : null}<h3>Подключение</h3><p className="muted">Конфигурация: {connection ? statusLabel(String(connection.status ?? (connection.configured ? 'ready_unverified' : 'not_configured'))) : 'Нет сведений'}</p><p>Фактическая проверка модели: {lastProbe ? lastProbe.status === 'validated' ? 'ИИ подключён' : statusLabel(lastProbe.error_code || lastProbe.status) : 'Ещё не выполнялась'}</p><label><input type="checkbox" checked={expensesApproved} onChange={(event) => setExpensesApproved(event.target.checked)} />Разрешаю расход API на диагностический запрос в пределах бюджета</label><button className="button secondary" disabled={!expensesApproved || probing || data?.enabled !== true} onClick={() => void probe()}>{probing ? 'Проверяем модель…' : 'Проверить реальное подключение'}</button><small className="muted">Проверка отправит короткий синтетический запрос. Расход учитывается в общем и дневном бюджете.</small><h3>Последние генерации</h3>{history.length ? history.map((row) => <div className="script" key={row.id}><b>#{row.id} · {statusLabel(row.error_code || row.status)}</b><GenerationMeta row={row}/>{row.returned_model && row.returned_model !== row.model && <p className="notice" role="status">{row.model_identity_warning} Запрошено: {row.model}; ответ: {row.returned_model}.</p>}<p className="muted">Инициатор: {row.initiator ?? 'Не указан'} · Подтвердил: {row.reviewer ?? 'Не подтверждено'}</p>{row.error_code && row.reservation_status === 'held' && <small className="muted">Резерв ожидает сверки с провайдером.</small>}</div>) : <p className="muted">Генераций пока нет.</p>}</>
  return <section className="panel"><h2>Искусственный интеллект</h2><p className="muted">Модели, ключи и бюджет задаются доверенной конфигурацией сервера. Гостевой доступ к внешним моделям закрыт.</p>{error && <p className="form-message error" role="alert">{error}</p>}{data && <dl className="ai-status">{Object.entries(data).filter(([, value]) => typeof value !== 'object').map(([key, value]) => <div key={key}><dt>{({ enabled: 'Внешний ИИ', provider: 'Провайдер', model: 'Основная модель', fallback_model: 'Резервная модель', configured: 'Подключение настроено', remaining_tokens: 'Остаток токенов', used_tokens: 'Использовано токенов', reserved_tokens: 'Зарезервировано токенов', budget: 'Бюджет токенов', user_limit: 'Лимит пользователя', workspace_limit: 'Лимит пространства' } as Record<string, string>)[key] ?? key}</dt><dd>{typeof value === 'boolean' ? value ? 'Да' : 'Нет' : String(value ?? '—')}</dd></div>)}</dl>}{historyPanel}{history.some(row=>row.validation_issue)&&<details><summary>Подробная диагностика отклонённых ответов</summary>{history.filter(row=>row.validation_issue).map(row=><p key={row.id}>Запрос #{row.id}: {row.validation_issue}</p>)}</details>}<button className="button secondary" onClick={() => { setError(''); void load() }}>Обновить статус</button></section>
}
