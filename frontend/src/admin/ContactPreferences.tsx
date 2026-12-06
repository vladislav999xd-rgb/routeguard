import { FormEvent, useState } from 'react'
import { post } from '../api'

export type ContactPreference = {
  allowed: boolean
  phone: string | null
  preferred_method: 'none' | 'phone' | 'sms'
  preferred_time: 'any' | 'morning' | 'afternoon' | 'evening'
  restriction: 'none' | 'no_calls' | 'preferred_time_only' | 'do_not_contact'
}

const methods = { none: 'Не указан', phone: 'Телефон', sms: 'Сообщение' }
const times = { any: 'Любое время', morning: 'Утро', afternoon: 'День', evening: 'Вечер' }
const restrictions = { none: 'Нет', no_calls: 'Без звонков', preferred_time_only: 'Только в предпочтительное время', do_not_contact: 'Не связываться' }

export function contactPermitted(contact: ContactPreference | null | undefined) {
  return Boolean(contact?.allowed && contact.phone && contact.preferred_method === 'phone' && contact.restriction !== 'no_calls' && contact.restriction !== 'do_not_contact')
}

export default function ContactPreferences({ patientId, value, onSaved }: { patientId: number; value: ContactPreference | null; onSaved: () => void }) {
  const [editing, setEditing] = useState(false)
  const [phone, setPhone] = useState(value?.phone || '')
  const [allowed, setAllowed] = useState(value?.allowed || false)
  const [method, setMethod] = useState<ContactPreference['preferred_method']>(value?.preferred_method || 'none')
  const [time, setTime] = useState<ContactPreference['preferred_time']>(value?.preferred_time || 'any')
  const [restriction, setRestriction] = useState<ContactPreference['restriction']>(value?.restriction || 'none')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const save = async (event: FormEvent) => {
    event.preventDefault()
    if (busy) return
    setBusy(true)
    setError('')
    try {
      await post(`/admin/patients/${patientId}/contact/`, { phone: phone.trim(), allowed, preferred_method: method, preferred_time: time, restriction })
      setEditing(false)
      onSaved()
    } catch (reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }
  return <section className="admin-panel admin-contact-preferences">
    <div className="admin-panel-head"><h2>Связь с пациентом</h2><button className="admin-outline" onClick={() => setEditing(!editing)}>{editing ? 'Закрыть' : 'Изменить'}</button></div>
    {editing ? <form onSubmit={save}>
      <label>Контактный номер<input value={phone} onChange={(event) => setPhone(event.target.value)} maxLength={40} placeholder="DEMO-0001" autoComplete="off"/></label>
      <label className="admin-contact-check"><input type="checkbox" checked={allowed} onChange={(event) => setAllowed(event.target.checked)}/> Контакт разрешён</label>
      <label>Предпочтительный способ<select value={method} onChange={(event) => setMethod(event.target.value as ContactPreference['preferred_method'])}>{Object.entries(methods).map(([code, title]) => <option key={code} value={code}>{title}</option>)}</select></label>
      <label>Удобное время<select value={time} onChange={(event) => setTime(event.target.value as ContactPreference['preferred_time'])}>{Object.entries(times).map(([code, title]) => <option key={code} value={code}>{title}</option>)}</select></label>
      <label>Ограничение<select value={restriction} onChange={(event) => setRestriction(event.target.value as ContactPreference['restriction'])}>{Object.entries(restrictions).map(([code, title]) => <option key={code} value={code}>{title}</option>)}</select></label>
      <p>В демо используйте только нерабочие значения вида DEMO-0001. Приложение не совершает звонки и не отправляет сообщения.</p>
      {error && <p className="admin-alert" role="alert">{error}</p>}
      <button className="admin-primary" disabled={busy}>{busy ? 'Сохраняем…' : 'Сохранить контакт'}</button>
    </form> : <div className="admin-contact-summary">
      <div><small>Номер</small><b>{value?.phone || 'Не указан'}</b></div>
      <div><small>Связь</small><b>{value?.allowed ? 'Разрешена' : 'Не разрешена'}</b></div>
      <div><small>Способ и время</small><b>{methods[value?.preferred_method || 'none']} · {times[value?.preferred_time || 'any']}</b></div>
      <div><small>Ограничения</small><b>{restrictions[value?.restriction || 'none']}</b></div>
      {value?.phone?.startsWith('DEMO-') && <p>Синтетический номер: позвонить по нему невозможно.</p>}
    </div>}
  </section>
}
