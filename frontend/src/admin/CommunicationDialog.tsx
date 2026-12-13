import { FormEvent, useEffect, useRef, useState } from 'react'
import { CalendarPlus, Clock3, PhoneCall, CalendarCheck, Stethoscope, CircleMinus, History, MessagesSquare, X } from 'lucide-react'
import { api, post } from '../api'

import { CallTimes, slotDate, type CallStep, type CallSlot } from './CallTimes'
import { clinicTime } from './DesktopControls'

type Script = {
  opening?: string
  questions?: string[]
  offer?: string
  closing?: string
  id: number
  status: string
  source: 'provider_draft' | 'template'
  review_required: boolean
  context_hash: string
  stale: boolean
  full_text: string
  model?: string | null
  input_tokens?: number | null
  output_tokens?: number | null
  duration_ms?: number | null
  estimated_cost?: number | null
  error_code?: string | null
  response_code?: string | null
}

type RouteForCall = {
  id: number
  patient_name: string
  patient_code: string
  communication_context_hash?: string | null
  call_booking_step_id?:number|null
  steps:CallStep[]
  contacts:{id:number; outcome:string; outcome_label:string; created_at:string; summary?:string}[]
  contact?:{phone:string|null}|null
  call_assistant: { questions:string[]; full_text: string; guidance?: Record<string, { action: string; summary: string }> } | null
}

const responses = [
  ['reached', 'Контакт установлен', 'Уточните, чем сейчас удобно помочь, и зафиксируйте фактический результат разговора.'],
  ['no_suitable_time', 'Не удалось подобрать время', 'Уточните удобный период. Проверьте доступные слоты в расписании; не обещайте неподтверждённое время.'],
  ['already_booked', 'Пациент уже записался', 'Поблагодарите за информацию. Проверьте запись по надёжному источнику, прежде чем менять маршрут.'],
  ['examined_elsewhere', 'Обследование в другой организации', 'Уточните, есть ли подтверждающие сведения. Передайте вопрос уполномоченному специалисту; не закрывайте этап по словам пациента.'],
  ['callback', 'Просит перезвонить', 'Уточните удобные дату и время и подтвердите договорённость о повторном звонке.'],
  ['refused_visit', 'Отказался от посещения', 'Спокойно зафиксируйте отказ. Не давайте медицинских советов и не отмечайте этап выполненным.'],
  ['reschedule_requested', 'Хочет перенести посещение', 'Уточните удобный период и проверьте доступные слоты. Перенос оформляется отдельным подтверждённым действием.'],
  ['needs_doctor', 'Требуется медицинский специалист', 'Скажите, что передадите вопрос медицинскому специалисту. Не интерпретируйте назначения самостоятельно.'],
  ['other_organisational', 'Другой организационный ответ', 'Уточните только организационный вопрос. Если нужно медицинское решение, передайте его специалисту.'],
  ['no_answer', 'Не дозвонились', 'Зафиксируйте отсутствие ответа. Не считайте это отказом или неявкой.'],
  ['declined', 'Отказ от разговора', 'Уважайте просьбу завершить разговор и зафиксируйте только исход контакта.'],
] as const

const aiResponses = new Set(['no_suitable_time', 'already_booked', 'examined_elsewhere', 'callback', 'refused_visit', 'reschedule_requested', 'needs_doctor', 'other_organisational'])
const spokenContinuations: Record<string, string> = {
  no_suitable_time: 'Понимаю. Подскажите, какое время вам удобнее? Я проверю расписание.',
  already_booked: 'Спасибо, что сообщили. Я проверю сведения о записи и при необходимости свяжусь с вами.',
  examined_elsewhere: 'Спасибо, что сообщили. Я передам эту информацию ответственному специалисту для уточнения дальнейших действий.',
  callback: 'Конечно. Подскажите, когда вам удобно, чтобы мы перезвонили?',
  refused_visit: 'Понимаю. Я зафиксирую ваш ответ. Если появятся медицинские вопросы, их сможет уточнить специалист.',
  reschedule_requested: 'Давайте посмотрим доступные варианты. Новое время я подтвержу только после проверки расписания.',
  needs_doctor: 'Я передам ваш вопрос медицинскому специалисту. Он сможет уточнить дальнейшие действия.',
  other_organisational: 'Я уточню организационную информацию и сообщу вам проверенный ответ.',
  declined: 'Понимаю. Завершаю разговор. Спасибо.',
}

