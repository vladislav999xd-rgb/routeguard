import { useState, useEffect } from 'react'
import { post, api } from './api'

type Deadline = { id: number; assignment_id: string; reviewer: string | null; step_id?: number | null; route_status?: string | null; result: {
  deadline_source: string; earliest_date: string | null; latest_date: string | null;
  evidence_quote: string | null; source_url: string | null; guideline_id: string | null;
  guideline_version: string | null; guideline_section: string | null;
  missing_information: string[]; approval_status: string; applicability_status: string;
  selected_date?: string | null; revision_reason?: string; supersedes?: number;
} }
const labels: Record<string, string> = {physician:'Срок указан врачом',clinical_guideline:'Предложен на основании КР',unknown:'Требуется уточнение',awaiting_medical_review:'Ожидает подтверждения врачом',medical_approved:'Подтверждён врачом',simulated_medical_approval:'Учебная имитация подтверждения',physician_specified:'Срок указан врачом',unapproved:'Не подтверждён'}

function DeadlineCard({ row, onChange, canRevise = false }: {row: Deadline; onChange:(row:Deadline)=>void; canRevise?: boolean}) {
  const [selected, setSelected] = useState('')
  const [simulation, setSimulation] = useState(false)
  const [revisionReason, setRevisionReason] = useState('')
  const [revisionConfirmed, setRevisionConfirmed] = useState(false)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const approve = async () => {
    setBusy(true); setError('')
    try { onChange(await post<Deadline>(`/ai/deadlines/${row.id}/approve/`, {selected_date:selected || null,simulation})) }
    catch(reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }
  const revise = async () => {
    setBusy(true); setError('')
    try { onChange(await post<Deadline>(`/ai/deadlines/${row.id}/revise/`, {selected_date:selected, reason:revisionReason, simulation, confirmed:revisionConfirmed})) }
    catch(reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }
  const value = row.result
  return <article className="script"><h3>Назначение {row.assignment_id}</h3><p><b>{labels[value.deadline_source] ?? value.deadline_source}</b></p>{value.earliest_date && <p>{value.earliest_date === value.latest_date ? value.earliest_date : `${value.earliest_date} — ${value.latest_date}`}</p>}<p>{labels[value.approval_status] ?? value.approval_status}</p>{value.missing_information.length > 0 && <p className="muted">Уточнить: {value.missing_information.join(', ')}</p>}<details><summary>Посмотреть основание</summary><blockquote>{value.evidence_quote ?? 'Проверяемое основание пока не найдено.'}</blockquote>{value.guideline_id && <p>КР {value.guideline_id} · версия {value.guideline_version} · {value.guideline_section}</p>}{value.source_url && <a href={value.source_url} target="_blank" rel="noreferrer">Официальный документ Минздрава</a>}</details>{value.deadline_source === 'clinical_guideline' && value.approval_status === 'awaiting_medical_review' && <><label>Дата, выбранная медицинским специалистом<input type="date" min={value.earliest_date ?? undefined} max={value.latest_date ?? undefined} value={selected} onChange={e=>setSelected(e.target.value)}/></label><p className="muted">Подтверждение требует отдельной проверенной медицинской роли.</p><label><input type="checkbox" checked={simulation} onChange={e=>setSimulation(e.target.checked)}/>Учебная имитация подтверждения на синтетических данных</label><button className="button secondary" disabled={busy || !selected} onClick={approve}>{simulation?'Имитировать подтверждение':'Подтвердить медицинский срок'}</button></>}{row.route_status === 'active' && row.step_id && ['medical_approved','simulated_medical_approval'].includes(value.approval_status) && canRevise && <details><summary>Изменить срок после медицинского согласования</summary><p className="muted">Новый срок должен оставаться внутри подтверждённого интервала; прежнее решение сохраняется в истории.</p><label>Новая дата<input type="date" min={value.earliest_date ?? undefined} max={value.latest_date ?? undefined} value={selected} onChange={event=>setSelected(event.target.value)} /></label><label>Основание пересмотра<textarea value={revisionReason} onChange={event=>setRevisionReason(event.target.value)} /></label><label><input type="checkbox" checked={simulation} onChange={event=>setSimulation(event.target.checked)} />Учебная имитация медицинского согласования</label><label><input type="checkbox" checked={revisionConfirmed} onChange={event=>setRevisionConfirmed(event.target.checked)} />Подтверждаю проверку нового срока и основания</label><button className="button secondary" disabled={busy || !selected || !revisionReason.trim() || !revisionConfirmed} onClick={revise}>Сохранить согласованный срок</button></details>}{value.supersedes && <small className="muted">Пересмотр решения #{value.supersedes}: {value.revision_reason}</small>}{row.reviewer && <small className="muted">Проверил: {row.reviewer}</small>}{error && <p className="form-message error" role="alert">{error}</p>}</article>
}

export function ClinicalDeadlines({ generationId, onApproved }: {generationId:number; onApproved?:(assignmentId:string)=>void}) {
  const [rows,setRows] = useState<Deadline[]>([])
  const [error,setError] = useState('')
  const [busy,setBusy] = useState(false)
  const propose = async () => {setBusy(true);setError('');try { const response=await post<{results:Deadline[]}>(`/ai/generations/${generationId}/deadlines/`);setRows(response.results) }catch(reason){setError((reason as Error).message)}finally{setBusy(false)}}
  return <section className="ai-action"><h3>Основания сроков</h3><p className="muted">Срок врача имеет приоритет. При его отсутствии используются только проверенные правила; неизвестные условия требуют уточнения. Клиническая база может быть пустой до экспертного импорта.</p><button className="button secondary" disabled={busy} onClick={propose}>Проверить источники сроков</button>{error && <p role="alert">{error}</p>}{rows.map(row=><DeadlineCard key={row.id} row={row} onChange={updated=>{setRows(previous=>previous.map(p=>p.id===updated.id?updated:p));if(['medical_approved','simulated_medical_approval'].includes(updated.result.approval_status))onApproved?.(updated.assignment_id)}}/>)}</section>
}

export function RouteClinicalDeadlines({routeId}:{routeId:number}) {
  const [rows,setRows] = useState<Deadline[]>([])
  useEffect(()=>{void api<{results:Deadline[]}>(`/ai/route/${routeId}/deadlines/`).then(data=>setRows(Array.isArray(data.results)?data.results:[])).catch(()=>setRows([]))},[routeId])
  if(!rows.length)return null
  return <section className="ai-action"><h3>Клинические основания сроков маршрута</h3>{rows.map(row=><DeadlineCard key={row.id} row={row} canRevise={rows.find(item=>item.step_id===row.step_id)?.id===row.id} onChange={updated=>setRows(previous=>updated.id===row.id?previous.map(p=>p.id===updated.id?updated:p):[updated,...previous])}/>)}</section>
}
