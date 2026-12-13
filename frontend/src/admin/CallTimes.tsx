import { useEffect, useState } from 'react'
import { CalendarDays, Check, ChevronDown, RefreshCw } from 'lucide-react'
import { api, formatDate } from '../api'
import { clinicTime } from './DesktopControls'

export type CallSlot = { id:number; revision:string; starts_at:string; specialist_name:string; facility_name:string }
export type CallStep = { id:number; service_name:string; due_date:string|null }
export const slotDate = (slot:CallSlot) => new Date(slot.starts_at).toLocaleDateString('ru-RU',{timeZone:'Asia/Yekaterinburg',day:'numeric',month:'long'})
type Props = {
  step:CallStep; selected:CallSlot|null; select:(slot:CallSlot|null)=>void
  busy:boolean; reload:number; requestTask:()=>void; callback:()=>void; confirm:()=>void
}
export function CallTimes({step,selected,select,busy,reload,requestTask,callback,confirm}:Props) {
  const [slots,setSlots] = useState<CallSlot[]|null>(null)
  const [error,setError] = useState('')
  const [facility,setFacility] = useState('')
  const [period,setPeriod] = useState('')
  const [expanded,setExpanded] = useState(false)
  const [version,setVersion] = useState(0)
  useEffect(()=>{
    const controller=new AbortController()
    setSlots(null)
    setError('')
    api<CallSlot[]>('/admin/schedule/?step='+step.id+'&available=1',{signal:controller.signal})
      .then(rows=>{ if(!controller.signal.aborted) setSlots(rows) })
      .catch(e=>{ if(!controller.signal.aborted) setError(e.message) })
    return ()=>controller.abort()
  },[step.id,version,reload])
  const visible=(slots||[]).filter(slot=>{
    const hour=Number(clinicTime(slot.starts_at).slice(0,2))
    return (!facility || slot.facility_name===facility) && (!period || period===(hour<12?'am':hour<17?'pm':'eve'))
  })
  const clear=()=>{select(null);setExpanded(false)}
  return <>
    <div className="call-row"><h3><CalendarDays/>Подбор времени</h3>
      <button type="button" className="desk-control" disabled={busy} onClick={()=>{clear();setVersion(v=>v+1)}} aria-label="Обновить расписание"><RefreshCw size={16}/></button>
    </div>
    <p className="call-muted">{step.service_name}{step.due_date && ' · Срок до '+formatDate(step.due_date)}</p>
    {error ? <p role="alert" className="admin-alert">{error}</p> : slots===null ? <p role="status">Загружаем расписание…</p> :
      slots.length===0 ? <>
        <p>В допустимом интервале нет свободного времени.</p>
        <button type="button" disabled={busy} className="admin-primary" onClick={requestTask}>Создать задачу подбора времени</button>
        <button type="button" disabled={busy} className="desk-control" onClick={callback}>Договориться о звонке</button>
      </> : <>
        <div className="call-filters">
          <select aria-label="Филиал" value={facility} disabled={busy} onChange={e=>{clear();setFacility(e.target.value)}}>
            <option value="">Все филиалы</option>
            {[...new Set(slots.map(s=>s.facility_name).filter(Boolean))].map(f=><option key={f}>{f}</option>)}
          </select>
          <select aria-label="Время дня" value={period} disabled={busy} onChange={e=>{clear();setPeriod(e.target.value)}}>
            <option value="">Весь день</option><option value="am">Утро</option><option value="pm">День</option><option value="eve">Вечер</option>
          </select>
        </div>
        {!visible.length ? <>
          <p>По выбранным условиям мест нет. Попробуйте другое время или договоритесь о звонке.</p>
          <button type="button" className="desk-control" disabled={busy} onClick={()=>{setFacility('');setPeriod('')}}>Сбросить фильтры</button>
          <button type="button" className="admin-primary" disabled={busy} onClick={callback}>Договориться о звонке</button>
        </> : <>
          <div className="call-slots">{visible.slice(0,expanded?undefined:4).map(s=>
            <button type="button" key={s.id} aria-pressed={selected?.id===s.id} disabled={busy} onClick={()=>select(selected?.id===s.id?null:s)}>
              <span><b>{slotDate(s)}</b><small>{clinicTime(s.starts_at)}</small></span>
              <span>{s.specialist_name}<small>{s.facility_name}</small></span>
              <span>{selected?.id===s.id && <Check size={16}/>}</span>
            </button>)}</div>
          {visible.length>4 && <button className="call-expand" type="button" disabled={busy} onClick={()=>{if(expanded && selected && !visible.slice(0,4).includes(selected))select(null);setExpanded(!expanded)}}><ChevronDown size={16}/>{expanded?'Свернуть список':'Показать ещё · '+(visible.length-4)}</button>}
          <button type="button" className="admin-primary" disabled={busy||!selected||!visible.some(s=>s.id===selected.id)} onClick={confirm}>
            {selected?'Записать на '+slotDate(selected)+' в '+clinicTime(selected.starts_at):'Выберите время'}
          </button>
          <small className="call-muted">Запись появится только после подтверждения</small>
        </>}
      </>}
  </>
}
