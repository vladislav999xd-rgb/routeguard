import { useEffect, useRef, useState } from 'react'
import { X } from 'lucide-react'
import { api, formatDate, post } from '../api'

type Slot = { id: number; starts_at: string; facility_name: string; specialist_name: string }
type Appointment = { id: number; status: string; slot: Slot }
type Step = { id: number; service_name: string; due_date: string | null; status: string }

export default function AppointmentActions({ appointment, step, routeStatus, onSaved }: { appointment: Appointment; step: Step; routeStatus: string; onSaved: () => void }) {
  const [dialog, setDialog] = useState<'cancel' | 'reschedule' | null>(null)
  const [slots, setSlots] = useState<Slot[] | null>(null)
  const [selected, setSelected] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  const busyRef = useRef(false)
  const [error, setError] = useState('')
  const [idempotencyKey, setIdempotencyKey] = useState(() => crypto.randomUUID())
  useEffect(() => { busyRef.current = busy }, [busy])
  useEffect(() => {
    if (!dialog) return
    const trigger = document.activeElement as HTMLElement | null
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape' && !busyRef.current) setDialog(null) }
    document.addEventListener('keydown', onKey)
    return () => { document.removeEventListener('keydown', onKey); trigger?.focus() }
  }, [dialog])
  useEffect(() => {
    if (dialog !== 'reschedule') return
    const controller = new AbortController()
    setSlots(null)
    setError('')
    api<Slot[]>(`/admin/schedule/?step=${step.id}&available=1`, { signal: controller.signal }).then(setSlots).catch((reason) => {
      if (!controller.signal.aborted) setError((reason as Error).message)
    })
    return () => controller.abort()
  }, [dialog, step.id])
  if (appointment.status !== 'scheduled' || routeStatus !== 'active' || step.status === 'completed') return null
  const submit = async () => {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      if (dialog === 'cancel') await post(`/appointments/${appointment.id}/status/`, { status: 'cancelled', reason: '' })
      else if (dialog === 'reschedule' && selected !== null) await post(`/admin/appointments/${appointment.id}/reschedule/`, { slot_id: selected }, { 'Idempotency-Key': idempotencyKey })
      else return
      setDialog(null)
      onSaved()
    } catch (reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }
  return <>
    <div className="admin-appointment-actions"><button className="admin-outline" onClick={() => { setSelected(null); setIdempotencyKey(crypto.randomUUID()); setDialog('reschedule') }}>Перенести</button><button className="admin-outline" onClick={() => setDialog('cancel')}>Отменить</button></div>
    {dialog && <div className="admin-modal-backdrop" onMouseDown={() => { if (!busy) setDialog(null) }}><section className="admin-modal" role="dialog" aria-modal="true" aria-label={dialog === 'cancel' ? 'Отмена записи' : 'Перенос записи'} onMouseDown={(event) => event.stopPropagation()}>
      <button className="admin-modal-close" aria-label="Закрыть" disabled={busy} onClick={() => setDialog(null)}><X/></button>
      <h2>{dialog === 'cancel' ? 'Отменить запись?' : 'Перенести запись'}</h2>
      <p>{step.service_name} · текущая запись {formatDate(appointment.slot.starts_at, true)}</p>
      <p>Подтверждённый срок этапа: {formatDate(step.due_date)}. Медицинский срок не изменится.</p>
      {dialog === 'reschedule' && (slots === null && !error ? <div className="admin-state" role="status">Проверяем фактические свободные слоты…</div> : slots?.length ? <div className="admin-slot-list">{slots.map((slot) => <button key={slot.id} className={selected === slot.id ? 'selected' : ''} aria-pressed={selected === slot.id} onClick={() => setSelected(slot.id)} disabled={busy}><b>{formatDate(slot.starts_at, true)}</b><small>{slot.facility_name} · {slot.specialist_name}</small></button>)}</div> : <div className="admin-state">Подходящих слотов сейчас нет. Запись остаётся без изменений.</div>)}
      {error && <p className="admin-alert" role="alert">{error}</p>}
      <div className="admin-modal-actions"><button className="admin-primary" disabled={busy || (dialog === 'reschedule' && selected === null)} onClick={submit}>{busy ? 'Сохраняем…' : dialog === 'cancel' ? 'Подтвердить отмену' : 'Подтвердить перенос'}</button><button disabled={busy} onClick={() => setDialog(null)}>Оставить как есть</button></div>
    </section></div>}
  </>
}
