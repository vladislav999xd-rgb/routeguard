import Courses from './Courses'
import { FormEvent, ReactNode, useEffect, useRef, useState } from 'react'
import { NavLink, Navigate, Route, Routes, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { ArrowLeft, ArrowRight, CalendarDays, Check, ChevronRight, ClipboardList, Clock3, Home, LogOut, Menu, Phone, Plus, Route as RouteIcon, MapPin, UserRound, Users, X } from 'lucide-react'
import { api, formatDate, post, Session } from '../api'
import { RouteMark } from '../Brand'
import CommunicationDialog from './CommunicationDialog'
import ContactPreferences, { contactPermitted, type ContactPreference } from './ContactPreferences'
import AppointmentReconciliation, { type Reconciliation } from './AppointmentReconciliation'
import AppointmentActions from './AppointmentActions'
import CurrentDate from './CurrentDate'
import { DayPicker, WeekStrip, Filters, PatientName, PriorityCards, SearchBox, clinicTime } from './DesktopControls'
import './admin.css'
import './desktop.css'

type Priority = { score: number; level: string; label: string; reason?: string; category?: string }
type NextStep = { id: number; title?: string; due_date: string; status?: string; service_id?: number }
type BookingStatus = 'scheduled' | 'missed' | 'cancelled' | 'completed' | 'none'
type RouteSummary = { id: number; patient_id: number; patient_code: string; patient_name: string; assignee_name: string | null; status: string; status_label: string; attention_reason: string; attention_label: string; due_date: string | null; priority: Priority; next_step: NextStep | null; progress: { completed_required: number; total_required: number }; appointment_status: BookingStatus }
type PatientSummary = { id: number; code: string; full_name: string; routes_count: number; current_route: RouteSummary | null; operational: { status: string; status_label?: string; requires_attention: boolean; route_id: number | null; next_step: NextStep | null; due_date: string | null; appointment_status: BookingStatus; priority: Priority } }
type Page<T> = { results: T[]; count: number; page: number; page_size: number; total_pages: number; facets?: { statuses?: Record<string, number>; priorities?: Record<string, number> } }
type Slot = { id: number; starts_at: string; status: string; service: number; service_name: string; specialist_name: string; facility_name: string }
type Appointment = { id: number; status: string; slot: Slot }
type Step = { id: number; sequence: number; title: string; service: number; service_name: string; status: string; required: boolean; confirmation_required: boolean; due_date: string | null; completed_at: string | null; appointments: Appointment[] }
type Task = { id: number; route_id: number; patient_id: number; patient_code: string; patient_name: string; kind: string; title: string; due_at: string; status: string; assignee_name: string | null }
type Contact = { id: number; outcome: string; outcome_label: string; summary?: string; callback_at: string | null; employee_name: string | null; created_at: string }
type Event = { id: number; event_type: string; message: string; occurred_at: string }
type SafeCall = { full_text: string; opening: string; questions: string[]; offer: string; closing: string; source?: string }
type RouteDetail = RouteSummary & { call_booking_step_id?:number|null; steps: Step[]; tasks: Task[]; contacts: Contact[]; events: Event[]; call_assistant: SafeCall | null; contact?: ContactPreference | null; appointment_reconciliation?: Reconciliation[] }
type PatientDetail = PatientSummary & { routes: RouteSummary[]; contact?: ContactPreference | null }
type Dashboard = { summary: { patients: number; total?: number; completed?: number; active?: number; active_routes?: number; attention: number; tasks_due: number; calls_today?: number; priority_counts?: Record<string, number> }; priority_filter: string; priority_routes: RouteSummary[] }

function useAdmin<T>(path: string | null) {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState('')
  const [version, setVersion] = useState(0)
  const [resolved, setResolved] = useState<{ path:string|null; version:number }>()
  const loading = resolved?.path !== path || resolved?.version !== version
  useEffect(() => {
    const controller = new AbortController()
    if (!path) { setData(null); setResolved({path,version}); return () => controller.abort() }
    setError('')
    api<T>(`/admin${path}`, { signal: controller.signal }).then((result) => { if (!controller.signal.aborted) { setData(result); setResolved({path,version}) } }).catch((reason) => {
      if (controller.signal.aborted) return
      setError((reason as Error).message)
      setResolved({path,version})
    })
    return () => controller.abort()
  }, [path, version])
  return { data: loading ? null : data, error: loading ? "" : error, loading, reload: () => setVersion((value) => value + 1) }
}

function DataState({ loading, error, retry, children }: { loading: boolean; error: string; retry: () => void; children: ReactNode }) {
  if (loading) return <div className="admin-state" role="status">Загрузка данных…</div>
  if (error) return <div className="admin-state admin-error" role="alert"><b>Не удалось загрузить данные</b><p>{error}</p><button onClick={retry}>Повторить</button></div>
  return <>{children}</>
}

function Empty({ children }: { children: ReactNode }) { return <div className="admin-state">{children}</div> }
function PriorityChip({ priority }: { priority: Priority | null | undefined }) {
  if (!priority || priority.level === 'none' || priority.category === 'none') return <span className="admin-chip">Без маршрута</span>
  return <span className={`admin-chip desk-priority ${priority.category || priority.level}`}>{priority.label}</span>
}
function DateLabel({ value }: { value?: string | null }) { return <time>{formatDate(value)}</time> }
function BookingChip({ status }: { status: BookingStatus }) {
  const labels: Record<BookingStatus, string> = { scheduled: 'Запись есть', missed: 'Неявка', cancelled: 'Отменена', completed: 'Посещение состоялось', none: 'Без записи' }
  return <span className={`admin-chip ${status === 'cancelled' ? 'medium' : status === 'missed' ? 'high' : status === 'scheduled' || status === 'completed' ? 'low' : ''}`}>{labels[status]}</span>
}
function appointmentLabel(status: string) {
  return ({ scheduled: 'Запланирована', completed: 'Посещение состоялось', cancelled: 'Отменена', missed: 'Неявка' } as Record<string, string>)[status] || 'Статус уточняется'
}
function routeUrl(route: RouteSummary) { return `/app/patients/${route.patient_id}?route=${route.id}` }
function firstName(session: Session) { return session.user?.name?.trim().split(/\s+/)[0] || 'коллега' }

const navigation = [
  { to: '/app', label: 'Рабочий день', icon: Home },
  { to: '/app/courses', label: 'Курсы', icon: CalendarDays },
  { to: '/app/patients', label: 'Пациенты', icon: Users },
  { to: '/app/routes', label: 'Маршруты', icon: RouteIcon },
  { to: '/app/schedule', label: 'Расписание', icon: CalendarDays },
  { to: '/app/tasks', label: 'Задачи', icon: ClipboardList },
] as const

export default function AdminApp({ session, onLogout }: { session: Session; onLogout: () => Promise<void> }) {
  const [menuOpen, setMenuOpen] = useState(false)
  const navigate = useNavigate()
  const location = useLocation()
  const [logoutError, setLogoutError] = useState('')
  const logout = async () => { try { await onLogout(); navigate('/') } catch (reason) { setLogoutError((reason as Error).message) } }
  const title = navigation.find(({ to }) => to === location.pathname)?.label || (location.pathname.startsWith('/app/patients/') ? 'Карточка пациента' : 'Рабочее пространство')
  return <div className="admin-shell desk">
    <aside className={`admin-sidebar ${menuOpen ? 'open' : ''}`}>
      <NavLink to="/app" className="admin-brand" onClick={() => setMenuOpen(false)}><RouteMark/><span><b>МедМаршрут 2.2</b><small>Pilot Edition · Рабочее место администратора</small></span></NavLink>
      <nav className="admin-navigation" aria-label="Разделы">{navigation.filter(item => item.to !== '/app/courses' || session.workspace?.kind === 'demo').map(({ to, label, icon: Icon }) => <NavLink key={to} to={to} end={to === '/app'} onClick={() => setMenuOpen(false)}><Icon size={21}/><span>{label}</span></NavLink>)}</nav>
      <nav className="admin-bottom" aria-label="Профиль"><NavLink to="/app/profile" onClick={() => setMenuOpen(false)}><UserRound size={20}/>Мой профиль</NavLink><button onClick={logout}><LogOut size={20}/>Выйти</button></nav>
    </aside>
    {menuOpen && <button className="admin-backdrop" aria-label="Закрыть меню" onClick={() => setMenuOpen(false)}/>}
    <div className="admin-content"><header className="admin-topbar"><button className="admin-menu-button" aria-label="Открыть меню" onClick={() => setMenuOpen(true)}><Menu/></button><strong>{location.pathname === '/app' || location.pathname.includes('/patients/') ? title : 'Рабочее место администратора'}</strong><span className="admin-top-date"><CalendarDays size={20}/>{<CurrentDate/>}</span><NavLink to="/app/profile" className="admin-user"><span>{(session.user?.name || 'А').slice(0, 1)}</span><b>{session.user?.name || 'Администратор'}</b></NavLink></header>{logoutError && <p className="admin-alert" role="alert">{logoutError}</p>}<main className="admin-main"><Routes>{session.workspace?.kind === 'demo' && <Route path="courses" element={<Courses/>}/>}<Route index element={<Workday session={session}/>} /><Route path="patients" element={<Patients/>}/><Route path="patients/new" element={<NewPatient/>}/><Route path="patients/:id" element={<PatientCard key={location.pathname} session={session}/>}/><Route path="routes" element={<RoutesRegistry/>}/><Route path="routes/:id" element={<RouteRedirect/>}/><Route path="schedule" element={<Schedule session={session}/>}/><Route path="tasks" element={<Tasks session={session}/>}/><Route path="profile" element={<Profile session={session} onLogout={logout}/>} /><Route path="settings" element={<Navigate to="/app/profile" replace/>}/><Route path="*" element={<Navigate to="/app" replace/>}/></Routes></main></div>
  </div>
}

function Workday({ session }: { session: Session }) {
  const [filter, setFilter] = useState<'all' | 'high' | 'medium' | 'low'>('all')
  const { data, error, loading, reload } = useAdmin<Dashboard>(`/dashboard/?priority=${filter}`)
  const navigate = useNavigate()
  const current = data?.priority_filter === filter ? data : null
  const rows = current?.priority_routes || []
  const counts = data?.summary.priority_counts || { high: 0, medium: 0, low: 0 }
  return <><div className="admin-heading"><h1>Добрый день, {firstName(session)}!</h1><p>Основные задачи на сегодня</p></div><DataState loading={loading || (!current && !error)} error={error} retry={reload}><div className="admin-workday-grid"><div><div className="admin-priority-grid">{([['high','Требуют внимания'],['medium','Скоро срок'],['low','По плану']] as const).map(([key,label]) => <button key={key} className={`admin-priority-card ${key} ${filter === key ? 'selected' : ''}`} onClick={() => setFilter(filter === key ? 'all' : key)} aria-pressed={filter === key}><b>{counts[key]}</b><span>{label}</span><ChevronRight size={18}/></button>)}</div><section className="admin-panel"><div className="admin-panel-head"><h2>Актуальные задачи</h2><NavLink to="/app/tasks">Смотреть все задачи <ArrowRight size={17}/></NavLink></div>{rows.length ? <div className="admin-queue">{rows.map((row) => <div className={`admin-queue-row ${row.priority.level}`} key={row.id}><b>{row.patient_code}</b><div><strong>{row.attention_label || row.status_label}</strong><small>{row.next_step?.title || 'Открыть маршрут'}</small></div><span className="admin-due">{row.due_date ? formatDate(row.due_date) : 'Срок уточняется'}</span><button onClick={() => navigate(routeUrl(row), { state: { call: ['missed','cancelled'].includes(row.attention_reason) } })}>{row.attention_reason === 'missed' || row.attention_reason === 'cancelled' ? 'Связаться' : 'Открыть'}</button></div>)}</div> : <Empty>В этой группе нет маршрутов.</Empty>}</section></div><div className="admin-workday-side"><section className="admin-panel"><h2><Phone size={20}/> Ближайшие звонки</h2><CallsPreview/></section><section className="admin-panel"><h2>Быстрые действия</h2><button onClick={() => navigate('/app/patients')}>Записать пациента</button><button onClick={() => navigate('/app/tasks')}>Совершить звонок</button><NavLink to="/app/patients/new">Зарегистрировать пациента</NavLink></section></div></div></DataState></>
}

function CallsPreview() {
  const { data, error, loading, reload } = useAdmin<Task[]>('/tasks/?status=open')
  const calls = data?.filter((task) => task.kind === 'callback').slice(0, 3) || []
  return <DataState loading={loading} error={error} retry={reload}>{calls.length ? calls.map((task) => <NavLink className="admin-call-row" key={task.id} to={`/app/tasks?selected=${task.id}`}><b>{formatDate(task.due_at, true)} — {task.patient_code}</b><small>{task.title}</small><Phone size={18}/></NavLink>) : <Empty>Ближайших звонков нет.</Empty>}</DataState>
}

function Patients() {
  const navigate = useNavigate()
  const location = useLocation()
  const [params, setParams] = useSearchParams()
  const search = params.get('search') || ''
  const page = Math.max(1, Number(params.get('page')) || 1)
  const priority = params.get('priority') || 'all'
  const status = params.get('status') || 'all'
  const booking = params.get('booking') || 'all'
  const assignee = params.get('assignee') || 'all'
  const sort = params.get('sort') || 'alpha'
  const [input, setInput] = useState(search)
  useEffect(() => setInput(search), [search])
  useEffect(() => { const timer = window.setTimeout(() => { if (input.trim() === search) return; const next = new URLSearchParams(params); input.trim() ? next.set('search', input.trim()) : next.delete('search'); next.delete('page'); setParams(next, { replace: true }) }, 300); return () => window.clearTimeout(timer) }, [input, search, params, setParams])
  const setParam = (key: string, value: string) => { const next = new URLSearchParams(params); value === 'all' || value === 'alpha' ? next.delete(key) : next.set(key, value); if (key !== 'page') next.delete('page'); setParams(next) }
  const query = new URLSearchParams({ page: String(page), page_size: '10', sort, priority, status, booking, assignee })
  if (search) query.set('search', search)
  const { data, error, loading, reload } = useAdmin<Page<PatientSummary>>(`/patients/?${query}`)
  const { data: employees } = useAdmin<Array<{id:number;full_name:string}>>('/employees/')
  useEffect(() => {
    const scrollY = (location.state as {restoreScrollY?: number} | null)?.restoreScrollY
    if (!loading && typeof scrollY === 'number' && Number.isFinite(scrollY)) {
      window.requestAnimationFrame(() => window.scrollTo(0, scrollY))
    }
  }, [loading, location.state])
  const counts = data?.facets?.priorities
  return <>
    <div className="admin-heading admin-heading-row">
      <h1>Пациенты</h1>
      <NavLink className="admin-primary" to="/app/patients/new"><Plus size={18}/> Новый пациент</NavLink>
    </div>
    <PriorityCards counts={counts} value={priority} change={setParam}/>
    <section className="admin-panel admin-registry admin-patients-registry">
      <Filters counts={counts} employees={employees || []} change={setParam} input={input} setInput={setInput}
        filters={{priority, status, booking, assignee, sort}} reset={()=>{setInput('');setParams({})}}/>
      <DataState loading={loading} error={error} retry={reload}>
      {data?.results.length ? <div className="admin-table-wrap"><table><thead><tr><th>Пациент</th><th>Следующий этап</th><th>Срок</th><th>Запись</th><th>Приоритет</th><th>Ответственный</th><th aria-label="Действие"/></tr></thead><tbody>{data.results.map((patient) => <tr key={patient.id} onClick={event=>{ if (!(event.target as Element).closest("a") && !window.getSelection()?.toString()) event.currentTarget.querySelector("a")?.click() }}><td><PatientName name={patient.full_name} code={patient.code}/></td><td>{patient.operational.next_step?.title || (patient.routes_count ? 'Действий нет' : 'Маршрут не создан')}</td><td><DateLabel value={patient.operational.due_date}/></td><td><BookingChip status={patient.operational.appointment_status}/></td><td><PriorityChip priority={patient.operational.priority}/></td><td>{patient.current_route?.assignee_name || "Не назначен"}</td><td><NavLink className="admin-outline" to={`/app/patients/${patient.id}${patient.operational.route_id ? `?route=${patient.operational.route_id}` : ''}`} onClick={(event) => { event.preventDefault(); const destination = event.currentTarget.getAttribute('href'); if (destination) navigate(destination, { state: { returnTo: location.pathname + location.search, scrollY: window.scrollY } }) }} aria-label="Открыть"><ChevronRight size={19}/></NavLink></td></tr>)}</tbody></table></div> : <Empty>Пациенты не найдены.</Empty>}<div className="admin-pagination"><span>Показано {data?.results.length || 0} из {data?.count || 0}</span><button disabled={page <= 1} onClick={() => setParam('page', String(page - 1))}>Назад</button><b>{page} / {Math.max(data?.total_pages || 1, 1)}</b><button disabled={page >= (data?.total_pages || 1)} onClick={() => setParam('page', String(page + 1))}>Далее</button></div></DataState></section></>
}

function NewPatient() {
  const navigate = useNavigate()
  const [name, setName] = useState('')
  const [birthDate, setBirthDate] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const submit = async (event: FormEvent) => { event.preventDefault(); if (busy) return; setBusy(true); setError(''); try { const patient = await post<{ id: number }>('/patients/', { full_name: name.trim(), birth_date: birthDate }); navigate(`/app/patients/${patient.id}`, { replace: true }) } catch (reason) { setError((reason as Error).message) } finally { setBusy(false) } }
  return <><div className="admin-heading"><h1>Регистрация пациента</h1><p>Добавление организационной карточки без создания медицинского маршрута</p></div><form className="admin-panel admin-form" onSubmit={submit}><label>ФИО пациента<input required minLength={3} maxLength={180} value={name} onChange={(event) => setName(event.target.value)}/></label><label>Дата рождения<input required type="date" max={new Date().toISOString().slice(0,10)} value={birthDate} onChange={(event) => setBirthDate(event.target.value)}/></label><p>В демонстрации используйте только синтетические данные.</p>{error && <p className="admin-alert" role="alert">{error}</p>}<div><button className="admin-primary" disabled={busy}>{busy ? 'Сохраняем…' : 'Сохранить'}</button><button type="button" onClick={() => navigate(-1)}>Отмена</button></div></form></>
}

function RouteRedirect() { const { id } = useParams(); const { data, loading } = useAdmin<RouteDetail>(`/routes/${id}/`); if (loading) return <Empty>Открываем маршрут…</Empty>; return <Navigate to={data ? routeUrl(data) : '/app/routes'} replace/> }

function PatientCard({ session }: { session: Session }) {
  const location = useLocation()
  const { id } = useParams()
  const [params, setParams] = useSearchParams()
  const [tab, setTab] = useState<'route'|'appointments'|'tasks'|'contacts'|'history'>('route')
  const patientQuery = useAdmin<PatientDetail>(`/patients/${id}/`)
  const selectedRoute = Number(params.get('route')) || patientQuery.data?.current_route?.id || patientQuery.data?.routes?.[0]?.id
  const routeQuery = useAdmin<RouteDetail>(selectedRoute ? `/routes/${selectedRoute}/` : null)
  const navigate = useNavigate()
  const [contactOpen, setContactOpen] = useState(Boolean(location.state?.call))
  useEffect(()=>{
    if (location.state?.call) navigate(location.pathname+location.search,{replace:true,state:{...location.state,call:false}})
  },[location,navigate])
  const [bookingStep, setBookingStep] = useState<Step | null>(null)
  const route = selectedRoute && routeQuery.data?.id === selectedRoute && routeQuery.data?.patient_id===Number(id) ? routeQuery.data : null
  const refresh = () => { patientQuery.reload(); routeQuery.reload() }
  const scheduled = route?.steps.find(s=>s.id===route.next_step?.id)?.appointments.some(a=>a.status==='scheduled')
  return <DataState loading={patientQuery.loading} error={patientQuery.error} retry={patientQuery.reload}>{patientQuery.data?.id===Number(id) && <><div className="admin-patient-header"><button aria-label={location.state?.returnTo?.startsWith('/app/courses') ? 'Назад к курсам' : 'Назад к пациентам'} onClick={() => { const origin = (location.state as {returnTo?: string; scrollY?: number} | null); const back = (origin?.returnTo?.startsWith('/app/patients') || origin?.returnTo?.startsWith('/app/courses')) ? origin.returnTo : '/app/patients'; navigate(back, { state: { restoreScrollY: origin?.scrollY ?? 0, courseSearch: location.state?.courseSearch } }) }}><ArrowLeft/></button><span className="admin-patient-avatar"><UserRound/></span><div><h1>{patientQuery.data.full_name}</h1><p>{patientQuery.data.code} · организационная карточка</p></div><span className="admin-chip">{route?.status_label || 'Без маршрута'}</span></div><ContactPreferences key={patientQuery.data.id} patientId={patientQuery.data.id} value={patientQuery.data.contact || null} onSaved={patientQuery.reload}/>{patientQuery.data.routes.length > 1 && <label className="admin-route-select">Маршрут <select value={selectedRoute} onChange={(event) => { setParams({ route: event.target.value }); setTab('route') }}>{patientQuery.data.routes.map((item) => <option value={item.id} key={item.id}>Маршрут №{item.id} · {item.status_label}</option>)}</select></label>}<nav className="admin-tabs" aria-label="Разделы карточки">{([['route','Маршрут'],['appointments','Записи'],['tasks','Задачи'],['contacts','Контакты'],['history','История']] as const).map(([key,label]) => <button key={key} className={tab === key ? 'active' : ''} onClick={() => setTab(key)}>{label}</button>)}</nav>{!selectedRoute ? <Empty>У пациента пока нет маршрута.</Empty> : <DataState loading={routeQuery.loading} error={routeQuery.error} retry={routeQuery.reload}>{route && <div className="admin-card-grid"><section className="admin-panel admin-card-primary">{tab === 'route' && <><div className="admin-main-action"><small>ГЛАВНОЕ ДЕЙСТВИЕ</small><h2>{route.attention_label || route.next_step?.title || route.status_label}</h2><p>{route.next_step ? `Срок: ${formatDate(route.next_step.due_date)}` : 'Дальнейших этапов нет.'}</p><div><button className="admin-primary" disabled={!contactPermitted(patientQuery.data.contact)} onClick={() => setContactOpen(true)}><Phone size={18}/> Связаться с пациентом</button>{route.next_step && route.status === 'active' && <NavLink className="admin-outline" to={`/app/schedule?step=${route.next_step?.id}`}>Расписание этапа</NavLink>}</div></div><h2>Прохождение маршрута</h2><p>{route.steps.filter((step) => step.required && step.status === 'completed').length} из {route.steps.filter((step) => step.required).length} обязательных этапов выполнено</p><div className="admin-timeline">{route.steps.map((step) => <div key={step.id} className={`admin-timeline-row ${step.status}`}><span>{step.status === 'completed' ? <Check size={18}/> : step.sequence}</span><div><b>{step.title || step.service_name}</b><small>{step.status === 'completed' ? 'Выполнено' : step.status === 'scheduled' ? 'Запланировано' : 'Ожидает'} · {formatDate(step.due_date)}</small></div>{step.id === route.next_step?.id && route.status === 'active' && !scheduled && <button onClick={() => setBookingStep(step)}>Выбрать время</button>}</div>)}</div></>}{tab === 'appointments' && <><h2>Записи</h2><AppointmentReconciliation rows={route.appointment_reconciliation || []} steps={route.steps}/>{route.steps.flatMap((step) => step.appointments.map((appointment) => ({ step, appointment }))).length ? route.steps.flatMap((step) => step.appointments.map((appointment) => <div className="admin-list-row" key={appointment.id}><div><b>{step.service_name}</b><small>{formatDate(appointment.slot.starts_at, true)} · {appointment.slot.facility_name}</small></div><div className="admin-appointment-state"><span className="admin-chip">{appointmentLabel(appointment.status)}</span><AppointmentActions appointment={appointment} step={step} routeStatus={route.status} onSaved={refresh}/></div></div>)) : <Empty>Записей пока нет.</Empty>}</>}{tab === 'tasks' && <><h2>Задачи пациента</h2>{route.tasks.length ? route.tasks.map((task) => <div className="admin-list-row" key={task.id}><div><b>{task.title}</b><small>{formatDate(task.due_at, true)}</small></div><span className="admin-chip">{task.status === 'done' ? 'Выполнено' : 'Открыта'}</span></div>) : <Empty>Задач нет.</Empty>}</>}{tab === 'contacts' && <><h2>Контакты</h2><button className="admin-primary" disabled={!contactPermitted(patientQuery.data.contact)} onClick={() => setContactOpen(true)}>Зафиксировать контакт</button>{route.contacts.length ? route.contacts.map((contact) => <div className="admin-list-row" key={contact.id}><div><b>{contact.summary || contact.outcome_label}</b><small>{formatDate(contact.created_at, true)} · {contact.employee_name || 'Сотрудник'}</small></div>{contact.callback_at && <small>Перезвонить {formatDate(contact.callback_at, true)}</small>}</div>) : <Empty>Контактов пока нет.</Empty>}</>}{tab === 'history' && <><h2>История действий</h2>{route.events.length ? route.events.map((event) => <div className="admin-list-row" key={event.id}><div><b>{event.message}</b><small>{formatDate(event.occurred_at, true)}</small></div></div>) : <Empty>История пока пуста.</Empty>}</>}</section><aside className="admin-card-side"><div className="admin-panel"><h2>Ближайший этап</h2><b>{route.next_step?.title || 'Нет активного этапа'}</b><p>Срок: {formatDate(route.next_step?.due_date)}</p>{scheduled && <button className="admin-primary" onClick={()=>setTab('appointments')}>Перейти к записи</button>}{route.next_step && route.status === 'active' && !scheduled && <button className="admin-primary" onClick={() => setBookingStep(route.steps.find((step) => step.id === route.next_step?.id) || null)}>Подобрать время</button>}</div><div className="admin-panel"><h2>Задачи по маршруту</h2>{route.tasks.filter((task) => task.status === 'open').slice(0, 3).map((task) => <div className="admin-list-row" key={task.id}><b>{task.title}</b><small>{formatDate(task.due_at, true)}</small></div>)}{!route.tasks.some((task) => task.status === 'open') && <p>Открытых задач нет.</p>}</div></aside></div>}</DataState>}{contactOpen && route && contactPermitted(patientQuery.data.contact) && <CommunicationDialog key={route.id} aiAvailable={session.workspace?.kind === 'demo'} route={route} close={() => setContactOpen(false)} onSaved={refresh}/ >}{bookingStep && route && <BookingDialog step={bookingStep} routeId={route.id} close={() => setBookingStep(null)} onSaved={refresh}/>}</>}</DataState>
}

function BookingDialog({ step, routeId, close, onSaved }: { step: Step; routeId: number; close: () => void; onSaved: () => void }) {
  const { data, error, loading, reload } = useAdmin<Slot[]>(`/schedule/?step=${step.id}&available=1`)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [selected, setSelected] = useState<number | null>(null)
  const actionKeys = useRef(new Map<number, string>())
  useEffect(() => { const trigger = document.activeElement as HTMLElement | null; const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape') close() }; document.addEventListener('keydown', onKey); return () => { document.removeEventListener('keydown', onKey); trigger?.focus() } }, [close])
  const book = async (slot: Slot) => {
    if (busy) return
    setBusy(true)
    setMessage('')
    const key = actionKeys.current.get(slot.id) || crypto.randomUUID()
    actionKeys.current.set(slot.id, key)
    try {
      await post(`/steps/${step.id}/book/`, { slot_id: slot.id }, { 'Idempotency-Key': key })
      onSaved()
      close()
    } catch (reason) {
      try {
        const current = await api<RouteDetail>(`/admin/routes/${routeId}/`)
        if (current.steps.find((item) => item.id === step.id)?.appointments.some(
          (appointment) => appointment.status === 'scheduled' && appointment.slot.id === slot.id)) {
          onSaved()
          close()
          return
        }
      } catch { /* The same action key remains available for an explicit retry. */ }
      setMessage(`${(reason as Error).message} Проверьте состояние записи перед повтором.`)
      reload()
    } finally { setBusy(false) }
  }
  const noSlot = async () => { if (busy) return; setBusy(true); try { await post(`/steps/${step.id}/no-slot/`); onSaved(); close() } catch (reason) { setMessage((reason as Error).message) } finally { setBusy(false) } }
  return <div className="admin-modal-backdrop" onMouseDown={close}><section className="admin-modal" role="dialog" aria-modal="true" aria-label="Подбор времени" onMouseDown={(event) => event.stopPropagation()}><button className="admin-modal-close" onClick={close} aria-label="Закрыть"><X/></button><h2>Подобрать время</h2><p>{step.service_name} · подтверждённый срок: {formatDate(step.due_date)}</p><DataState loading={loading} error={error} retry={reload}>{data?.length ? <><div className="admin-slot-list">{data.map((slot) => <button className={selected === slot.id ? 'selected' : ''} aria-pressed={selected === slot.id} disabled={busy} onClick={() => setSelected(slot.id)} key={slot.id}><b>{formatDate(slot.starts_at, true)}</b><small>{slot.facility_name} · {slot.specialist_name}</small><ChevronRight size={18}/></button>)}</div><button className="admin-primary" disabled={busy || selected === null} onClick={() => { const slot = data.find((item) => item.id === selected); if (slot) void book(slot) }}>Подтвердить запись</button></> : <div><Empty>Подходящих слотов нет.</Empty><button disabled={busy} onClick={noSlot}>Создать задачу подбора времени</button></div>}</DataState>{message && <p className="admin-alert" role="alert">{message}</p>}</section></div>
}

function RoutesRegistry() {
  const [params, setParams] = useSearchParams()
  const search = params.get('search') || ''
  const status = params.get('status') || 'all'
  const [input, setInput] = useState(search)
  useEffect(() => setInput(search), [search])
  useEffect(() => { const timer = window.setTimeout(() => { if (input.trim() === search) return; const next = new URLSearchParams(params); input.trim() ? next.set('search', input.trim()) : next.delete('search'); next.delete('page'); setParams(next, { replace: true }) }, 300); return () => window.clearTimeout(timer) }, [input, search, params, setParams])
  const query = new URLSearchParams(); if (search) query.set('search', search); if (status !== 'all') query.set('status', status)
  const page = Math.max(1, Number(params.get('page')) || 1)
  query.set('page', String(page)); query.set('page_size', '10')
  const { data, error, loading, reload } = useAdmin<Page<RouteSummary>>(`/routes/?${query}`)
  const { data: overview } = useAdmin<Dashboard>('/dashboard/')
  return <><div className="admin-heading"><h1>Маршруты</h1></div><div className="admin-stats"><div><small>Всего маршрутов</small><b>{overview?.summary.total ?? '—'}</b></div><div><small>Требуют внимания</small><b>{overview?.summary.attention ?? '—'}</b></div><div><small>В работе</small><b>{overview?.summary.active ?? '—'}</b></div><div><small>Завершены</small><b>{overview?.summary.completed ?? '—'}</b></div></div><section className="admin-panel admin-registry admin-routes-registry"><div className="admin-filters"><SearchBox value={input} change={setInput} placeholder="Код или имя пациента"/><select aria-label="Статус маршрута" value={status} onChange={(event) => { const next = new URLSearchParams(params); event.target.value === 'all' ? next.delete('status') : next.set('status', event.target.value); next.delete('page'); setParams(next) }}><option value="all">Все маршруты</option><option value="active">В работе</option><option value="draft">Ожидает подтверждения</option><option value="completed">Завершены</option></select></div><DataState loading={loading} error={error} retry={reload}>{data?.results.length ? <div className="admin-table-wrap"><table><thead><tr><th>Пациент</th><th>Текущий этап</th><th>Срок</th><th>Прогресс</th><th>Приоритет</th><th>Ответственный</th><th/></tr></thead><tbody>{data.results.map((route) => <tr key={route.id} onClick={event=>{ if (!(event.target as Element).closest("a") && !window.getSelection()?.toString()) event.currentTarget.querySelector("a")?.click() }}><td><PatientName name={route.patient_name} code={route.patient_code}/></td><td>{route.next_step?.title || route.status_label}</td><td><DateLabel value={route.next_step?.due_date || route.due_date}/></td><td>{route.progress.completed_required} из {route.progress.total_required}</td><td><PriorityChip priority={route.priority}/></td><td>{route.assignee_name || 'Не назначен'}</td><td><NavLink className="admin-outline" to={routeUrl(route)} aria-label="Открыть"><ChevronRight size={19}/></NavLink></td></tr>)}</tbody></table></div> : <Empty>Маршрутов не найдено.</Empty>}<div className="admin-pagination"><span>Показано {data?.results.length || 0} из {data?.count || 0}</span><button disabled={page <= 1} onClick={() => { const next = new URLSearchParams(params); next.set('page', String(page - 1)); setParams(next) }}>Назад</button><b>{page} / {Math.max(data?.total_pages || 1, 1)}</b><button disabled={page >= (data?.total_pages || 1)} onClick={() => { const next = new URLSearchParams(params); next.set('page', String(page + 1)); setParams(next) }}>Далее</button></div></DataState></section></>
}

function Schedule({ session }: { session: Session }) {
  const [params, setParams] = useSearchParams()
  const [status, setStatus] = useState<'free'|'busy'>('free')
  const [service, setService] = useState('all')
  const today = session.workspace?.working_date || session.workspace?.demo_date || new Date().toLocaleDateString('sv-SE',{timeZone:'Asia/Yekaterinburg'})
  const [day, setDay] = useState(today)
  const step = params.get('step')
  const routeMode = Boolean(step)
  const query = new URLSearchParams({ date: day, status: routeMode ? 'free' : status })
  if (step) { query.set('step', step); query.set('available', '1') }
  if (service !== 'all') query.set('service_id', service)
  const { data, error, loading, reload } = useAdmin<Slot[]>(`/schedule/?${query}`)
  const { data: services } = useAdmin<Array<{id: number; name: string}>>('/services/')
  const visible = data || []
  return <>
    <div className="admin-heading admin-heading-row"><h1>Расписание</h1>
      {!routeMode && <div className="desk-switch">{(['free','busy'] as const).map(v=><button key={v} aria-pressed={status===v} onClick={()=>setStatus(v)}>{v==='free'?'Свободные':'Занятые'}</button>)}</div>}
    </div>
    <WeekStrip day={day} today={today} onDay={setDay}/>
    <div className="admin-panel admin-schedule-toolbar">
      <div className="admin-schedule-mode" aria-label="Режим расписания">
        <button className={!routeMode && params.get('choose') !== 'route' ? 'active' : ''} onClick={() => setParams(new URLSearchParams())}>Общее расписание</button>
        <button className={routeMode || params.get('choose') === 'route' ? 'active' : ''} onClick={() => { if (!step) setParams(new URLSearchParams({ choose: 'route' })) }}>Подбор по маршруту</button>
      </div>
      <div className="admin-schedule-controls">
        <DayPicker day={day} today={today} onDay={setDay}/>
        {day!==today && <button className="desk-control" onClick={()=>setDay(today)}>Сегодня</button>}
        <label>Услуга <select aria-label="Услуга расписания" value={service} onChange={(event) => setService(event.target.value)}><option value="all">Все услуги</option>{(services || []).map((item) => <option value={item.id} key={item.id}>{item.name}</option>)}</select></label>
        <NavLink className="admin-outline" to="/app/patients">Открыть пациента</NavLink>
      </div>
    </div>
    {params.get('choose') === 'route' && !routeMode && <div className="admin-state admin-schedule-hint">Для подбора по маршруту откройте пациента и выберите подтверждённый этап.</div>}
    {routeMode && <p className="admin-schedule-hint">Показаны только свободные слоты, допустимые для выбранного этапа. Окончательная проверка выполняется при подтверждении записи в карточке пациента.</p>}
    <DataState loading={loading} error={error} retry={reload}>{visible.length ? <section className="admin-panel admin-schedule-day"><div className="admin-schedule-slots">
      {visible.map(slot=><div className="desk-slot" key={slot.id}>
        <time dateTime={slot.starts_at}>{clinicTime(slot.starts_at)}</time>
        <b>{slot.service_name}</b><span>{slot.specialist_name}</span>
        <span><MapPin size={16}/>{slot.facility_name}</span>
        <span className={'admin-chip '+(slot.status==='free'?'low':'')}>{slot.status==='free'?'Свободен':'Занят'}</span>
      </div>)}
      <small>Показано {visible.length} · Время клиники · Демонстрационное расписание</small>
    </div></section> : <Empty>На выбранный день подходящих слотов нет. Для записи выберите пациента и этап маршрута; отсутствие слота не меняет медицинский срок.</Empty>}</DataState>
  </>
}

function taskLabel(task:Task) {
  if (task.title !== 'Следующее организационное действие') return task.title
  return task.kind === 'callback' ? 'Перезвонить пациенту' : 'Проверить следующий этап'
}

function Tasks({ session }: { session: Session }) {
  const [params, setParams] = useSearchParams()
  const status = params.get('status') || 'open'
  const selected = Number(params.get('selected'))
  const { data, error, loading, reload } = useAdmin<Task[]>(`/tasks/?status=${status}`)
  const task = data?.find((item) => item.id === selected) || data?.[0]
  const routeQuery = useAdmin<RouteDetail>(task ? `/routes/${task.route_id}/` : null)
  const [contactOpen, setContactOpen] = useState(false)
  return <><div className="admin-heading"><h1>Задачи</h1><p>Организационные действия по маршрутам</p></div><div className="admin-tabs"><button className={status === 'open' ? 'active' : ''} onClick={() => setParams({ status: 'open' })}>Открытые</button><button className={status === 'done' ? 'active' : ''} onClick={() => setParams({ status: 'done' })}>Выполненные</button></div><DataState loading={loading} error={error} retry={reload}><div className="admin-tasks-grid"><section className="admin-panel"><h2>Список задач</h2>{data?.length ? data.map((item) => <button className={`admin-task-row ${task?.id === item.id ? 'selected' : ''}`} onClick={() => setParams({ status, selected: String(item.id) })} key={item.id}><b>{item.patient_code} · {taskLabel(item)}</b><small>{formatDate(item.due_at, true)}</small><ChevronRight size={17}/></button>) : <Empty>Задач в этой группе нет.</Empty>}</section><aside className="admin-panel">{task ? <><h2>{taskLabel(task)}</h2><p>{task.patient_name} · {task.patient_code}</p><p>Срок: {formatDate(task.due_at, true)}</p><p>Ответственный: {task.assignee_name || 'Не назначен'}</p><NavLink className="admin-outline" to={`/app/patients/${task.patient_id}?route=${task.route_id}`}>Открыть карточку</NavLink>{task.status === 'open' && task.kind === 'callback' && <button className="admin-primary" disabled={!routeQuery.data || routeQuery.loading || !contactPermitted(routeQuery.data.contact)} onClick={() => setContactOpen(true)}><Phone size={18}/> Связаться</button>}</> : <Empty>Выберите задачу.</Empty>}</aside></div>{contactOpen && routeQuery.data && task?.route_id===routeQuery.data.id && contactPermitted(routeQuery.data.contact) && <CommunicationDialog key={routeQuery.data.id} aiAvailable={session.workspace?.kind === 'demo'} route={routeQuery.data} close={() => setContactOpen(false)} onSaved={() => { reload(); routeQuery.reload() }}/>}</DataState></>
}

function Profile({ session, onLogout }: { session: Session; onLogout: () => Promise<void> }) {
  return <><div className="admin-heading"><h1>Мой профиль</h1><p>Данные текущей учётной записи</p></div><section className="admin-panel admin-profile"><div><small>Сотрудник</small><b>{session.user?.name || 'Администратор'}</b></div><div><small>Организация</small><b>{session.workspace?.name || '—'}</b></div><div><small>Роль</small><b>Администратор клиники</b></div><button className="admin-outline" onClick={onLogout}><LogOut size={18}/> Выйти</button></section></>
}
