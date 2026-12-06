import { useEffect, useState } from 'react'
import { NavLink, Route, Routes, useNavigate } from 'react-router-dom'
import { BarChart3, CalendarDays, LogOut, UserRound } from 'lucide-react'
import { api, formatDate, post, Session } from '../api'
import { RouteMark } from '../Brand'
import './admin.css'

type Analytics = {
  as_of: string
  unfinished_routes: number
  overdue_routes: number
  attention_reasons: Record<string, number>
  contact_outcomes: Record<string, number>
  restored_appointments: number
  restored_routes: number
  definitions: Record<string, string>
}

const metricLabels: Record<string, string> = {
  unfinished_routes: 'Незавершённые маршруты',
  overdue_routes: 'Маршруты с нарушенным сроком',
  restored_appointments: 'Восстановленные записи',
  restored_routes: 'Восстановленные маршруты',
}
const reasonLabels: Record<string, string> = {
  missed: 'Пропущенное посещение', cancelled: 'Отменённая запись', no_slot: 'Нет доступного времени',
  overdue: 'Срок истёк', missing_booking: 'Нет подтверждённой записи', medical_review: 'Требуется медицинское уточнение',
  due_soon: 'Приближается срок', no_assignee: 'Не назначен ответственный',
  no_confirmation: 'Нет обязательного подтверждения', no_document: 'Не хватает документа',
}
const contactLabels: Record<string, string> = {
  no_answer: 'Не дозвонились', callback: 'Просит перезвонить', reached: 'Контакт установлен',
  refused_visit: 'Отказ от посещения', needs_doctor: 'Передан медицинскому специалисту',
  already_booked: 'Сообщил о записи', examined_elsewhere: 'Сообщил об обследовании в другой организации',
  no_suitable_time: 'Не подошло время', reschedule_requested: 'Просит перенос', other_organisational: 'Другой ответ',
}
const definitionLabels: Record<string, string> = {
  attention_reasons: 'Причины внимания', contact_outcomes: 'Результаты контактов',
}

function MetricDetails({ title, rows, labels }: { title: string; rows: Record<string, number>; labels: Record<string, string> }) {
  const entries = Object.entries(rows)
  return <section className="admin-panel admin-manager-breakdown"><h2>{title}</h2>{entries.length ? entries.map(([code, value]) => <div key={code}><span>{labels[code] || 'Другая организационная причина'}</span><b>{value}</b></div>) : <p>Пока нет событий для расчёта.</p>}</section>
}

function Dashboard() {
  const [data, setData] = useState<Analytics | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [version, setVersion] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError('')
    api<Analytics>('/admin/analytics/', { signal: controller.signal }).then((result) => { setData(result); setLoading(false) }).catch((reason) => {
      if (controller.signal.aborted) return
      setError((reason as Error).message)
      setLoading(false)
    })
    return () => controller.abort()
  }, [version])
  return <><div className="admin-heading"><h1>Аналитика маршрутов</h1><p>Организационные показатели по подтверждённым данным рабочего пространства</p></div>
    {loading ? <div className="admin-state" role="status">Загрузка показателей…</div> : error ? <div className="admin-state admin-error" role="alert"><b>Не удалось загрузить показатели</b><p>{error}</p><button onClick={() => setVersion((value) => value + 1)}>Повторить</button></div> : data && <>
      <p className="admin-manager-date"><CalendarDays size={16}/> На {formatDate(data.as_of)}. Повторная запись и завершение маршрута считаются отдельно.</p>
      <div className="admin-manager-metrics">{(['unfinished_routes','overdue_routes','restored_appointments','restored_routes'] as const).map((code) => <div className="admin-panel" key={code}><small>{metricLabels[code]}</small><b>{data[code]}</b></div>)}</div>
      <div className="admin-manager-grid"><MetricDetails title="Причины внимания" rows={data.attention_reasons} labels={reasonLabels}/><MetricDetails title="Результаты контактов" rows={data.contact_outcomes} labels={contactLabels}/></div>
      <section className="admin-panel admin-manager-method"><h2>Как рассчитаны показатели</h2>{Object.entries(data.definitions).map(([code, definition]) => <div key={code}><b>{metricLabels[code] || definitionLabels[code] || code}</b><p>{definition}</p></div>)}<p>Потенциальная выручка здесь не рассчитывается: организационное восстановление маршрута само по себе не подтверждает финансовый результат.</p></section>
    </>}
  </>
}

export default function ManagerApp({ session, onLogout }: { session: Session; onLogout: () => Promise<void> }) {
  const navigate = useNavigate()
  const [logoutError, setLogoutError] = useState('')
  const logout = async () => { try { await onLogout(); navigate('/') } catch (reason) { setLogoutError((reason as Error).message) } }
  return <div className="admin-shell admin-manager-shell"><aside className="admin-sidebar"><NavLink to="/app" className="admin-brand"><RouteMark/><span><b>МедМаршрут 2.1</b><small>Панель руководителя</small></span></NavLink><nav className="admin-navigation" aria-label="Разделы"><NavLink to="/app" end><BarChart3 size={21}/> Аналитика</NavLink></nav><nav className="admin-bottom"><NavLink to="/app/profile"><UserRound size={20}/> Мой профиль</NavLink><button onClick={logout}><LogOut size={20}/> Выйти</button></nav></aside><div className="admin-content"><header className="admin-topbar"><strong>Панель руководителя</strong><span className="admin-top-date"><CalendarDays size={20}/>{formatDate(session.workspace?.demo_date || new Date().toISOString())}</span><span className="admin-user"><span>{(session.user?.name || 'Р').slice(0,1)}</span><b>{session.user?.name || 'Руководитель'}</b></span></header>{logoutError && <p className="admin-alert" role="alert">{logoutError}</p>}<main className="admin-main"><Routes><Route index element={<Dashboard/>}/><Route path="profile" element={<section className="admin-panel admin-profile"><h1>Мой профиль</h1><div><small>Сотрудник</small><b>{session.user?.name || 'Руководитель'}</b></div><div><small>Роль</small><b>Руководитель</b></div><button className="admin-outline" onClick={logout}><LogOut size={18}/> Выйти</button></section>}/><Route path="*" element={<Dashboard/>}/></Routes></main></div></div>
}
