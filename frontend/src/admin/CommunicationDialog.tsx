import { FormEvent, useEffect, useRef, useState } from 'react'
import { X } from 'lucide-react'
import { api, post } from '../api'

type Script = {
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
  call_assistant: { full_text: string; guidance?: Record<string, { action: string; summary: string }> } | null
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
  const [identityConfirmed, setIdentityConfirmed] = useState(false)
  const [responseCode, setResponseCode] = useState<string>('reached')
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
    const trigger = document.activeElement as HTMLElement | null
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape' && !busyRef.current) close() }
    document.addEventListener('keydown', onKey)
    return () => { document.removeEventListener('keydown', onKey); trigger?.focus() }
  }, [close])

  useEffect(() => {
    if (!identityConfirmed || !canGenerate) {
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
      setNotice(saved.source === 'provider_draft'
        ? 'Показан ранее сохранённый результат ИИ. Проверьте текст перед использованием.'
        : 'Показан ранее сохранённый резервный шаблон, а не результат ИИ.')
    }).catch((reason) => {
      if (!controller.signal.aborted) setError((reason as Error).message)
    }).finally(() => { if (!controller.signal.aborted) setLoadingSaved(false) })
    return () => controller.abort()
  }, [identityConfirmed, responseCode, scriptUrl, canGenerate])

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
    if (busy || !identityConfirmed || !canGenerate || busyRef.current) return
    busyRef.current = true
    setBusy(true)
    setError('')
    setNotice('')
    setReviewed(false)
    setInvalid(false)
    try {
      const request = aiResponses.has(responseCode) ? { response_code: responseCode } : {}
      const result = await post<Script>(`/admin/routes/${route.id}/communication-script/`, request)
      setScript(result)
      if (result.source === 'template') setNotice('Показан резервный организационный шаблон. Ответ модели не использован.')
      if (result.stale) setNotice('Сценарий уже устарел. Обновите маршрут перед использованием.')
    } catch (reason) {
      setError((reason as Error).message)
      setNotice('Новый результат ИИ не получен. Используйте проверенный организационный шаблон.')
    } finally { setBusy(false) }
  }

  const approve = async () => {
    if (!script || busy) return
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
  const displayedText = (!script?.stale && script?.full_text) || (responseCode === 'reached' ? route.call_assistant?.full_text : spokenContinuations[responseCode]) || ''
  const canUse = identityConfirmed && reviewed && !!displayedText && !script?.stale && !invalid
  const copy = async () => {
    if (!canUse) return
    try { if (await verifyCurrent()) await navigator.clipboard.writeText(displayedText) }
    catch (reason) { setError((reason as Error).message || 'Не удалось скопировать текст.') }
  }

  const save = async (event: FormEvent) => {
    event.preventDefault()
    if (busy) return
    if (responseCode !== 'no_answer' && !identityConfirmed) {
      setError('Сначала подтвердите личность собеседника.')
      return
    }
    setBusy(true)
    setError('')
    try {
      if (!await verifyCurrent()) return
      await post(`/routes/${route.id}/contact/`, { outcome: responseCode, note: '', callback_at: responseCode === 'callback' ? callbackAt || null : null }, { 'Idempotency-Key': idempotencyKey })
      onSaved()
      close()
    } catch (reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }

  const aiDraft = script?.source === 'provider_draft'
  return <div className="admin-modal-backdrop" onMouseDown={() => { if (!busy) close() }}>
    <section className="admin-modal admin-call-dialog" role="dialog" aria-modal="true" aria-label="Результат контакта" onMouseDown={(event) => event.stopPropagation()}>
      <button className="admin-modal-close" onClick={close} disabled={busy} aria-label="Закрыть"><X/></button>
      <h2>Связаться с пациентом</h2>
      <p>{route.patient_name} · {route.patient_code}</p>
      <div className="admin-identity-check">
        <strong>Сначала подтвердите личность собеседника</strong>
        <p>Попросите назвать данные для идентификации по правилам клиники. До подтверждения не обсуждайте посещения и назначения.</p>
        <label><input type="checkbox" checked={identityConfirmed} onChange={(event) => { setIdentityConfirmed(event.target.checked); if (!event.target.checked) setReviewed(false) }}/> Личность подтверждена</label>
      </div>
      <label className="admin-call-choice">Организационный ответ пациента
        <select aria-label="Результат разговора" disabled={busy} value={responseCode} onChange={(event) => { setResponseCode(event.target.value); setScript(null); setReviewed(false); setNotice('') }}>
          {responses.map(([code, label]) => <option value={code} key={code}>{label}</option>)}
        </select>
      </label>
      {identityConfirmed ? <>
        <div className="admin-script">
          <div className="admin-script-heading"><h3>{aiDraft ? 'Сценарий GigaChat' : 'Организационный шаблон звонка'}</h3><span className={`admin-script-source ${aiDraft ? 'ai' : 'template'}`}>{aiDraft ? 'Черновик ИИ' : 'Шаблон'}</span></div>
          <small>{aiDraft ? 'Сформирован ИИ по разрешённому организационному контексту. Требуется проверка сотрудника.' : 'Резервный текст. Проверьте его перед разговором.'}</small>
          {displayedText ? <p>{displayedText}</p> : <p>Сценарий пока недоступен. Используйте только подтверждённые организационные сведения.</p>}
          {notice && <p className="admin-call-notice" role="status">{notice}</p>}
          {script?.error_code && <small>Код результата: {script.error_code}</small>}
          {script && <small>Источник: {aiDraft ? script.model || 'настроенная модель' : 'локальный шаблон'}{script.duration_ms != null ? ` · ${Math.round(script.duration_ms / 1000)} с` : ''}{script.input_tokens != null && script.output_tokens != null ? ` · ${script.input_tokens + script.output_tokens} токенов` : ''}</small>}
          {script ? <button type="button" disabled={busy || reviewed || script.stale} onClick={approve}>{reviewed ? 'Подтверждено сотрудником' : 'Проверил текст и подтверждаю'}</button> : <label className="admin-script-review"><input type="checkbox" checked={reviewed} onChange={(event) => setReviewed(event.target.checked)}/> Текст проверен сотрудником</label>}
          <button type="button" disabled={!canUse} onClick={copy}>Скопировать проверенный текст</button>
        </div>
        {selected && <div className="admin-call-followup"><strong>Следующее действие сотрудника</strong><p>{guidance?.action || selected[2]}</p><small>{summary ? 'Резюме по выбранному ответу · ' + summary : 'Служебная подсказка для сотрудника.'}</small></div>}
        {aiAvailable ? <button type="button" className="admin-outline admin-generate-button" disabled={busy || loadingSaved || !canGenerate || !!script && !script.stale} onClick={generate}>{busy ? 'Формируем сценарий…' : aiResponses.has(responseCode) ? 'Сформировать продолжение с ИИ' : 'Сформировать сценарий с ИИ'}</button> : <p className="admin-call-notice">ИИ-сценарии пока доступны только в изолированном синтетическом демо. Используйте организационный шаблон.</p>}
      </> : <p className="admin-call-locked">Сценарий и сведения о посещении откроются после подтверждения личности.</p>}
      <form onSubmit={save}>
        {responseCode === 'callback' && <label>Когда перезвонить<input required type="datetime-local" value={callbackAt} onChange={(event) => setCallbackAt(event.target.value)}/></label>}
        {error && <p className="admin-alert" role="alert">{error}</p>}
        <div className="admin-modal-actions"><button className="admin-primary" disabled={busy || (responseCode !== 'no_answer' && !identityConfirmed)}>{busy ? 'Сохраняем…' : 'Сохранить результат'}</button><button type="button" onClick={close}>Отмена</button></div>
      </form>
    </section>
  </div>
}