export default function CommunicationDialog({ route, close, onSaved, aiAvailable }: { route: RouteForCall; close: () => void; onSaved: () => void; aiAvailable: boolean }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const step = route.steps.find(s=>s.id===route.call_booking_step_id)
  const [slot,setSlot] = useState<CallSlot|null>(null)
  const [confirming,setConfirming] = useState(false)
  const [consent,setConsent] = useState(false)
  const [reload,setReload] = useState(0)
  const [taskCreated,setTaskCreated] = useState(false)
  const [answer,setAnswer] = useState('')
  const [copied,setCopied] = useState(false)
  const [expandedReview,setExpandedReview] = useState(false)
  const responseCode = answer || 'reached'
  const [callbackAt, setCallbackAt] = useState('')
  const [script, setScript] = useState<Script | null>(null)
  const [loadingSaved, setLoadingSaved] = useState(false)
  const [reviewed, setReviewed] = useState(false)
  const [busy, setBusy] = useState(false)
  const busyRef = useRef(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [invalid, setInvalid] = useState(false)
  const [idempotencyKey] = useState(() => crypto.randomUUID())
  const canGenerate = responseCode === 'reached' || aiResponses.has(responseCode)
  const scriptUrl = `/admin/routes/${route.id}/communication-script/?response_code=${responseCode === 'reached' ? '' : responseCode}`
  useEffect(() => { busyRef.current = busy }, [busy])

  useEffect(() => {
    const element = dialog.current!
    const trigger = document.activeElement as HTMLElement | null
    element.showModal()
    return () => { element.close(); trigger?.focus() }
  }, [])

  useEffect(() => {
    if (!canGenerate || !aiAvailable) {
      setScript(null)
      setLoadingSaved(false)
      return
    }
    const controller = new AbortController()
    setLoadingSaved(true)
    api<Script>(scriptUrl, { signal: controller.signal }).then((saved) => {
      if (controller.signal.aborted) return
      const savedCode = saved.response_code || 'reached'
      if (!Number.isInteger(saved.id) || savedCode !== responseCode) return
      if (saved.stale) {
        setNotice('Ранее сохранённый сценарий устарел. Используйте актуальный организационный шаблон.')
        return
      }
      setScript(saved)
      setReviewed(false)
      setCopied(false)
      setNotice(saved.source === 'provider_draft'
        ? 'Показан ранее сохранённый результат ИИ. Проверьте текст перед использованием.'
        : 'Показан ранее сохранённый резервный шаблон, а не результат ИИ.')
    }).catch((reason) => {
      if (!controller.signal.aborted) setError((reason as Error).message)
    }).finally(() => { if (!controller.signal.aborted) setLoadingSaved(false) })
    return () => controller.abort()
  }, [aiAvailable, responseCode, scriptUrl, canGenerate])

  const verifyCurrent = async () => {
    if (!script) {
      const current = await api<RouteForCall>(`/admin/routes/${route.id}/`)
      if (!route.communication_context_hash || current.communication_context_hash !== route.communication_context_hash) {
        setReviewed(false)
        setInvalid(true)
        setNotice('Состояние маршрута или записи изменилось. Закройте окно и откройте актуальную карточку.')
        return false
      }
      return true
    }
    const current = await api<Script | null>(scriptUrl)
    if (!current || current.id !== script.id || current.stale || current.context_hash !== script.context_hash) {
      setReviewed(false)
      setInvalid(true)
      setNotice('Состояние маршрута или записи изменилось. Сценарий устарел — сформируйте его заново.')
      return false
    }
    return true
  }

  const generate = async () => {
    if (busy || !canGenerate || busyRef.current) return
    busyRef.current = true
    setBusy(true)
    setError('')
    setNotice('')
    setReviewed(false)
    setInvalid(false)
    try {
      const request = aiResponses.has(responseCode) ? { response_code: responseCode } : {}
      const result = await post<Script>(`/admin/routes/${route.id}/communication-script/`, request)
      setExpandedReview(false)
      setScript(result)
      if (result.source === 'template') setNotice('Показан резервный организационный шаблон. Ответ модели не использован.')
      if (result.stale) setNotice('Сценарий уже устарел. Обновите маршрут перед использованием.')
    } catch (reason) {
      setError((reason as Error).message)
      setNotice('Новый результат ИИ не получен. Используйте проверенный организационный шаблон.')
    } finally { setBusy(false) }
  }

  const approve = async () => {
    if (!script || busy || busyRef.current) return
    setBusy(true)
    setError('')
    try {
      if (!await verifyCurrent()) return
      await post(`/admin/communication-scripts/${script.id}/approve/`, { context_hash: script.context_hash, confirmed: true })
      setReviewed(true)
      setScript((current) => current ? { ...current, status: 'approved', stale: false } : current)
    } catch (reason) {
      setError((reason as Error).message)
    } finally { setBusy(false) }
  }

  const selected = responses.find(([code]) => code === responseCode)
  const guidance = route.call_assistant?.guidance?.[responseCode]
  const summary = guidance?.summary && responseCode === 'callback' && callbackAt
    ? guidance.summary + ' ' + new Date(callbackAt).toLocaleString('ru-RU', { dateStyle: 'short', timeStyle: 'short' })
    : guidance?.summary
  const suggestions = [
    ['reached','Хочет записаться',CalendarPlus], ['no_suitable_time','Другое время',Clock3],
    ['callback','Перезвонить',PhoneCall], ['already_booked','Уже записан',CalendarCheck],
    ['needs_doctor','Вопрос врачу',Stethoscope], ['refused_visit','Отказ от визита',CircleMinus],
  ] as const
  const contacts = [...route.contacts].sort((a,b)=>b.created_at.localeCompare(a.created_at))
  const canBook = !!step && ['reached','no_suitable_time'].includes(responseCode)
  const greeting = 'Здравствуйте! Это администратор клиники. Вам удобно сейчас говорить?'
  const aiDraft = !script?.stale && script?.source === 'provider_draft'
  const lastOutcome = contacts[0]?.outcome
  const reason = step && step.service_name !== 'Организационный этап'
    ? 'Звоню по поводу записи на услугу «'+step.service_name+'».'
    : 'Звоню по поводу записи.'
  const base = !step || (lastOutcome && lastOutcome!=='no_suitable_time')
    ? route.call_assistant?.questions?.[0] || 'Подскажите, чем я могу помочь?'
    : reason+' '+(lastOutcome==='no_suitable_time'
      ? 'В прошлый раз мы не смогли подобрать время. Посмотрим другие варианты?'
      : 'Подобрать удобное время?')
  const prompt = aiDraft ? script.questions?.join(' ') || script.full_text : responseCode === 'reached' ? base : spokenContinuations[responseCode]
  const continuation = slot ? 'Есть время '+slotDate(slot)+' в '+clinicTime(slot.starts_at)+(slot.facility_name?' в филиале «'+slot.facility_name+'»':'')+'. Вам подойдёт?' : ''
  const displayedText = [responseCode==='reached'?greeting:'',continuation || prompt].filter(Boolean).join('\n\n')
  const canUse = reviewed && !!prompt && !script?.stale && !invalid && !busy && !loadingSaved
  const choose = (code:string) => {
    setExpandedReview(false)
    setAnswer(code)
    setSlot(null)
    setConsent(false)
    setCopied(false)
    setReviewed(false)
    setNotice('')
    setError('')
    if(code!==responseCode) setScript(null)

  }
  const copy = async () => {
    if (!canUse) return
    try {
      if (await verifyCurrent()) {
        await navigator.clipboard.writeText(displayedText)
        setCopied(true)
      }
    } catch (reason) { setError((reason as Error).message || 'Не удалось скопировать текст.') }
  }

  const save = async (event: FormEvent) => {
    event.preventDefault()
    if (busy || busyRef.current || invalid || !answer || slot) return
    busyRef.current = true
    setBusy(true)
    setError('')
    try {
      if (!await verifyCurrent()) return
      await post(`/routes/${route.id}/contact/`, { outcome:responseCode, note:'', callback_at:responseCode==='callback'?callbackAt||null:null }, {'Idempotency-Key':idempotencyKey})
      onSaved()
      close()
    } catch (reason) { setError((reason as Error).message) }
    finally { setBusy(false); busyRef.current=false }
  }
  const book = async () => {
    if (!canBook || !slot || !step || !consent || !confirming || invalid || busyRef.current) return
    busyRef.current=true
    setBusy(true)
    setError('')
    try {
      await post(`/routes/${route.id}/contact/`, {
        outcome:'slot_agreed', step_id:step.id, slot_id:slot.id, slot_revision:slot.revision, confirmed:true, context_hash:route.communication_context_hash,
      },{'Idempotency-Key':idempotencyKey})
      onSaved()
      close()
    } catch (reason) {
      // A response can be lost after the server commits both records.
      try {
        const current = await api<{steps:{id:number;appointments:{status:string;slot:{id:number}}[]}[]}>(`/admin/routes/${route.id}/`)
        if (current.steps.find(item=>item.id===step.id)?.appointments.some(a=>a.slot.id===slot.id && a.status==='scheduled')) {
          setInvalid(true)
          setNotice('На выбранное время уже есть запись. Откройте карточку заново и проверьте историю контактов.')
        }
      } catch { /* Keep the same key on retry. */ }
      setError((reason as Error).message)
      setReviewed(false)
      setSlot(null)
      setConfirming(false)
      setConsent(false)
      setReload(v=>v+1)
    } finally {setBusy(false);busyRef.current=false}
  }
  const requestTask = async () => {
    if (!step || busyRef.current || taskCreated) return
    setBusy(true)
    busyRef.current=true
    setError('')
    try {
      await post('/steps/'+step.id+'/no-slot/')
      setTaskCreated(true)
    } catch(reason) { setError((reason as Error).message);setReload(v=>v+1) }
    finally {setBusy(false);busyRef.current=false}
  }
  const cancel = () => {
    if (busyRef.current) return
    if (confirming) {setConfirming(false);setConsent(false);return}
    if (taskCreated || invalid) onSaved()
    close()
  }
  const locked = busy || confirming || invalid
  return <dialog ref={dialog} className="desk-call" aria-label="Результат контакта" onCancel={event=>{event.preventDefault();cancel()}}>
    <div className="call-row call-header">
      <div><h2>{route.patient_name}</h2><p>{route.patient_code} · {route.contact?.phone || 'Телефон не указан'}</p></div>
      <button type="button" aria-label="Закрыть" className="desk-control" disabled={busy} onClick={cancel}><X/></button>
    </div>
    {error && <p className="admin-alert" role="alert">{error}</p>}
    {invalid && <p className="admin-alert" role="alert">{notice}</p>}
    {taskCreated && <p role="status">Задача подбора времени открыта. Итог звонка сохраняется отдельно.</p>}
    <div className="call-grid">
      <section className="admin-script call-panel">
        <div className="call-row">
          <h3 aria-label={aiDraft?'Сценарий GigaChat':'Организационный шаблон звонка'}><MessagesSquare/>Разговор</h3>
          <span className="admin-chip">{aiDraft?'Черновик GigaChat':'Шаблон'}</span>
        </div>
        {!!contacts.length && <details className="call-muted">
          <summary><History size={16}/> Последний контакт · {contacts[0].outcome_label}</summary>
          {contacts.slice(0,3).map(c=><p key={c.id}>{new Date(c.created_at).toLocaleDateString('ru-RU')} · {c.summary || c.outcome_label}</p>)}
        </details>}
        <p className="call-lead">{greeting}</p>
        {responseCode!=='no_answer' && <p className="call-lead">{responseCode==='reached'?prompt:base}</p>}
        <h4>Что ответил пациент?</h4>
        <div className="call-answers">{suggestions.map(([code,label,Icon])=>
          <button type="button" disabled={locked} key={code} aria-pressed={answer===code} onClick={()=>choose(code)}><Icon size={17}/>{label}</button>)}</div>
        <select disabled={locked} aria-label="Результат разговора" value={suggestions.some(([code])=>code===answer)?'':answer} onChange={event=>choose(event.target.value)}>
          <option value="" disabled>Другой ответ или не дозвонились</option>
          {responses.filter(([code])=>!suggestions.some(([quick])=>quick===code)).map(([code,label])=><option key={code} value={code}>{label}</option>)}
        </select>
        {(continuation || responseCode!=='reached') && <div className="call-quote" aria-live="polite">
          <b>{continuation?'Предложите время · Шаблон':prompt?'Что сказать дальше':'Итог'}</b>
          <p>{continuation || prompt || selected?.[1]}</p>
        </div>}
        {aiDraft && !slot && <details open={expandedReview} onToggle={event=>setExpandedReview(event.currentTarget.open)}>
          <summary>Полный сценарий для проверки</summary>
          <p>{script.full_text}</p>
        </details>}
        <div className="call-row call-review">
          {script && !continuation ? <button type="button" className="desk-control" disabled={locked || reviewed || script.stale || (aiDraft && !expandedReview)} onClick={approve}>{reviewed?'Подтверждено сотрудником':'Проверил текст и подтверждаю'}</button> :
            <label><input type="checkbox" disabled={locked || !prompt || loadingSaved} checked={reviewed} onChange={event=>setReviewed(event.target.checked)}/> Текст проверен сотрудником</label>}
          <button type="button" disabled={!canUse || confirming} onClick={copy} aria-label="Скопировать проверенный текст">{copied?'Скопировано':'Скопировать'}</button>
        </div>
        {aiAvailable && canGenerate && !slot && <button type="button" className="desk-control" disabled={locked || loadingSaved || !!script && !script.stale} onClick={generate}>{loadingSaved?'Загружаем сценарий…':busy?'Обработка…':aiResponses.has(responseCode)?'Сформировать продолжение с ИИ':'Сформировать сценарий с ИИ'}</button>}
        {notice && !invalid && <p className="call-muted" role="status">{notice}</p>}
        {script && <details className="call-muted"><summary>Подробности сценария</summary>{aiDraft?script.model:'Локальный шаблон'} {script.duration_ms!=null && ' · '+Math.round(script.duration_ms/1000)+' с'} {script.input_tokens!=null && script.output_tokens!=null && ' · '+(script.input_tokens+script.output_tokens)+' токенов'} {script.error_code}</details>}
      </section>
      <section className="call-panel call-next">
        {confirming && slot && step ? <>
          <h3>Проверьте запись</h3><p>{step.service_name}</p>
          <div className="call-quote"><b>{slotDate(slot)} · {clinicTime(slot.starts_at)}</b><p>{slot.specialist_name}<br/>{slot.facility_name}</p></div>
          <label><input type="checkbox" disabled={busy} checked={consent} onChange={e=>setConsent(e.target.checked)}/> Пациент согласовал дату и время</label>
          <p className="call-muted">В истории сохранятся запись и результат «Время согласовано».</p>
          <button type="button" className="admin-primary" disabled={busy || !consent} onClick={book}>Подтвердить запись</button>
          <button type="button" className="desk-control" disabled={busy} onClick={cancel}>Назад к подбору</button>
        </> : null}
        {canBook && step && !invalid ? <div className="call-time-pane" hidden={confirming}><CallTimes step={step} selected={slot} busy={busy} reload={reload}
          select={s=>{setSlot(s);setReviewed(false);setCopied(false);setConsent(false)}} requestTask={requestTask}
          callback={()=>choose('callback')} confirm={()=>{setConfirming(true);setConsent(false)}}/></div> :
          <><h3>Следующее действие</h3>
          <p>{guidance?.action || selected?.[2]}</p>
          {summary && <div className="call-quote"><b>Итог разговора</b><p>{summary}</p></div>}
          {responseCode==='reschedule_requested' && <small>Действующую запись можно перенести во вкладке «Записи» после сохранения контакта.</small>}
          </>}
        {!confirming && <form onSubmit={save} className="call-end">
          {responseCode==='callback' && <label>Когда перезвонить<input required type="datetime-local" value={callbackAt} onChange={event=>setCallbackAt(event.target.value)}/></label>}
          {answer && canBook && !slot && <small>{summary || selected?.[1]}</small>}
          <button type="submit" className={canBook?'desk-control':'admin-primary'} disabled={locked || !answer || !!slot}>{busy?'Сохраняем…':'Сохранить результат'}{canBook?' без записи':''}</button>
        </form>}
      </section>
    </div>
  </dialog>
}
