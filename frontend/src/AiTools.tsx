import { useEffect, useState } from 'react'
import { api, post, Session } from './api'

type Generation = { id: number; status: string; result: unknown; error_code?: string }
type Script = { goal: string; opening: string; questions: string[]; offer: string; closing: string; source?: string }

export const canUseAi = (session: Session | null) => Boolean(session?.authenticated && session.role === 'admin' && session.workspace?.kind === 'demo')

type Assignment = { id: string; title: string; quote: string; due_date: string | null; date_quote: string | null; condition: string | null; depends_on: string[]; service_id: number | null }
export function AiStudyWorkflow({ patientId }: { patientId: number }) {
  const [study, setStudy] = useState<{ id: number; conclusion: string } | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const create = async () => {
    setBusy(true); setError('')
    try { setStudy(await post(`/ai/patient/${patientId}/study/`)) }
    catch (reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }
  return <section className="panel"><h2>Маршрут из синтетического заключения</h2><p className="muted">Подготовьте демонстрационное заключение, извлеките назначения и проверьте цитаты. Подтверждение создаёт черновик маршрута.</p>{!study && <button className="button secondary" disabled={busy} onClick={create}>{busy ? 'Подготовка…' : 'Подготовить синтетическое заключение'}</button>}{error && <p className="form-message error" role="alert">{error}</p>}{study && <AiExtractionAction studyId={study.id} source={study.conclusion} allowReview />}</section>
}
export function AiExtractionAction({ studyId, source, allowReview = false }: { studyId: number; source: string; allowReview?: boolean }) {
  const [generation, setGeneration] = useState<Generation | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [assignments, setAssignments] = useState<Assignment[]>([])
  const [services, setServices] = useState<Array<{id:number;name:string}>>([])
  const [confirmed, setConfirmed] = useState(false)
  const [routeId, setRouteId] = useState<number | null>(null)
  useEffect(() => { if (allowReview) void api<{services:Array<{id:number;name:string}>}>('/ai/').then((r) => setServices(r.services ?? [])).catch(() => undefined) }, [allowReview])
  const extract = async () => {
    setBusy(true); setError('')
    try { const row = await post<Generation>(`/ai/study/${studyId}/extract/`); setGeneration(row); setAssignments((row.result as {assignments?:Assignment[]})?.assignments ?? []); setConfirmed(false) }
    catch (reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }
  const result = generation?.result as { assignments?: Assignment[]; clarifications?: string[] } | undefined
  const review = async () => {
    if (!generation || !confirmed) return
    setBusy(true); setError('')
    try { const r = await post<{route_id:number}>(`/ai/generations/${generation.id}/review/`, { assignments, confirmed }); setRouteId(r.route_id) }
    catch (reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }
  const update = (id: string, patch: Partial<Assignment>) => setAssignments((items) => items.map((item) => item.id === id ? {...item, ...patch} : item))
  const reviewPanel = allowReview && generation?.status === 'validated' && <div className="ai-action"><h3>Проверка сотрудником</h3>{assignments.map((item) => <fieldset key={item.id}><legend>{item.title}</legend><blockquote>{item.quote}</blockquote><label>Услуга<select value={item.service_id ?? ''} onChange={(e) => update(item.id, {service_id: e.target.value ? Number(e.target.value) : null})}><option value="">Уточнить услугу</option>{services.map((service) => <option key={service.id} value={service.id}>{service.name}</option>)}</select></label><label>Срок из заключения<input type="date" value={item.due_date ?? ''} disabled={!item.date_quote} onChange={(e) => update(item.id, {due_date: e.target.value || null})} /></label>{!item.date_quote && <small className="muted">Срок отсутствует. Требуется уточнение врача; черновик нельзя подтвердить.</small>}</fieldset>)}<label><input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />Я проверил назначения, цитаты, сроки и зависимости</label><button className="button primary" disabled={busy || !confirmed || Boolean(routeId) || !assignments.length || assignments.some((i) => !i.due_date || !i.service_id || i.condition)} onClick={review}>Создать проверенный черновик маршрута</button>{routeId && <a className="button secondary" href={`/app/routes/${routeId}`}>Открыть черновик маршрута</a>}</div>
  return <section className="panel"><h2>Разбор синтетического заключения</h2><p className="muted">Извлечённые назначения требуют проверки сотрудником. Каждый пункт сопоставьте с исходной цитатой.</p><details><summary>Исходное заключение</summary><p>{source}</p></details><button className="button secondary" disabled={busy} onClick={extract}>{busy ? 'Анализ…' : 'Извлечь назначения'}</button>{error && <p className="form-message error" role="alert">{error}</p>}{generation && <p className="muted">{generation.status === 'validated' ? 'Черновик прошёл программную проверку. Требуется проверка сотрудником.' : 'Ответ отклонён. Назначения не добавлены.'}</p>}{result?.assignments?.map((item) => <article className="script" key={item.id}><h3>{item.title}</h3><blockquote>{item.quote}</blockquote><p><b>Срок:</b> {item.due_date ?? 'Не указан — уточнить у врача'}</p>{item.date_quote && <p className="muted">Основание срока: «{item.date_quote}»</p>}{item.condition && <p>Условие: {item.condition}</p>}<p className="muted">Зависимости: {item.depends_on.length ? item.depends_on.join(', ') : 'Не заданы'}</p></article>)}{Boolean(result?.clarifications?.length) && <div className="notice"><b>Уточнить у врача</b><ul>{result?.clarifications?.map((q) => <li key={q}>{q}</li>)}</ul></div>}{reviewPanel}</section>
}

export function AiScriptAction({ routeId }: { routeId: number }) {
  const [generation, setGeneration] = useState<Generation | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const generate = async () => {
    setBusy(true); setError('')
    try { setGeneration(await post<Generation>(`/ai/route/${routeId}/script/`)) }
    catch (reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }
  const script = generation?.result as Script | undefined
  return <div className="ai-action"><button className="button secondary" disabled={busy} onClick={generate}>{busy ? 'Подготовка сценария…' : generation ? 'Обновить черновик ИИ' : 'Подготовить черновик ИИ'}</button><small className="muted">Только синтетические данные. Перед разговором проверьте текст.</small>{error && <p className="form-message error" role="alert">{error}</p>}{script && typeof script.opening === 'string' && <div className="script"><span className="assistant-source provider_draft">{script.source === 'template' ? 'Резервный шаблон' : 'Черновик ИИ · требуется проверка'}</span><p><b>Цель:</b> {script.goal}</p><p>{script.opening}</p><ul>{script.questions?.map((q) => <li key={q}>{q}</li>)}</ul><p>{script.offer}</p><p>{script.closing}</p></div>}{generation?.error_code && <p className="muted">Генерация недоступна. Используйте проверенный шаблон выше.</p>}</div>
}

type Controls = { enabled:boolean;script_model:string;extraction_model:string;request_limit:number }
function AiControls({controls,models,onSaved}:{controls:Controls;models:string[];onSaved:()=>void}) {
  const [values,setValues] = useState(controls)
  const [busy,setBusy] = useState(false)
  const [message,setMessage] = useState('')
  const save = async () => { setBusy(true);setMessage('');try { await post('/ai/',values);setMessage('Настройки сохранены');onSaved() } catch(reason) {setMessage((reason as Error).message)} finally {setBusy(false)} }
  return <div className="ai-action"><h3>Настройки демонстрации</h3><label><input type="checkbox" checked={values.enabled} onChange={(e)=>setValues({...values,enabled:e.target.checked})}/>Разрешить ИИ в этом пространстве</label>{(['script_model','extraction_model'] as const).map((field)=><label key={field}>{field==='script_model'?'Модель сценариев':'Модель извлечения'}<select value={values[field]} onChange={(e)=>setValues({...values,[field]:e.target.value})}><option value="">Серверная модель</option>{models.map(model=><option key={model} value={model}>{model}</option>)}</select></label>)}<label>Лимит запросов пространства<input type="number" min="0" max="10000" value={values.request_limit} onChange={(e)=>setValues({...values,request_limit:Number(e.target.value)})}/></label><button className="button secondary" disabled={busy} onClick={save}>Сохранить настройки ИИ</button>{message&&<p role="status">{message}</p>}</div>
}
export function AiSettings() {
  const [data, setData] = useState<Record<string, unknown> | null>(null)
  const [error, setError] = useState('')
  const load = () => api<Record<string, unknown>>('/ai/').then(setData).catch((reason: Error) => setError(reason.message))
  useEffect(() => { void load() }, [])
  const history = (data?.history ?? []) as Array<Generation & {created_at:string;model:string;input_tokens:number;output_tokens:number;estimated_cost:string}>
  const connection = data?.connection as Record<string, unknown> | undefined
  const historyPanel = <>{data?.controls ? <AiControls controls={data.controls as Controls} models={(data.allowed_models ?? []) as string[]} onSaved={()=>{void load()}}/> : null}<h3>Подключение</h3><p className="muted">{connection ? Object.entries(connection).map(([k,v]) => `${k}: ${String(v)}`).join(' · ') : 'Нет сведений'}</p><h3>Последние генерации</h3>{history.length ? history.map((row) => <div className="script" key={row.id}><b>#{row.id} · {row.status}</b><p>{row.model} · {row.input_tokens + row.output_tokens} токенов · стоимость {row.estimated_cost}</p>{row.error_code && <small className="muted">{row.error_code}</small>}</div>) : <p className="muted">Генераций пока нет.</p>}</>
  return <section className="panel"><h2>Искусственный интеллект</h2><p className="muted">Модели, ключи и бюджет задаются доверенной конфигурацией сервера. Гостевой доступ к внешним моделям закрыт.</p>{error && <p className="form-message error" role="alert">{error}</p>}{data && <dl className="ai-status">{Object.entries(data).filter(([, value]) => typeof value !== 'object').map(([key, value]) => <div key={key}><dt>{({ enabled: 'Внешний ИИ', provider: 'Провайдер', model: 'Основная модель', fallback_model: 'Резервная модель', configured: 'Подключение настроено', remaining_tokens: 'Остаток токенов', used_tokens: 'Использовано токенов', reserved_tokens: 'Зарезервировано токенов', budget: 'Бюджет токенов', user_limit: 'Лимит пользователя', workspace_limit: 'Лимит пространства' } as Record<string, string>)[key] ?? key}</dt><dd>{typeof value === 'boolean' ? value ? 'Да' : 'Нет' : String(value ?? '—')}</dd></div>)}</dl>}{historyPanel}<button className="button secondary" onClick={() => { setError(''); void load() }}>Обновить статус</button></section>
}
