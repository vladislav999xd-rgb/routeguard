import Courses from './Courses'
import { lazy, Suspense, useEffect, useState } from 'react'
import { NavLink, Route, Routes, useNavigate } from 'react-router-dom'
import { BarChart3, CalendarDays, LogOut, UserRound } from 'lucide-react'
import { api, formatDate, post, Session } from '../api'
import { RouteMark } from '../Brand'
import CurrentDate from './CurrentDate'
import './admin.css'

const ReturnTrend = lazy(() => import('./ReturnTrend'))

type Analytics = {
  finance: {
    synthetic: boolean
    through: string
    risk_count: number
    at_risk: string
    unpriced_risk: number
    attended: number
    visit_value: string
    unpriced_visits: number
    funnel: Record<'detected' | 'contacted' | 'booked' | 'attended', number>
    trend: { period: string; detected: number; booked: number; attended: number; value: string; unpriced: number }[]
  }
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

const rubles = new Intl.NumberFormat('ru-RU', { style: 'currency', currency: 'RUB', minimumFractionDigits: 0 })

function price(value: string, count: number, missing: number) {
  return missing && missing === count ? '—' : rubles.format(Number(value))
}

function FinancialSummary({ data }: { data: Analytics }) {
  const f = data.finance
  const stages = { detected: 'Выявлено', contacted: 'Установлен контакт', booked: 'Записано', attended: 'Посещено' }
  return <>
    <p className="admin-manager-date"><CalendarDays size={16}/> На {formatDate(data.as_of)} · {f.synthetic ? 'Синтетические цены демо' : 'Прайс-лист услуг'}</p>
    <div className="admin-manager-metrics">
      <div className="admin-panel"><small>{metricLabels.unfinished_routes}</small><b>{data.unfinished_routes}</b></div>
      <div className="admin-panel"><small>{metricLabels.overdue_routes}</small><b>{data.overdue_routes}</b></div>
      <div className="admin-panel"><small>Услуги под риском</small><b>{f.risk_count}</b></div>
      <div className="admin-panel"><small>Потенциальная выручка под риском</small><b>{price(f.at_risk, f.risk_count, f.unpriced_risk)}</b>
        {!!f.unpriced_risk && <small>Без цены — {f.unpriced_risk}</small>}</div>
    </div>
    <p className="admin-manager-date">Результаты за выбранный период по {formatDate(f.through)} включительно</p>
    <div className="admin-manager-metrics">
      <div className="admin-panel"><small>{metricLabels.restored_appointments}</small><b>{data.restored_appointments}</b></div>
      <div className="admin-panel"><small>Состоявшиеся повторные посещения</small><b>{f.attended}</b></div>
      <div className="admin-panel"><small>Стоимость возвращённых посещений</small><b>{price(f.visit_value, f.attended, f.unpriced_visits)}</b>
        {!!f.unpriced_visits && <small>Без цены — {f.unpriced_visits}</small>}</div>
      <div className="admin-panel"><small>{metricLabels.restored_routes}</small><b>{data.restored_routes}</b></div>
    </div>
    <p className="admin-manager-date">Суммы рассчитаны по известным ценам. Оплата и дополнительный доход от работы системы не подтверждены.</p>
    <div className="admin-manager-grid">
      <section className="admin-panel manager-funnel"><h2>Воронка возврата</h2>
        {(Object.keys(stages) as (keyof typeof stages)[]).map(key =>
          <div key={key}>
            <div><span>{stages[key]}</span><b>{f.funnel[key]}</b></div>
            <div className="manager-funnel-track" aria-hidden="true">
              <span style={{ width: (100 * f.funnel[key] / Math.max(1, f.funnel.detected)) + '%' }}/>
            </div>
          </div>)}
        <p>Воронка начинается с неявки или отмены записи. Учитываем стадии, пройденные по порядку за период. Если контакт подходит сразу к нескольким этапам, он остаётся только в статистике контактов.</p>
      </section>
      <section className="admin-panel manager-trend"><h2>Динамика возвратов</h2>
        {f.trend.length ? <>
          <Suspense fallback={<p>Загрузка графика…</p>}><ReturnTrend rows={f.trend}/></Suspense>
          <details><summary>Числа и стоимость по периодам</summary>
          <div tabIndex={0}><table><thead><tr><th>Период</th><th>Выявлено</th><th>Записано</th><th>Посещено</th><th>Стоимость</th></tr></thead>
          <tbody>{f.trend.map(row => <tr key={row.period}>
            <th scope="row">{row.period.split('-').reverse().join('.')}</th><td>{row.detected}</td><td>{row.booked}</td><td>{row.attended}</td>
            <td>{price(row.value, row.attended, row.unpriced)}{row.unpriced > 0 && <small> Без цены — {row.unpriced}</small>}</td>
          </tr>)}</tbody></table></div></details></> : <p>За период событий нет.</p>}
        <p>Показаны даты с событиями. Каждое событие относится к своей дате, даже если предыдущая стадия была раньше выбранного периода.</p>
      </section>
    </div>
  </>
}

function Dashboard() {
  const [period, setPeriod] = useState('all')
  const [data, setData] = useState<Analytics | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [version, setVersion] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError('')
    api<Analytics>('/admin/analytics/' + (period === 'all' ? '' : '?period=' + period), { signal: controller.signal }).then((result) => {
      if (controller.signal.aborted) return
      setData(result)
      setLoading(false)
    }).catch((reason) => {
      if (controller.signal.aborted) return
      setError((reason as Error).message)
      setLoading(false)
    })
    return () => controller.abort()
  }, [version, period])
  return <><div className="admin-heading"><h1>Аналитика маршрутов</h1><p>Организационные показатели по подтверждённым данным рабочего пространства</p></div>
    <label className="admin-manager-date">Период событий <select value={period} onChange={event => setPeriod(event.target.value)}>
      <option value="all">Всё время</option>{[7, 30, 90].map(days => <option key={days} value={days}>Последние {days} дней</option>)}
    </select></label>
    {loading ? <div className="admin-state" role="status">Загрузка показателей…</div> : error ? <div className="admin-state admin-error" role="alert"><b>Не удалось загрузить показатели</b><p>{error}</p><button onClick={() => setVersion((value) => value + 1)}>Повторить</button></div> : data && <>
      <FinancialSummary data={data}/>
      <div className="admin-manager-grid"><MetricDetails title="Причины внимания" rows={data.attention_reasons} labels={reasonLabels}/><MetricDetails title="Результаты контактов" rows={data.contact_outcomes} labels={contactLabels}/></div>
      <section className="admin-panel admin-manager-method"><h2>Как рассчитаны показатели</h2>{Object.entries(data.definitions).map(([code, definition]) => <div key={code}><b>{metricLabels[code] || definitionLabels[code] || code}</b><p>{definition}</p></div>)}
        <p>Под риском учитываем доступные обязательные этапы активных маршрутов без записи после истечения срока, отмены записи или неявки. Исключаем отменённые назначения и заблокированные этапы. Для риска берём текущую цену, для посещений — цену на дату визита. Каждый этап учитывается один раз в каждом показателе.</p></section>
    </>}
  </>
}

export default function ManagerApp({ session, onLogout }: { session: Session; onLogout: () => Promise<void> }) {
  const navigate = useNavigate()
  const [logoutError, setLogoutError] = useState('')
  const logout = async () => { try { await onLogout(); navigate('/') } catch (reason) { setLogoutError((reason as Error).message) } }
  return <div className="admin-shell admin-manager-shell"><aside className="admin-sidebar"><NavLink to="/app" className="admin-brand"><RouteMark/><span><b>МедМаршрут 2.2</b><small>Pilot Edition · Панель руководителя</small></span></NavLink><nav className="admin-navigation" aria-label="Разделы"><NavLink to="/app" end><BarChart3 size={21}/> Аналитика</NavLink>{session.workspace?.kind === 'demo' && <NavLink to="/app/courses"><CalendarDays size={21}/> Курсы</NavLink>}</nav><nav className="admin-bottom"><NavLink to="/app/profile"><UserRound size={20}/> Мой профиль</NavLink><button onClick={logout}><LogOut size={20}/> Выйти</button></nav></aside><div className="admin-content"><header className="admin-topbar"><strong>Панель руководителя</strong><span className="admin-top-date"><CalendarDays size={20}/>{<CurrentDate/>}</span><span className="admin-user"><span>{(session.user?.name || 'Р').slice(0,1)}</span><b>{session.user?.name || 'Руководитель'}</b></span></header>{logoutError && <p className="admin-alert" role="alert">{logoutError}</p>}<main className="admin-main"><Routes>{session.workspace?.kind === 'demo' && <Route path="courses" element={<Courses manager/>}/>}<Route index element={<Dashboard/>}/><Route path="profile" element={<section className="admin-panel admin-profile"><h1>Мой профиль</h1><div><small>Сотрудник</small><b>{session.user?.name || 'Руководитель'}</b></div><div><small>Роль</small><b>Руководитель</b></div><button className="admin-outline" onClick={logout}><LogOut size={18}/> Выйти</button></section>}/><Route path="*" element={<Dashboard/>}/></Routes></main></div></div>
}
