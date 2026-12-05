import {
  createContext,
  FormEvent,
  KeyboardEvent,
  lazy,
  ReactNode,
  RefObject,
  Suspense,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import {
  NavLink,
  Navigate,
  Route,
  Routes,
  useLocation,
  useNavigate,
  useParams,
  useSearchParams,
} from 'react-router-dom'
import {
  Activity,
  ArrowLeft,
  ArrowRight,
  BarChart3,
  CalendarDays,
  Check,
  ChevronDown,
  ChevronRight,
  ClipboardCheck,
  Clock3,
  FileText,
  FolderOpen,
  LayoutDashboard,
  ListTodo,
  LogOut,
  Menu,
  MessageSquareText,
  Phone,
  PhoneCall,
  RefreshCw,
  Route as RouteIcon,
  Search,
  Settings,
  ShieldCheck,
  TriangleAlert,
  Upload,
  UserPlus,
  UserRound,
  Users,
  X,
} from 'lucide-react'
import { api, formatDate, post, Session } from './api'
import LandingExperience from './landing/LandingExperience'
import { AiExtractionAction, AiScriptAction, AiSettings, AiStudyWorkflow, canUseAi } from './AiTools'
import { ClinicalKnowledge } from './ClinicalKnowledge'

const AnalyticsPage = lazy(() => import('./AnalyticsPage'))

type Priority = { score: number; level: string; label: string; reason: string }
type RouteRow = {
  id: number
  patient_id: number
  patient_code: string
  patient_name: string
  birth_date: string
  study_type: string
  study_id: number
  assignee: number | null
  assignee_name: string | null
  status: string
  status_label: string
  attention_reason: string
  attention_label: string
  due_date: string
  priority: Priority
  next_step: null | { id: number; title: string; status: string; due_date: string; service_id: number }
}
type Slot = {
  id: number
  starts_at: string
  status: string
  service: number
  service_name: string
  specialist_name: string
  facility_name: string
  facility_address: string
}
type Employee = { id: number; full_name: string; role: string }
type Task = {
  id: number
  route_id: number
  patient_id: number
  patient_code: string
  patient_name: string
  title: string
  kind: string
  due_at: string
  status: string
  assignee_name: string | null
}
type ContactResult = {
  id: number
  outcome: string
  outcome_label: string
  note: string
  callback_at: string | null
  employee: number | null
  employee_name: string | null
  created_at: string
}
type RouteDetail = RouteRow & {
  conclusion: string
  study_date: string
  steps: Array<{
    id: number
    title: string
    service: number
    service_name: string
    status: string
    due_date: string
    confirmation_required: boolean
    appointments: Array<{ id: number; status: string; reason: string; slot: Slot }>
    completed_at: string | null
    documents: Array<{ id: number; label: string; kind: string; kind_label: string; synthetic: boolean; file_name: string; content_type: string; size: number; download_url: string | null; created_at: string }>
  }>
  tasks: Task[]
  events: Array<{ id: number; message: string; author: string; occurred_at: string; demo_date: string }>
  comments: Array<{ id: number; author: string; body: string; created_at: string }>
  contacts: ContactResult[]
  call_assistant: {
    scenario: string
    goal: string
    step: string
    due: string
    appointment: string | null
    opening: string
    questions: string[]
    offer: string
    closing: string
    full_text: string
    disclaimer: string
    contact_attempts: number
    last_contact: null | Pick<ContactResult, 'id' | 'outcome' | 'outcome_label' | 'note' | 'callback_at' | 'created_at'>
    next_task: null | Pick<Task, 'id' | 'kind' | 'title' | 'due_at'>
    source: 'template' | 'provider_draft'
    review_required: boolean
  }
}
type Patient = {
  id: number
  code: string
  full_name: string
  birth_date: string
  routes_count: number
  current_route: RouteRow | null
  operational: {
    status: string
    status_label: string
    requires_attention: boolean
    route_id: number | null
    next_step: null | { id: number; title: string; due_date: string; route_id: number }
    due_date: string | null
    priority: { category: 'high' | 'medium' | 'low' | 'none'; label: string; score: number; reason: string }
  }
  routes?: RouteRow[]
}
type PatientPageResult = {
  results: Patient[]
  count: number
  page: number
  page_size: number
  total_pages: number
  facets?: { statuses: Record<'active' | 'attention' | 'completed', number>; priorities: Record<'high' | 'medium' | 'low', number> }
}
type RoutePlan = { id: string; title: string; description: string; steps: Array<{ title: string; due_in_days: number }> }
type DashboardData = {
  summary: { total: number; patients: number; active: number; completed: number; attention: number; overdue_steps: number; tasks_due: number; calls_today?: number; priority_counts: Record<'high' | 'medium' | 'low', number> }
  status_counts: Record<string, number>
  attention_counts: Record<string, number>
  priority_routes: RouteRow[]
}

const SessionContext = createContext<{ session: Session | null; refresh: () => Promise<void> }>({
  session: null,
  refresh: async () => undefined,
})
const useSession = () => useContext(SessionContext)

function RouteMark() {
  return <svg className="route-mark" viewBox="0 0 38 38" aria-hidden="true">
    <path d="M8 29 19 19 29 8M8 10l11 9 11 10" />
    <circle cx="8" cy="10" r="4" />
    <circle cx="8" cy="29" r="4" />
    <circle cx="29" cy="8" r="4" />
    <circle cx="30" cy="29" r="4" />
    <circle cx="19" cy="19" r="4" />
  </svg>
}

function Brand({ subtitle }: { subtitle?: string }) {
  return <span className="brand"><RouteMark /><span><b>МедМаршрут</b>{subtitle && <small>{subtitle}</small>}</span></span>
}

function initials(name: string) {
  return name.split(/\s+/).filter(Boolean).slice(0, 2).map((part) => part[0]).join('').toUpperCase()
}

function ageFromBirthDate(value?: string) {
  if (!value) return null
  const born = new Date(value)
  const now = new Date()
  let age = now.getFullYear() - born.getFullYear()
  if (now.getMonth() < born.getMonth() || (now.getMonth() === born.getMonth() && now.getDate() < born.getDate())) age--
  return age
}

function isoDay(value: string) {
  return value.slice(0, 10)
}

function futureLocalDateTimeMin() {
  const date = new Date(Date.now() + 60_000)
  return new Date(date.getTime() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 16)
}

function Loading({ rows = 5 }: { rows?: number }) {
  return <div className="skeletons" aria-label="Загрузка">{Array.from({ length: rows }, (_, index) => <div className="skeleton" key={index} />)}</div>
}

function ErrorState({ error, retry }: { error: string; retry?: () => void }) {
  return <div className="empty error"><TriangleAlert /><h3>Не удалось загрузить данные</h3><p>{error}</p>{retry && <button className="button secondary" onClick={retry}><RefreshCw size={16} />Повторить</button>}</div>
}

function Empty({ text, detail = 'Здесь появятся данные после соответствующего действия.' }: { text: string; detail?: string }) {
  return <div className="empty"><Check /><h3>{text}</h3><p>{detail}</p></div>
}

function useLoad<T>(loader: () => Promise<T>, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [tick, setTick] = useState(0)
  useEffect(() => {
    let live = true
    setError('')
    setLoading(true)
    loader()
      .then((value) => live && setData(value))
      .catch((reason: Error) => live && setError(reason.message))
      .finally(() => live && setLoading(false))
    return () => { live = false }
  }, [...deps, tick])
  return { data, error, loading, reload: () => setTick((value) => value + 1) }
}

function useDebouncedValue<T>(value: T, delay = 250) {
  const [debounced, setDebounced] = useState(value)
  useEffect(() => {
    const timer = window.setTimeout(() => setDebounced(value), delay)
    return () => window.clearTimeout(timer)
  }, [value, delay])
  return debounced
}

function Landing() {
  const navigate = useNavigate()
  const { session, refresh } = useSession()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const openDemo = async () => {
    setBusy(true)
    setError('')
    try {
      await post('/demo/open/')
      await refresh()
      navigate('/app')
    } catch (reason) {
      setError((reason as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return <LandingExperience busy={busy} error={error} hasWorkspace={Boolean(session?.workspace)} onOpenDemo={openDemo} />
}

function LegacyLanding() {
  const navigate = useNavigate()
  const { session, refresh } = useSession()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const openDemo = async () => {
    setBusy(true)
    setError('')
    try {
      await post('/demo/open/')
      await refresh()
      navigate('/app')
    } catch (reason) {
      setError((reason as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return <main className="landing">
    <nav className="landing-nav"><Brand /><div><a href="#capabilities">Возможности</a><a href="#workflow">Как работает</a><a href="/app" className="button ghost">Войти</a></div></nav>
    <section className="hero">
      <div className="hero-copy"><span className="eyebrow">Координация маршрутов пациентов</span><h1>Следующий шаг всегда под контролем</h1><p>МедМаршрут объединяет маршруты, записи, звонки и задачи координатора в спокойном рабочем интерфейсе. Без клинических решений — только прозрачная организация процесса.</p><div className="hero-actions"><button className="button primary large" onClick={openDemo} disabled={busy}>{busy ? 'Готовим демо…' : session?.workspace ? 'Продолжить демо' : 'Открыть демо'}<ArrowRight size={18} /></button><a className="button secondary large" href="#workflow">Посмотреть процесс</a></div>{error && <p className="inline-error">{error}</p>}<div className="trust"><span><ShieldCheck />Изолированные демоданные</span><span><Check />5 понятных сценариев</span><span><Activity />Объяснимый приоритет</span></div></div>
      <ProductPreview />
    </section>
    <section className="landing-section" id="capabilities"><span className="section-kicker">Рабочий контур</span><h2>Всё необходимое координатору — без визуального шума</h2><div className="features"><div><PhoneCall /><h3>Помощник звонка</h3><p>Готовый организационный сценарий, фиксация результата и задача перезвона.</p></div><div><ListTodo /><h3>Очередь действий</h3><p>Сроки, отмены, неявки и документы собраны в понятном приоритете.</p></div><div><CalendarDays /><h3>Безопасная запись</h3><p>Система проверяет слот и параллельные изменения перед сохранением.</p></div></div></section>
    <section className="workflow-section" id="workflow"><div><span className="section-kicker">Пользовательский путь</span><h2>От сигнала до следующего действия</h2></div><ol><li><b>01</b><span><strong>Увидеть приоритет</strong><small>Причина внимания отображается рядом со сроком.</small></span></li><li><b>02</b><span><strong>Открыть маршрут</strong><small>Шаги, задачи и документы доступны в одной карточке.</small></span></li><li><b>03</b><span><strong>Зафиксировать результат</strong><small>Запись или повторный звонок попадает в историю.</small></span></li></ol></section>
    <footer><Brand /><span>Самостоятельный демонстрационный продукт · данные синтетические</span></footer>
  </main>
}

function ProductPreview() {
  const people = ['Анна Лебедева', 'Марина Соколова', 'Ольга Белова']
  return <div className="product-preview" aria-label="Пример рабочего интерфейса"><div className="preview-sidebar"><Brand /><span className="active"><LayoutDashboard />Обзор</span><span><RouteIcon />Маршруты</span><span><ListTodo />Задачи</span></div><div className="preview-work"><div className="preview-search"><Search />Поиск по пациентам</div><h3>Рабочий день</h3><div className="preview-metrics"><b>5<small>сценариев</small></b><b>2<small>требуют внимания</small></b><b>1<small>звонок сегодня</small></b></div>{people.map((person, index) => <div className={index === 0 ? 'preview-row selected' : 'preview-row'} key={person}><span className="avatar">{initials(person)}</span><b>{person}<small>P00{index + 1}</small></b><span>{index === 0 ? 'Повторная запись' : 'Подтвердить визит'}</span><time>{index === 2 ? '12 октября' : 'Сегодня'}</time></div>)}</div></div>
}

const mainNav = [
  ['/app', 'Главная', LayoutDashboard],
  ['/app/patients', 'Все пациенты', Users],
  ['/app/tasks', 'Задачи', ListTodo],
] as const

function AppShell({ children }: { children: ReactNode }) {
  const { session, refresh } = useSession()
  const navigate = useNavigate()
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const submitSearch = (event: FormEvent) => {
    event.preventDefault()
    navigate(`/app/patients?search=${encodeURIComponent(query.trim())}`)
  }
  const logout = async () => {
    await post('/auth/logout/')
    await refresh()
    navigate('/')
  }
  const userName = session?.user?.name ?? 'Гость демо'
  return <div className="shell">
    <aside className={open ? 'sidebar open' : 'sidebar'}>
      <div className="sidebar-top"><Brand subtitle={session?.workspace?.kind === 'demo' ? 'ДЕМО · 5 пациентов' : 'Рабочее пространство'} /><button className="icon-button close-menu" onClick={() => setOpen(false)} aria-label="Закрыть меню"><X /></button></div>
      <nav className="primary-nav">{mainNav.map(([url, label, Icon]) => <NavLink key={url} to={url} end={url === '/app'} onClick={() => setOpen(false)}><Icon />{label}</NavLink>)}</nav>
      <nav className="secondary-nav"><button onClick={logout}><LogOut />Выйти</button></nav>
    </aside>
    {open && <button className="backdrop" onClick={() => setOpen(false)} aria-label="Закрыть меню" />}
    <div className="content">
      <header className="topbar"><button className="icon-button menu" onClick={() => setOpen(true)} aria-label="Открыть меню"><Menu /></button><form className="global-search" onSubmit={submitSearch}><Search /><label className="sr-only" htmlFor="global-search">Поиск</label><input id="global-search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Поиск по пациентам, задачам, коду…" /></form><NavLink className="top-user" to="/app/settings"><span className="avatar">{initials(userName)}</span><span><b>{userName}</b><small>{session?.authenticated ? 'Сотрудник' : 'Деморежим'}</small></span><ChevronDown /></NavLink></header>
      <main className="page">{children}</main>
    </div>
  </div>
}

function Dashboard() {
  const { session } = useSession()
  const today = session?.workspace?.demo_date ?? new Date().toISOString().slice(0, 10)
  const searchRef = useRef<HTMLInputElement>(null)
  const { data, error, reload } = useLoad<DashboardData>(() => api('/dashboard/'))
  if (error) return <ErrorState error={error} retry={reload} />
  if (!data) return <Loading />
  return <div className="dashboard-home">
    <PageHead title="Рабочий день" text="Найдите пациента, оцените организационный приоритет и перейдите к следующему действию." date={today} action={<div className="dashboard-actions"><button className="button secondary" onClick={() => searchRef.current?.focus()}><Search />Найти пациента</button><NavLink className="button primary" to="/app/patients/new"><UserPlus />Зарегистрировать пациента</NavLink></div>} />
    <DashboardPatientSearch inputRef={searchRef} />
    <section className="dashboard-priorities" aria-labelledby="priority-title"><div className="section-heading"><div><span className="section-kicker">Организационная очередь</span><h2 id="priority-title">Приоритеты пациентов</h2></div><p>Уровень рассчитывается по срокам и текущим задачам, без медицинской оценки.</p></div><div className="priority-card-grid">{([
      ['high', 'Высокий', 'Нужно организационное действие'],
      ['medium', 'Средний', 'Срок приближается'],
      ['low', 'Низкий', 'Маршрут идёт по плану'],
    ] as const).map(([key, label, description]) => <NavLink className={`home-priority-card ${key}`} to={`/app/patients?priority=${key}&sort=priority`} key={key}><span>{label}</span><strong>{data.summary.priority_counts[key]}</strong><small>{description}</small></NavLink>)}</div></section>
    <section className="capability-grid" aria-label="Возможности МедМаршрута"><article><RouteIcon /><div><h3>Маршруты пациентов</h3><p>Этапы, сроки, записи и подтверждения собраны в одной карточке.</p></div></article><article><PhoneCall /><div><h3>Помощник координатора</h3><p>Проверенный шаблон звонка и фиксация результата контакта.</p></div></article><article><ClipboardCheck /><div><h3>Контроль завершения</h3><p>Маршрут закрывается только после обязательных этапов и подтверждений.</p></div></article></section>
    <section className="dashboard-facts" aria-label="Фактические показатели"><span><b>{data.summary.patients}</b> пациентов</span><span><b>{data.summary.active}</b> маршрутов в работе</span><span><b>{data.summary.tasks_due}</b> задач к текущей дате</span><span><b>{data.summary.completed}</b> завершённых маршрутов</span></section>
  </div>
}

function DashboardPatientSearch({ inputRef }: { inputRef: RefObject<HTMLInputElement | null> }) {
  const [search, setSearch] = useState('')
  const [focused, setFocused] = useState(false)
  const query = useDebouncedValue(search.trim())
  const { data, error, loading } = useLoad<PatientPageResult>(
    () => query.length >= 2 ? api(`/patients/?search=${encodeURIComponent(query)}&sort=priority&page_size=6`) : Promise.resolve({ results: [], count: 0, page: 1, page_size: 6, total_pages: 0 }),
    [query],
  )
  const showResults = focused && search.trim().length >= 2
  return <section className="home-patient-search"><label><Search /><span className="sr-only">Найти пациента</span><input ref={inputRef} value={search} onChange={(event) => setSearch(event.target.value)} onFocus={() => setFocused(true)} onBlur={() => window.setTimeout(() => setFocused(false), 120)} placeholder="Введите ФИО или код пациента" autoComplete="off" /></label>{showResults && <div className="home-search-results" role="listbox" aria-label="Результаты поиска">{error ? <p className="home-search-message">{error}</p> : loading || query !== search.trim() ? <p className="home-search-message">Ищем…</p> : data?.results.length ? data.results.map((patient) => <NavLink role="option" to={`/app/patients/${patient.id}${patient.operational.route_id ? `?route=${patient.operational.route_id}` : ''}`} key={patient.id}><span className="avatar patient-avatar">{initials(patient.full_name)}</span><span><b>{patient.full_name}</b><small>{patient.code} · {patient.operational.status_label}</small></span><span><b>{patient.operational.next_step?.title ?? 'Открыть карточку'}</b><small>{patient.operational.priority.label} приоритет</small></span></NavLink>) : <div className="home-search-empty"><b>Пациенты не найдены</b><p>Проверьте запрос или зарегистрируйте нового пациента.</p><NavLink className="button secondary" to="/app/patients/new">Зарегистрировать пациента</NavLink></div>}</div>}</section>
}

function PageHead({ title, text, eyebrow, date, action }: { title: string; text?: string; eyebrow?: string; date?: string; action?: ReactNode }) {
  return <div className="page-head"><div>{eyebrow && <span className="section-kicker">{eyebrow}</span>}<div className="title-line"><h1>{title}</h1>{date && <span className="head-date"><CalendarDays />{formatDate(date)}</span>}</div>{text && <p>{text}</p>}</div>{action}</div>
}

function duePresentation(row: RouteRow, today: string) {
  const overdue = isoDay(row.due_date) < today && row.status !== 'completed'
  const dueToday = isoDay(row.due_date) === today && row.status !== 'completed'
  return { overdue, dueToday, label: overdue ? 'Просрочен' : dueToday ? 'Сегодня' : formatDate(row.due_date) }
}

function RouteTable({ rows }: { rows: RouteRow[] }) {
  const { session } = useSession()
  const today = session?.workspace?.demo_date ?? new Date().toISOString().slice(0, 10)
  const navigate = useNavigate()
  const choose = (row: RouteRow) => navigate(`/app/patients/${row.patient_id}?route=${row.id}`)
  const onRowKey = (event: KeyboardEvent<HTMLTableRowElement>, row: RouteRow) => {
    if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); choose(row) }
  }
  return <div className="table-wrap"><table className="route-table"><thead><tr><th>Пациент</th><th>Следующий шаг</th><th>Срок</th><th>Ответственный</th><th><span className="sr-only">Открыть</span></th></tr></thead><tbody>{rows.map((row) => {
    const due = duePresentation(row, today)
    return <tr key={row.id} tabIndex={0} aria-label={`Открыть карточку ${row.patient_name}`} onClick={() => choose(row)} onKeyDown={(event) => onRowKey(event, row)}><td data-label="Пациент"><div className="patient-cell"><span className="avatar patient-avatar">{initials(row.patient_name)}</span><span><b>{row.patient_name}</b><small>{row.patient_code} · {row.study_type}</small></span></div></td><td data-label="Следующий шаг"><div className="step-cell"><span className="cell-icon">{row.attention_reason === 'no_document' ? <FileText /> : row.attention_reason === 'cancelled' || row.attention_reason === 'missed' ? <Phone /> : <ClipboardCheck />}</span><span><b>{row.next_step?.title ?? 'Все шаги выполнены'}</b><small>{row.attention_label || row.status_label}</small></span></div></td><td data-label="Срок"><span className={due.overdue ? 'due overdue' : due.dueToday ? 'due today' : 'due'}><b>{due.label}</b>{(due.overdue || due.dueToday) && <small>{formatDate(row.due_date)}</small>}</span></td><td data-label="Ответственный"><div className="assignee-cell"><span className="avatar tiny">{row.assignee_name ? initials(row.assignee_name) : '—'}</span><span><b>{row.assignee_name ?? 'Не назначен'}</b><small>{row.assignee_name ? 'Координатор' : 'Требуется действие'}</small></span></div></td><td><button className="row-open" onClick={(event) => { event.stopPropagation(); choose(row) }} aria-label={`Открыть карточку ${row.patient_name}`}><ChevronRight /></button></td></tr>
  })}</tbody></table></div>
}

function PatientDrawer({ routeId, onClose }: { routeId: number; onClose: () => void }) {
  const navigate = useNavigate()
  const { data: route, error, reload } = useLoad<RouteDetail>(() => api(`/routes/${routeId}/`), [routeId])
  const [tab, setTab] = useState<'route' | 'tasks' | 'files' | 'notes'>('route')
  useEffect(() => setTab('route'), [routeId])
  return <aside className="patient-drawer" aria-label="Карточка пациента"><div className="drawer-mobile-head"><button className="icon-button" onClick={onClose}><ArrowLeft /><span>Назад</span></button></div>{error ? <ErrorState error={error} retry={reload} /> : !route ? <Loading /> : <><header className="patient-header"><span className="avatar patient-large">{initials(route.patient_name)}</span><div><h2>{route.patient_name}</h2><p>{route.patient_code} · {ageFromBirthDate(route.birth_date)} лет · {route.study_type}</p></div><button className="icon-button drawer-close" onClick={onClose} aria-label="Закрыть карточку"><X /></button></header><div className="patient-quick"><span><RouteIcon />{route.status_label}</span>{route.assignee_name && <span><UserRound />{route.assignee_name}</span>}</div><div className="drawer-tabs" role="tablist">{([['route', 'Маршрут'], ['tasks', 'Задачи'], ['files', 'Файлы'], ['notes', 'Заметки']] as const).map(([value, label]) => <button role="tab" aria-selected={tab === value} className={tab === value ? 'active' : ''} onClick={() => setTab(value)} key={value}>{label}{value === 'tasks' && route.tasks.filter((task) => task.status === 'open').length > 0 && <span>{route.tasks.filter((task) => task.status === 'open').length}</span>}</button>)}</div><div className="drawer-body">{tab === 'route' && <DrawerRoute route={route} onOpen={() => navigate(`/app/routes/${route.id}`)} />}{tab === 'tasks' && <DrawerTasks route={route} />}{tab === 'files' && <DrawerFiles route={route} />}{tab === 'notes' && <DrawerNotes route={route} />}</div></>}</aside>
}

function DrawerRoute({ route, onOpen }: { route: RouteDetail; onOpen: () => void }) {
  const currentIndex = Math.max(0, route.steps.findIndex((step) => step.status !== 'completed'))
  const appointments = route.steps.flatMap((step) => step.appointments.filter((item) => item.status === 'scheduled'))
  return <><div className="drawer-section-title"><div><h3>Текущий маршрут</h3><p>{route.steps.filter((step) => step.status === 'completed').length} из {route.steps.length} этапов</p></div><span>{route.status_label}</span></div><div className="route-progress">{route.steps.map((step, index) => <div className={step.status === 'completed' ? 'progress-step completed' : index === currentIndex ? 'progress-step current' : 'progress-step future'} key={step.id}><span className="progress-dot">{step.status === 'completed' ? <Check /> : index + 1}</span><div><b>{step.title}</b><small>{step.status === 'completed' ? `Выполнен · ${formatDate(step.completed_at, true)}` : index === currentIndex ? 'Текущий этап' : `Срок · ${formatDate(step.due_date)}`}</small>{index === currentIndex && <div className="next-action"><CalendarDays /><span><b>{step.service_name}</b><small>{route.attention_label || 'Готов к следующему действию'}</small></span><ChevronRight /></div>}</div></div>)}</div>{route.next_step && <button className="button primary drawer-action" onClick={onOpen}><CalendarDays />Подобрать время</button>}<div className="upcoming"><div className="drawer-section-title"><h3>Ближайшие даты</h3><button onClick={onOpen}>Все действия<ArrowRight /></button></div>{appointments.length ? appointments.slice(0, 3).map((appointment) => <div className="upcoming-row" key={appointment.id}><i /><span><b>{formatDate(appointment.slot.starts_at, true)}</b><small>{appointment.slot.facility_name}</small></span></div>) : route.tasks.filter((task) => task.status === 'open').slice(0, 3).map((task) => <div className="upcoming-row" key={task.id}><i /><span><b>{formatDate(task.due_at, true)}</b><small>{task.title}</small></span></div>)}{!appointments.length && !route.tasks.some((task) => task.status === 'open') && <p className="drawer-empty">Ближайших записей и задач нет.</p>}</div></>
}

function DrawerTasks({ route }: { route: RouteDetail }) {
  return <div className="drawer-list"><h3>Задачи по маршруту</h3>{route.tasks.length ? route.tasks.map((task) => <div key={task.id}><span className={task.status === 'done' ? 'mini-status done' : 'mini-status'}>{task.status === 'done' ? <Check /> : <Clock3 />}</span><span><b>{task.title}</b><small>{formatDate(task.due_at, true)} · {task.assignee_name ?? 'Без ответственного'}</small></span></div>) : <Empty text="Задач нет" />}</div>
}

function DrawerFiles({ route }: { route: RouteDetail }) {
  const files = route.steps.flatMap((step) => step.documents.map((document) => ({ ...document, step: step.title })))
  return <div className="drawer-list"><h3>Документы маршрута</h3>{files.length ? files.map((file) => <div key={file.id}><span className="mini-status"><FileText /></span><span><b>{file.label}</b><small>{file.step}</small></span></div>) : <Empty text="Документов пока нет" />}</div>
}

function DrawerNotes({ route }: { route: RouteDetail }) {
  return <div className="drawer-list"><h3>Заметки</h3>{route.comments.length ? route.comments.map((comment) => <div key={comment.id}><span className="mini-status"><MessageSquareText /></span><span><b>{comment.body}</b><small>{comment.author} · {formatDate(comment.created_at, true)}</small></span></div>) : <Empty text="Заметок пока нет" />}</div>
}

function PatientsPage() {
  const location = useLocation()
  const [params, setParams] = useSearchParams()
  const searchParam = params.get('search') ?? ''
  const [search, setSearch] = useState(searchParam)
  const debouncedSearch = useDebouncedValue(search.trim())
  const status = params.get('status') ?? 'all'
  const priority = params.get('priority') ?? 'all'
  const sort = params.get('sort') ?? 'alpha'
  const page = Math.max(1, Number(params.get('page')) || 1)
  useEffect(() => setSearch(searchParam), [searchParam])
  useEffect(() => {
    if (debouncedSearch === searchParam) return
    const next = new URLSearchParams(params)
    debouncedSearch ? next.set('search', debouncedSearch) : next.delete('search')
    next.delete('page')
    setParams(next, { replace: true })
  }, [debouncedSearch, params, searchParam, setParams])
  const setFilter = (name: string, value: string) => {
    const next = new URLSearchParams(params)
    value === 'all' || (name === 'sort' && value === 'alpha') ? next.delete(name) : next.set(name, value)
    next.delete('page')
    setParams(next)
  }
  const setPage = (value: number) => {
    const next = new URLSearchParams(params)
    value <= 1 ? next.delete('page') : next.set('page', String(value))
    setParams(next)
  }
  const apiParams = new URLSearchParams({ registry: '1', page: String(page), page_size: '10', sort, status, priority })
  if (searchParam) apiParams.set('search', searchParam)
  const query = apiParams.toString()
  const { data, error, loading, reload } = useLoad<PatientPageResult>(() => api(`/patients/?${query}`), [query])
  const statuses = data?.facets?.statuses
  const priorities = data?.facets?.priorities
  const statusOptions = [
    ['all', 'Все', data?.count ?? 0],
    ['active', 'Активные', statuses?.active ?? 0],
    ['attention', 'Требуют внимания', statuses?.attention ?? 0],
    ['completed', 'Завершённые', statuses?.completed ?? 0],
  ] as const
  return <>
    <PageHead eyebrow="Единый реестр" title="Все пациенты" text="Одна строка на пациента: текущий статус, ближайшее действие, срок и организационный приоритет." action={<NavLink className="button primary" to="/app/patients/new"><UserPlus />Зарегистрировать пациента</NavLink>} />
    <section className="registry-toolbar"><label className="search field-search"><Search /><span className="sr-only">Поиск пациента</span><input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="ФИО или код пациента" /></label><label><span>Сортировка</span><select aria-label="Сортировка пациентов" value={sort} onChange={(event) => setFilter('sort', event.target.value)}><option value="alpha">По алфавиту</option><option value="deadline">По ближайшему сроку</option><option value="priority">По приоритету</option></select></label><label><span>Приоритет</span><select aria-label="Приоритет пациентов" value={priority} onChange={(event) => setFilter('priority', event.target.value)}><option value="all">Все приоритеты</option>{(['high', 'medium', 'low'] as const).map((value) => ((priorities?.[value] ?? 0) > 0 || priority === value) && <option value={value} key={value}>{value === 'high' ? 'Высокий' : value === 'medium' ? 'Средний' : 'Низкий'} · {priorities?.[value] ?? 0}</option>)}</select></label></section>
    <div className="registry-status-tabs" role="tablist" aria-label="Статус пациентов">{statusOptions.map(([value, label, count]) => (value === 'all' || count > 0 || status === value) && <button role="tab" aria-selected={status === value} className={status === value ? 'active' : ''} onClick={() => setFilter('status', value)} key={value}>{label}<span>{count}</span></button>)}</div>
    <div className="registry-result-head"><div><b>{loading ? 'Обновляем реестр…' : `${data?.count ?? 0} пациентов`}</b><span>{searchParam ? `По запросу «${searchParam}»` : 'Пациенты текущего рабочего пространства'}</span></div></div>
    <section className="patient-registry" aria-label="Реестр пациентов">{error ? <ErrorState error={error} retry={reload} /> : loading || !data ? <Loading /> : data.results.length ? data.results.map((patient) => <PatientRegistryRow key={patient.id} patient={patient} returnSearch={location.search} />) : <Empty text="Пациенты не найдены" detail="Измените запрос или зарегистрируйте нового пациента." />}</section>
    {!loading && data && data.total_pages > 1 && <div className="registry-pagination"><button className="button secondary" disabled={data.page <= 1} onClick={() => setPage(data.page - 1)}>Предыдущая страница</button><span>Страница {data.page} из {data.total_pages}</span><button className="button secondary" disabled={data.page >= data.total_pages} onClick={() => setPage(data.page + 1)}>Следующая страница</button></div>}
  </>
}

function PatientRegistryRow({ patient, returnSearch }: { patient: Patient; returnSearch: string }) {
  const route = patient.current_route
  const info = patient.operational
  const routeId = info.route_id ?? route?.id
  return <article className="patient-registry-row">
    <div className="patient-registry-person"><span className="avatar patient-avatar">{initials(patient.full_name)}</span><div><h2>{patient.full_name}</h2><p>{patient.code} · {ageFromBirthDate(patient.birth_date)} лет</p></div></div>
    <div><small>Статус</small><span className={`registry-status ${info.status}`}>{info.status_label}</span></div>
    <div><small>Следующее действие</small><strong>{info.next_step?.title ?? (route ? 'Все обязательные этапы выполнены' : 'Создать утверждённый маршрут')}</strong><span>{info.priority.reason}</span></div>
    <div><small>Ближайший срок</small><strong>{info.due_date ? formatDate(info.due_date) : 'Нет срока'}</strong></div>
    <div><small>Приоритет</small><span className={`patient-priority ${info.priority.category}`}>{info.priority.label}</span></div>
    <NavLink className="button secondary" state={{ registrySearch: returnSearch }} to={`/app/patients/${patient.id}${routeId ? `?route=${routeId}` : ''}`}>Открыть</NavLink>
  </article>
}

function PatientCreatePage() {
  const navigate = useNavigate()
  const [fullName, setFullName] = useState('')
  const [birthDate, setBirthDate] = useState('')
  const [state, setState] = useState({ busy: false, error: '' })
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setState({ busy: true, error: '' })
    try {
      const patient = await post<Patient>('/patients/', { full_name: fullName, birth_date: birthDate })
      navigate(`/app/patients/${patient.id}`)
    } catch (reason) {
      setState({ busy: false, error: (reason as Error).message })
    }
  }
  return <div className="patient-create-page">
    <NavLink to="/app/patients" className="back"><ArrowLeft />К реестру пациентов</NavLink>
    <section className="panel patient-create-card">
      <span className="section-kicker">Регистрация</span><h1>Новый пациент</h1><p>Для демоверсии достаточно ФИО и даты рождения. Внутренний идентификатор создаётся автоматически.</p>
      <form onSubmit={submit} className="patient-create-form">
        <label>ФИО<input required minLength={5} maxLength={180} autoComplete="name" value={fullName} onChange={(event) => setFullName(event.target.value)} placeholder="Например, Алиса Сергеевна Тестова" /></label>
        <label>Дата рождения<input required type="date" value={birthDate} onChange={(event) => setBirthDate(event.target.value)} /></label>
        <div className="registration-note"><ShieldCheck /><span><b>Проверка дублей включена</b><small>Совпадение ФИО и даты рождения будет отклонено.</small></span></div>
        <button disabled={state.busy} className="button primary" type="submit">{state.busy ? 'Регистрируем…' : 'Зарегистрировать пациента'}</button>
        {state.error && <p className="form-message error" role="alert">{state.error}</p>}
      </form>
    </section>
  </div>
}

function PatientPage() {
  const { session } = useSession()
  const { id } = useParams()
  const location = useLocation()
  const [params, setParams] = useSearchParams()
  const { data: patient, error, reload } = useLoad<Patient>(() => api(`/patients/${id}/`), [id])
  const routeParam = Number(params.get('route')) || null
  if (error) return <ErrorState error={error} retry={reload} />
  if (!patient) return <Loading rows={7} />
  const routes = patient.routes ?? []
  const selectedRouteId = routes.some((route) => route.id === routeParam) ? routeParam : (patient.current_route?.id ?? routes[0]?.id ?? null)
  const selectRoute = (routeId: number) => setParams({ route: String(routeId) })
  const registrySearch = (location.state as { registrySearch?: string } | null)?.registrySearch ?? ''
  return <>
    <NavLink to={`/app/patients${registrySearch}`} className="back"><ArrowLeft />Вернуться ко всем пациентам</NavLink>
    <header className="patient-page-head">
      <div className="patient-page-person"><span className="avatar patient-large">{initials(patient.full_name)}</span><div><span>{patient.code} · {ageFromBirthDate(patient.birth_date)} лет</span><h1>{patient.full_name}</h1><p>Дата рождения: {formatDate(patient.birth_date)}</p></div></div>
      {patient.current_route ? <div className="patient-page-summary"><span className={`registry-status ${patient.current_route.status}`}>{patient.current_route.status_label}</span><div><small>Ответственный</small><strong>{patient.current_route.assignee_name ?? 'Не назначен'}</strong></div><div><small>Ближайший срок</small><strong>{formatDate(patient.current_route.due_date)}</strong></div><div><small>Главное действие</small><strong>{patient.current_route.next_step?.title ?? 'Маршрут завершён'}</strong></div></div> : <span className="registry-status none">Маршрут не создан</span>}
    </header>
    <div className="patient-route-switcher">
      <div>{routes.map((route) => <button className={route.id === selectedRouteId ? 'active' : ''} onClick={() => selectRoute(route.id)} key={route.id}><span>{route.study_type}</span><small>{route.status_label} · {formatDate(route.due_date)}</small></button>)}</div>
      <CreateRouteControl patientId={patient.id} hasRoutes={routes.length > 0} onCreated={(routeId) => { reload(); selectRoute(routeId) }} />
    </div>
    {canUseAi(session) && <AiStudyWorkflow key={patient.id} patientId={patient.id} />}
    {selectedRouteId ? <PatientRouteWorkspace routeId={selectedRouteId} onPatientReload={reload} /> : <section className="panel patient-no-route"><RouteIcon /><h2>У пациента пока нет маршрута</h2><p>В деморежиме можно выбрать только заранее утверждённый синтетический план.</p></section>}
  </>
}

function CreateRouteControl({ patientId, hasRoutes, onCreated }: { patientId: number; hasRoutes: boolean; onCreated: (routeId: number) => void }) {
  const { data: plans } = useLoad<RoutePlan[]>(() => api('/route-plans/'))
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  if (!plans?.length) return null
  const plan = plans[0]
  const create = async () => {
    setBusy(true); setError('')
    try { const route = await post<RouteDetail>(`/patients/${patientId}/routes/`, { plan_id: plan.id }); onCreated(route.id); setOpen(false) }
    catch (reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }
  return <div className="route-create-control"><button className="button secondary" onClick={() => setOpen(!open)}><RouteIcon />{hasRoutes ? 'Добавить демо-маршрут' : 'Создать демо-маршрут'}</button>{open && <div className="route-plan-popover"><b>{plan.title}</b><p>{plan.description}</p><ol>{plan.steps.map((step) => <li key={step.title}>{step.title}<small>срок через {step.due_in_days} дн.</small></li>)}</ol><button disabled={busy} className="button primary" onClick={create}>{busy ? 'Создаём…' : 'Применить утверждённый план'}</button>{error && <p className="form-message error" role="alert">{error}</p>}</div>}</div>
}

function PatientRouteWorkspace({ routeId, onPatientReload }: { routeId: number; onPatientReload: () => void }) {
  const { session } = useSession()
  const { data: route, error, reload } = useLoad<RouteDetail>(() => api(`/routes/${routeId}/`), [routeId])
  const { data: employees } = useLoad<Employee[]>(() => api('/employees/'))
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  if (error) return <ErrorState error={error} retry={reload} />
  if (!route) return <Loading rows={7} />
  const act = async (fn: () => Promise<unknown>, success: string) => {
    setBusy(true); setMessage('')
    try { await fn(); setMessage(success); reload(); onPatientReload() } catch (reason) { setMessage((reason as Error).message) }
    finally { setBusy(false) }
  }
  const currentStepIndex = route.steps.findIndex((step) => step.status !== 'completed')
  return <>
    <section className="route-context-strip"><div><small>Маршрут</small><strong>{route.study_type}</strong></div><div><small>Ответственный</small><strong>{route.assignee_name ?? 'Не назначен'}</strong></div><div><small>Следующее действие</small><strong>{route.next_step?.title ?? 'Все этапы выполнены'}</strong></div><PriorityBadge priority={route.priority} /></section>
    {message && <div className={message.includes('Не ') || message.includes('нельзя') ? 'notice error-notice' : 'notice'}>{message}</div>}
    <div className="detail-grid patient-workspace-grid"><div className="detail-main">
      <section className="panel"><PanelHead title="Маршрут пациента" />{route.status === 'draft' && <button disabled={busy} className="button primary" onClick={() => act(() => post(`/routes/${route.id}/confirm/`), 'Маршрут подтверждён')}>Подтвердить маршрут</button>}<div className="timeline">{route.steps.map((step, index) => <StepCard key={step.id} step={step} index={index} routeStatus={route.status} isCurrent={index === currentStepIndex} onDone={() => act(() => post(`/steps/${step.id}/complete/`), 'Шаг выполнен')} onDocument={() => act(() => post(`/steps/${step.id}/documents/`, { label: 'Синтетическое подтверждение' }), 'Подтверждение добавлено')} onBook={() => { reload(); onPatientReload() }} />)}</div></section>
      <div className="patient-secondary-sections">
        {canUseAi(session) && <AiExtractionAction key={route.study_id} studyId={route.study_id} source={route.conclusion} />}
        <CollapsibleCard label="Документы" meta={`${route.steps.reduce((total, step) => total + step.documents.length, 0)} файлов`}><DocumentsPanel route={route} onSaved={reload} /></CollapsibleCard>
        <CollapsibleCard label="Заключение специалиста" meta="Синтетические данные"><section className="panel"><PanelHead title="Заключение специалиста" /><div className="clinical-note"><ShieldCheck /><p>{route.conclusion}</p></div><small className="muted">МедМаршрут не интерпретирует заключение и не формирует назначения.</small></section></CollapsibleCard>
        <CollapsibleCard label="Контакты" meta={`${route.contacts.length} записей`}><ContactHistory contacts={route.contacts} /></CollapsibleCard>
        <CollapsibleCard label="История действий" meta={`${route.events.length} событий`}><section className="panel"><PanelHead title="История действий" /><div className="history">{route.events.map((event) => <div key={event.id}><i /><div><b>{event.message}</b><span>{event.author} · {formatDate(event.occurred_at, true)}</span></div></div>)}</div></section></CollapsibleCard>
      </div>
    </div><aside className="detail-side">
      {canUseAi(session) && <section className="panel"><h2>ИИ-помощник</h2><AiScriptAction key={route.id} routeId={route.id} /></section>}
      <section className="panel sticky"><div className="assistant-title"><span><PhoneCall /></span><div><small>Помощник координатора</small><h2>{route.call_assistant.scenario}</h2></div></div><span className={`assistant-source ${route.call_assistant.source}`}>{route.call_assistant.review_required ? 'Черновик ИИ · требуется проверка' : 'Проверенный шаблонный сценарий'}</span><p><b>Причина контакта:</b> {route.call_assistant.goal}</p>{route.call_assistant.next_task && <div className="assistant-next-task"><Clock3 /><span><small>Следующая задача</small><b>{route.call_assistant.next_task.title}</b><time>{formatDate(route.call_assistant.next_task.due_at, true)}</time></span></div>}<div className="script"><small>Начало разговора</small><p>{route.call_assistant.opening}</p><small>Уточнить</small><ul>{route.call_assistant.questions.map((question) => <li key={question}>{question}</li>)}</ul><small>Предложение</small><p>{route.call_assistant.offer}</p></div><CallResult routeId={route.id} onSaved={reload} /><p className="disclaimer">{route.call_assistant.disclaimer}</p></section>
      <section className="panel"><h2>Ответственный</h2><select value={route.assignee ?? ''} onChange={(event) => act(() => post(`/routes/${route.id}/assign/`, { employee_id: Number(event.target.value) }), 'Ответственный назначен')}><option value="">Не назначен</option>{employees?.map((employee) => <option key={employee.id} value={employee.id}>{employee.full_name}</option>)}</select></section>
      <CollapsibleCard label="Добавить комментарий"><section className="panel"><PanelHead title="Комментарий" /><CommentForm routeId={route.id} onSaved={reload} /></section></CollapsibleCard>
    </aside></div>
  </>
}

function CollapsibleCard({ label, meta, children }: { label: string; meta?: string; children: ReactNode }) {
  return <details className="panel collapsible-card"><summary><span><b>{label}</b>{meta && <small>{meta}</small>}</span><ChevronDown /></summary><div className="collapsible-content">{children}</div></details>
}

function DocumentsPanel({ route, onSaved }: { route: RouteDetail; onSaved: () => void }) {
  const [stepId, setStepId] = useState(String(route.next_step?.id ?? route.steps[0]?.id ?? ''))
  const [kind, setKind] = useState('result')
  const [label, setLabel] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [state, setState] = useState({ busy: false, message: '', error: false })
  const documents = route.steps.flatMap((step) => step.documents.map((document) => ({ ...document, stepTitle: step.title })))
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (!file || !stepId) return
    setState({ busy: true, message: 'Загружаем…', error: false })
    const body = new FormData(); body.set('label', label); body.set('kind', kind); body.set('file', file)
    try { await api(`/steps/${stepId}/documents/`, { method: 'POST', body }); setState({ busy: false, message: 'Синтетический документ добавлен', error: false }); setLabel(''); setFile(null); onSaved() }
    catch (reason) { setState({ busy: false, message: (reason as Error).message, error: true }) }
  }
  return <section className="panel documents-panel"><PanelHead title="Документы" /><div className="document-categories"><span><FileText />Заключение специалиста доступно ниже</span>{documents.map((document) => <article key={document.id}><span><FolderOpen /></span><div><b>{document.label}</b><small>{document.kind_label} · {document.stepTitle}{document.size ? ` · ${Math.ceil(document.size / 1024)} КБ` : ''}</small></div>{document.download_url ? <a className="button ghost small" href={document.download_url} target="_blank" rel="noreferrer">Открыть</a> : <span className="document-metadata">Запись без файла</span>}</article>)}</div><form className="document-upload" onSubmit={submit}><h3>Добавить синтетический документ</h3><p>PDF, PNG, JPG или TXT до 1 МБ. Не загружайте реальные медицинские данные.</p><div><label>Этап<select value={stepId} onChange={(event) => setStepId(event.target.value)}>{route.steps.map((step) => <option key={step.id} value={step.id}>{step.title}</option>)}</select></label><label>Тип<select value={kind} onChange={(event) => setKind(event.target.value)}><option value="conclusion">Врачебное заключение</option><option value="referral">Направление</option><option value="result">Результат исследования</option><option value="confirmation">Подтверждение этапа</option></select></label></div><label>Название<input value={label} onChange={(event) => setLabel(event.target.value)} placeholder="Например, синтетический результат" /></label><label className="file-input"><Upload /><span>{file?.name ?? 'Выбрать файл'}</span><input required accept=".pdf,.png,.jpg,.jpeg,.txt" type="file" onChange={(event) => setFile(event.target.files?.[0] ?? null)} /></label><button disabled={state.busy || !file} className="button secondary" type="submit">Добавить документ</button>{state.message && <small className={state.error ? 'form-message error' : 'form-message'} role={state.error ? 'alert' : 'status'}>{state.message}</small>}</form></section>
}

function RoutesPage() {
  const [params] = useSearchParams()
  const initialSearch = params.get('search') ?? ''
  const [search, setSearch] = useState(initialSearch)
  const [status, setStatus] = useState('')
  const [attention, setAttention] = useState('')
  const [assignee, setAssignee] = useState('')
  const [selectedId, setSelectedId] = useState<number | null>(null)
  const { data: employees } = useLoad<Employee[]>(() => api('/employees/'))
  const { data, error, reload } = useLoad<RouteRow[]>(() => api(`/routes/?search=${encodeURIComponent(search)}&status=${status}&attention_reason=${attention}&assignee=${assignee}`), [search, status, attention, assignee])
  useEffect(() => setSearch(initialSearch), [initialSearch])
  return <div className="workbench"><div className="workspace-main"><PageHead eyebrow="Единый реестр" title="Маршруты пациентов" text="Следующий шаг, срок и ответственный в одной очереди." /><div className="filter-bar"><label className="search field-search"><Search /><span className="sr-only">Поиск маршрута</span><input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="ФИО, код пациента или UID" /></label><select aria-label="Статус" value={status} onChange={(event) => setStatus(event.target.value)}><option value="">Все статусы</option><option value="draft">Черновики</option><option value="active">В работе</option><option value="completed">Завершены</option></select><select aria-label="Причина внимания" value={attention} onChange={(event) => setAttention(event.target.value)}><option value="">Любая причина</option><option value="overdue">Просрочен</option><option value="cancelled">Отмена</option><option value="missed">Неявка</option><option value="no_slot">Нет слота</option><option value="no_assignee">Нет ответственного</option><option value="no_document">Нет документа</option></select><select aria-label="Ответственный" value={assignee} onChange={(event) => setAssignee(event.target.value)}><option value="">Все сотрудники</option>{employees?.map((employee) => <option value={employee.id} key={employee.id}>{employee.full_name}</option>)}</select></div><section className="queue-surface">{error ? <ErrorState error={error} retry={reload} /> : !data ? <Loading /> : data.length ? <RouteTable rows={data} /> : <Empty text="Маршруты не найдены" detail="Измените поисковый запрос или фильтры." />}</section></div></div>
}

function RouteDetailPage() {
  const { id } = useParams()
  const { session } = useSession()
  const { data: route, error, reload } = useLoad<RouteDetail>(() => api(`/routes/${id}/`), [id])
  const { data: employees } = useLoad<Employee[]>(() => api('/employees/'))
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  if (error) return <ErrorState error={error} retry={reload} />
  if (!route) return <Loading rows={6} />
  const act = async (fn: () => Promise<unknown>, success: string) => {
    setBusy(true)
    setMessage('')
    try { await fn(); setMessage(success); reload() } catch (reason) { setMessage((reason as Error).message) } finally { setBusy(false) }
  }
  const currentStepIndex = route.steps.findIndex((step) => step.status !== 'completed')
  return <><div className="detail-head"><NavLink to="/app/routes" className="back"><ArrowLeft />Все маршруты</NavLink><div><span>{route.patient_code} · {route.study_type}</span><h1>{route.patient_name}</h1><p>Исследование от {formatDate(route.study_date)} · срок маршрута {formatDate(route.due_date)}</p></div><PriorityBadge priority={route.priority} /></div>{message && <div className={message.includes('Не ') || message.includes('нельзя') ? 'notice error-notice' : 'notice'}>{message}</div>}<div className="detail-grid"><div className="detail-main"><section className="panel"><PanelHead title="Маршрут" />{route.status === 'draft' && <button disabled={busy} className="button primary" onClick={() => act(() => post(`/routes/${id}/confirm/`), 'Маршрут подтверждён')}>Подтвердить маршрут</button>}<div className="timeline">{route.steps.map((step, index) => <StepCard key={step.id} step={step} index={index} routeStatus={route.status} isCurrent={index === currentStepIndex} onDone={() => act(() => post(`/steps/${step.id}/complete/`), 'Шаг выполнен')} onDocument={() => act(() => post(`/steps/${step.id}/documents/`, { label: 'Синтетическое подтверждение' }), 'Подтверждение добавлено')} onBook={reload} />)}</div></section><section className="panel"><PanelHead title="Заключение исследования" /><div className="clinical-note"><ShieldCheck /><p>{route.conclusion}</p></div><small className="muted">МедМаршрут не интерпретирует клинические данные и не формирует медицинские рекомендации.</small></section><section className="panel"><PanelHead title="Комментарии" /><CommentForm routeId={route.id} onSaved={reload} />{route.comments.map((comment) => <div className="comment" key={comment.id}><b>{comment.author}</b><p>{comment.body}</p><small>{formatDate(comment.created_at, true)}</small></div>)}</section><ContactHistory contacts={route.contacts} /><section className="panel"><PanelHead title="История действий" /><div className="history">{route.events.map((event) => <div key={event.id}><i /><div><b>{event.message}</b><span>{event.author} · {formatDate(event.occurred_at, true)}</span></div></div>)}</div></section></div><aside className="detail-side">{canUseAi(session) && <section className="panel"><h2>ИИ-помощник</h2><AiScriptAction key={route.id} routeId={route.id} /></section>}<section className="panel sticky"><div className="assistant-title"><span><PhoneCall /></span><div><small>Помощник звонка</small><h2>{route.call_assistant.scenario}</h2></div></div><p>{route.call_assistant.goal}</p><div className="script"><small>Начало разговора</small><p>{route.call_assistant.opening}</p><small>Уточнить</small><ul>{route.call_assistant.questions.map((question) => <li key={question}>{question}</li>)}</ul><small>Предложение</small><p>{route.call_assistant.offer}</p></div><CallResult routeId={route.id} onSaved={reload} /><p className="disclaimer">{route.call_assistant.disclaimer}</p></section><section className="panel"><h2>Ответственный</h2><select value={route.assignee ?? ''} onChange={(event) => act(() => post(`/routes/${id}/assign/`, { employee_id: Number(event.target.value) }), 'Ответственный назначен')}><option value="">Не назначен</option>{employees?.map((employee) => <option key={employee.id} value={employee.id}>{employee.full_name}</option>)}</select></section>{route.patient_code === 'P015' && <section className="panel integrity"><ShieldCheck /><h2>Проверка защиты от дубля</h2><p>Попытка создать второй активный маршрут по тому же исследованию должна быть отклонена.</p><button className="button secondary" onClick={() => act(() => post('/routes/', { study_id: route.study_id }), 'Ошибка: дубль неожиданно создан')}>Проверить ограничение</button></section>}</aside></div></>
}

function ContactHistory({ contacts }: { contacts: ContactResult[] }) {
  return <section className="panel"><PanelHead title="История контактов" />{contacts.length ? <div className="contact-history">{contacts.map((contact) => <article key={contact.id}><div className="contact-history-head"><span className="contact-outcome"><Phone size={14} />{contact.outcome_label}</span><time dateTime={contact.created_at}>{formatDate(contact.created_at, true)}</time></div>{contact.note && <p>{contact.note}</p>}<div className="contact-meta"><span><UserRound size={14} />{contact.employee_name || 'Сотрудник не указан'}</span>{contact.callback_at && <span><Clock3 size={14} />Перезвонить {formatDate(contact.callback_at, true)}</span>}</div></article>)}</div> : <p className="panel-empty">Контактов с пациентом пока не зафиксировано.</p>}</section>
}

function PanelHead({ title, link }: { title: string; link?: string }) {
  return <div className="panel-head"><h2>{title}</h2>{link && <NavLink to={link}>Открыть<ArrowRight /></NavLink>}</div>
}

function PriorityBadge({ priority }: { priority: Priority }) {
  return <span className={`priority ${priority.level}`} title={priority.reason}><i />{priority.label}</span>
}

function StepCard({ step, index, routeStatus, isCurrent, onDone, onDocument, onBook }: { step: RouteDetail['steps'][number]; index: number; routeStatus: string; isCurrent: boolean; onDone: () => void; onDocument: () => void; onBook: () => void }) {
  const [showSlots, setShowSlots] = useState(false)
  const { data: slots, error, reload } = useLoad<Slot[]>(() => api(`/schedule/?service=${step.service}&step=${step.id}&available=1`), [step.service, step.id])
  const [booking, setBooking] = useState(false)
  const [notice, setNotice] = useState('')
  const scheduled = step.appointments.find((appointment) => appointment.status === 'scheduled')
  const previousAppointments = step.appointments.filter((appointment) => ['cancelled', 'missed', 'completed'].includes(appointment.status))
  const canAct = routeStatus === 'active' && isCurrent && step.status !== 'completed'
  const isFuture = routeStatus === 'active' && !isCurrent && step.status !== 'completed'
  const appointmentStatus: Record<string, string> = { cancelled: 'Отменена', missed: 'Неявка', completed: 'Завершена' }
  const book = async (slotId: number) => {
    setBooking(true)
    try { await post(`/steps/${step.id}/book/`, { slot_id: slotId }, { 'Idempotency-Key': crypto.randomUUID() }); setNotice('Запись подтверждена'); setShowSlots(false); reload(); onBook() } catch (reason) { setNotice((reason as Error).message) } finally { setBooking(false) }
  }
  const reportNoSlot = async () => {
    setBooking(true)
    try { await post(`/steps/${step.id}/no-slot/`, {}); setNotice('Создана задача подобрать время в подтверждённом интервале'); onBook() }
    catch (reason) { setNotice((reason as Error).message) }
    finally { setBooking(false) }
  }
  const updateAppointment = async (appointmentId: number, status: 'cancelled' | 'missed') => {
    setBooking(true)
    try { await post(`/appointments/${appointmentId}/status/`, { status, reason: status === 'cancelled' ? 'Отменено координатором' : 'Пациент не пришёл' }); setNotice(status === 'cancelled' ? 'Запись отменена, шаг возвращён в работу' : 'Неявка сохранена, шаг возвращён в работу'); onBook() } catch (reason) { setNotice((reason as Error).message) } finally { setBooking(false) }
  }
  return <article className={`step ${step.status}`}><div className="step-index">{step.status === 'completed' ? <Check /> : index + 1}</div><div className="step-body"><div className="step-top"><div><span>{step.service_name}</span><h3>{step.title}</h3></div><span className="status-chip">{step.status === 'completed' ? 'Выполнен' : step.status === 'scheduled' ? 'Запланирован' : 'Ожидает'}</span></div><div className="step-dates"><span><small>Плановый срок</small><b>{formatDate(step.due_date)}</b></span><span><small>Фактическое выполнение</small><b>{step.completed_at ? formatDate(step.completed_at, true) : 'Не выполнен'}</b></span></div>{scheduled && <div className="appointment"><CalendarDays /><div><b>{formatDate(scheduled.slot.starts_at, true)}</b><span>{scheduled.slot.facility_name} · {scheduled.slot.specialist_name}</span></div></div>}{previousAppointments.length > 0 && <div className="appointment-history"><b>История записей</b>{previousAppointments.map((appointment) => <div key={appointment.id}><span className={`appointment-status ${appointment.status}`}>{appointmentStatus[appointment.status] || appointment.status}</span><span><time dateTime={appointment.slot.starts_at}>{formatDate(appointment.slot.starts_at, true)}</time><small>{appointment.slot.facility_name}{appointment.reason ? ` · ${appointment.reason}` : ''}</small></span></div>)}</div>}{step.documents.map((document) => document.download_url ? <a className="document" href={document.download_url} target="_blank" rel="noreferrer" key={document.id}><FileText />{document.label}</a> : <div className="document" key={document.id}><Check />{document.label}</div>)}{notice && <p className="inline-note" role="status">{notice}</p>}{isFuture && <p className="step-lock"><Clock3 />Сначала завершите предыдущий этап.</p>}{routeStatus === 'draft' && step.status !== 'completed' && <p className="step-lock"><Clock3 />Действия станут доступны после подтверждения маршрута.</p>}<div className="step-actions">{canAct && step.status === 'pending' && <button className="button secondary small" onClick={() => setShowSlots(!showSlots)}>Выбрать слот</button>}{canAct && <button className="button ghost small" onClick={onDone}>Отметить выполненным</button>}{canAct && scheduled && <button disabled={booking} className="button ghost small danger" onClick={() => updateAppointment(scheduled.id, 'cancelled')}>Отменить запись</button>}{canAct && scheduled && <button disabled={booking} className="button ghost small" onClick={() => updateAppointment(scheduled.id, 'missed')}>Отметить неявку</button>}{isFuture && step.status === 'pending' && <button className="button secondary small" disabled>Выбрать слот</button>}{isFuture && <button className="button ghost small" disabled>Отметить выполненным</button>}{routeStatus === 'active' && step.status === 'completed' && step.confirmation_required && !step.documents.length && <button className="button secondary small" onClick={onDocument}>Добавить подтверждение</button>}</div>{canAct && showSlots && <div className="slot-picker"><b>Свободное время</b>{error ? <ErrorState error={error} /> : !slots ? <Loading rows={2} /> : slots.length ? slots.slice(0, 8).map((slot) => <button disabled={booking} onClick={() => book(slot.id)} key={slot.id}><span><b>{formatDate(slot.starts_at, true)}</b><small>{slot.facility_name} · {slot.specialist_name}</small></span><ChevronRight /></button>) : <><Empty text="Свободных слотов в подтверждённом интервале нет" /><button className="button secondary small" disabled={booking} onClick={() => void reportNoSlot()}>Создать задачу подбора времени</button></>}</div>}</div></article>
}

function CommentForm({ routeId, onSaved }: { routeId: number; onSaved: () => void }) {
  const [body, setBody] = useState('')
  const [error, setError] = useState('')
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setError('')
    try { await post(`/routes/${routeId}/comments/`, { body }); setBody(''); onSaved() } catch (reason) { setError((reason as Error).message) }
  }
  return <form className="comment-form" onSubmit={submit}><label className="sr-only" htmlFor="route-comment">Комментарий</label><textarea id="route-comment" value={body} onChange={(event) => setBody(event.target.value)} placeholder="Зафиксировать договорённость или контекст" /><button className="button secondary small">Добавить</button>{error && <small>{error}</small>}</form>
}

function CallResult({ routeId, onSaved }: { routeId: number; onSaved: () => void }) {
  const [outcome, setOutcome] = useState('reached')
  const [note, setNote] = useState('')
  const [callback, setCallback] = useState('')
  const [state, setState] = useState<{ message: string; error: boolean }>({ message: '', error: false })
  const [submitting, setSubmitting] = useState(false)
  const [idempotencyKey, setIdempotencyKey] = useState(() => crypto.randomUUID())
  useEffect(() => {
    setOutcome('reached')
    setNote('')
    setCallback('')
    setState({ message: '', error: false })
    setIdempotencyKey(crypto.randomUUID())
  }, [routeId])
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (submitting) return
    setSubmitting(true)
    setState({ message: 'Сохраняем…', error: false })
    try {
      await post(`/routes/${routeId}/contact/`, { outcome, note, callback_at: callback || null }, { 'Idempotency-Key': idempotencyKey })
      setState({ message: 'Результат сохранён', error: false })
      setNote('')
      setCallback('')
      setIdempotencyKey(crypto.randomUUID())
      onSaved()
    } catch (reason) {
      setState({ message: (reason as Error).message, error: true })
    } finally {
      setSubmitting(false)
    }
  }
  return <form className="call-result" onSubmit={submit}><label>Результат разговора<select disabled={submitting} value={outcome} onChange={(event) => setOutcome(event.target.value)}><option value="reached">Контакт установлен</option><option value="slot_agreed">Время согласовано</option><option value="callback">Перезвонить</option><option value="no_answer">Нет ответа</option><option value="declined">Отказ от разговора</option></select></label>{outcome === 'callback' && <label>Когда перезвонить<input required disabled={submitting} min={futureLocalDateTimeMin()} type="datetime-local" value={callback} onChange={(event) => setCallback(event.target.value)} /></label>}<label>Комментарий<textarea disabled={submitting} value={note} onChange={(event) => setNote(event.target.value)} placeholder="Кратко зафиксируйте договорённость" /></label><button disabled={submitting} className="button primary" type="submit">{submitting ? 'Сохраняем…' : 'Сохранить результат'}</button>{state.message && <small className={state.error ? 'form-message error' : 'form-message'} role={state.error ? 'alert' : 'status'} aria-live="polite">{state.message}</small>}</form>
}

function TasksPage() {
  const [status, setStatus] = useState('open')
  const { data, error, reload } = useLoad<Task[]>(() => api(`/tasks/?status=${status}`), [status])
  const done = async (id: number) => { await post(`/tasks/${id}/complete/`); reload() }
  return <><PageHead eyebrow="Персональная очередь" title="Задачи" text="Повторные звонки и следующие действия с понятным сроком." /><div className="tabs"><button className={status === 'open' ? 'active' : ''} onClick={() => setStatus('open')}>Открытые</button><button className={status === 'done' ? 'active' : ''} onClick={() => setStatus('done')}>Выполненные</button></div><section className="panel task-list">{error ? <ErrorState error={error} retry={reload} /> : !data ? <Loading /> : data.length ? data.map((task) => <article key={task.id}><div className="task-check">{task.status === 'done' ? <Check /> : <Clock3 />}</div><div><NavLink to={`/app/patients/${task.patient_id}?route=${task.route_id}`}>{task.title}</NavLink><span>{task.patient_code} · {task.patient_name}</span></div><time>{formatDate(task.due_at, true)}</time><span className="muted">{task.assignee_name ?? 'Без ответственного'}</span>{task.status === 'open' && <button className="button secondary small" onClick={() => done(task.id)}>Выполнено</button>}</article>) : <Empty text="Задач в этой группе нет" />}</section></>
}

function SchedulePage() {
  const [status, setStatus] = useState('free')
  const { data, error, reload } = useLoad<Slot[]>(() => api(`/schedule/?status=${status}`), [status])
  const grouped = useMemo(() => (data ?? []).reduce<Record<string, Slot[]>>((result, slot) => { const day = formatDate(slot.starts_at); (result[day] ??= []).push(slot); return result }, {}), [data])
  return <><PageHead eyebrow="Доступность" title="Расписание" text="Слоты специалистов и площадок. Прошедшее время при записи отклоняется сервером." /><div className="tabs"><button className={status === 'free' ? 'active' : ''} onClick={() => setStatus('free')}>Свободные</button><button className={status === 'busy' ? 'active' : ''} onClick={() => setStatus('busy')}>Занятые</button></div>{error ? <ErrorState error={error} retry={reload} /> : !data ? <Loading /> : <div className="schedule-grid">{Object.entries(grouped).slice(0, 12).map(([day, slots]) => <section className="panel day" key={day}><h2>{day}</h2>{slots.map((slot) => <div className="schedule-slot" key={slot.id}><time>{new Date(slot.starts_at).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' })}</time><div><b>{slot.service_name}</b><span>{slot.specialist_name}</span><small>{slot.facility_name}</small></div><span className={`availability ${slot.status}`}>{slot.status === 'free' ? 'Свободен' : 'Занят'}</span></div>)}</section>)}</div>}</>
}

function ScenariosPage() {
  const { data, error, reload } = useLoad<RouteRow[]>(() => api('/routes/'))
  const scenarios = [...(data ?? [])].sort((left, right) => left.patient_code.localeCompare(right.patient_code, 'ru'))
  return <><PageHead eyebrow="Контур QA" title={`${data?.length ?? '—'} сценариев`} text="Публичное демо содержит пять состояний. Полный набор P001–P020 создаётся отдельно командой seed_demo --full." />{error ? <ErrorState error={error} retry={reload} /> : !data ? <Loading /> : <div className="scenario-grid">{scenarios.map((route) => <NavLink to={`/app/routes/${route.id}`} className="scenario" key={route.id}><span>{route.patient_code}</span><h3>{route.attention_label || route.status_label}</h3><p>{route.next_step?.title ?? 'Маршрут завершён; доступна сохранённая история.'}</p><b>Открыть<ArrowRight /></b></NavLink>)}</div>}</>
}

function LoginForm({ onSuccess }: { onSuccess?: () => void }) {
  const { refresh } = useSession()
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [notice, setNotice] = useState('')
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setNotice('')
    try { await post('/auth/login/', { username, password }); await refresh(); setNotice('Вход выполнен'); onSuccess?.() } catch (reason) { setNotice((reason as Error).message) }
  }
  return <form className="login-form" onSubmit={submit}><label>Логин<input autoComplete="username" value={username} onChange={(event) => setUsername(event.target.value)} /></label><label>Пароль<input type="password" autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} /></label><button className="button primary">Войти</button>{notice && <small>{notice}</small>}</form>
}

function SettingsPage() {
  const { session, refresh } = useSession()
  const [notice, setNotice] = useState('')
  const aiPanel = <>{canUseAi(session) && <AiSettings />}{(session?.capabilities?.knowledge || canUseAi(session)) && <ClinicalKnowledge />}</>
  const perform = async (fn: () => Promise<unknown>, text: string) => {
    try { await fn(); await refresh(); setNotice(text) } catch (reason) { setNotice((reason as Error).message) }
  }
  return <><PageHead eyebrow="Рабочее пространство" title="Настройки" text="Управление демосессией и вход в постоянный контур." />{notice && <div className="notice">{notice}</div>}<div className="settings-grid"><section className="panel"><h2>Текущая сессия</h2><dl><div><dt>Пространство</dt><dd>{session?.workspace?.name}</dd></div><div><dt>Режим</dt><dd>{session?.workspace?.kind === 'demo' ? 'Гостевой деморежим' : 'Постоянный'}</dd></div><div><dt>Условная дата</dt><dd>{formatDate(session?.workspace?.demo_date)}</dd></div></dl>{session?.workspace?.kind === 'demo' && Boolean(session?.workspace?.expires_at) && <div className="settings-actions"><button className="button secondary" onClick={() => perform(() => post('/demo/advance/', { days: 1 }), 'Демодата изменена')}>+1 день</button><button className="button ghost danger" onClick={() => perform(() => post('/demo/reset/'), 'Демоданные восстановлены')}>Сбросить демо</button></div>}</section><section className="panel"><h2>Вход сотрудника</h2><p className="muted">Постоянное рабочее пространство не смешивается с гостевыми демоданными.</p><LoginForm /></section>{aiPanel}</div></>
}

function AccessScreen() {
  const { refresh } = useSession()
  const navigate = useNavigate()
  const [error, setError] = useState('')
  const openDemo = async () => {
    try { await post('/demo/open/'); await refresh() } catch (reason) { setError((reason as Error).message) }
  }
  return <div className="access-screen"><header><Brand /></header><div className="access-card"><div className="access-copy"><span className="section-kicker">МедМаршрут</span><h1>Откройте рабочее пространство</h1><p>Для знакомства используйте изолированное демо с пятью показательными сценариями.</p><button className="button primary large" onClick={openDemo}>Открыть демо</button>{error && <p className="inline-error">{error}</p>}<button className="text-button" onClick={() => navigate('/')}>Вернуться на главную</button></div><div className="access-login"><h2>Вход сотрудника</h2><LoginForm /></div></div></div>
}

function ProtectedApp() {
  const { session } = useSession()
  const location = useLocation()
  if (!session) return <div className="center-screen"><Loading /></div>
  if (!session.workspace) return <AccessScreen />
  return <AppShell><Routes location={location}><Route index element={<Dashboard />} /><Route path="patients" element={<PatientsPage />} /><Route path="patients/new" element={<PatientCreatePage />} /><Route path="patients/:id" element={<PatientPage />} /><Route path="routes" element={<Navigate to="/app/patients" replace />} /><Route path="routes/:id" element={<RouteDetailPage />} /><Route path="tasks" element={<TasksPage />} /><Route path="schedule" element={<SchedulePage />} /><Route path="analytics" element={<Suspense fallback={<Loading />}><AnalyticsPage /></Suspense>} /><Route path="scenarios" element={<ScenariosPage />} /><Route path="settings" element={<SettingsPage />} /><Route path="*" element={<Navigate to="/app" replace />} /></Routes></AppShell>
}

export default function App() {
  const [session, setSession] = useState<Session | null>(null)
  const refresh = async () => setSession(await api<Session>('/session/'))
  useEffect(() => { refresh().catch(() => setSession({ authenticated: false, user: null, workspace: null, role: null })) }, [])
  return <SessionContext.Provider value={{ session, refresh }}><Routes><Route path="/" element={<Landing />} /><Route path="/app/*" element={<ProtectedApp />} /><Route path="*" element={<Navigate to="/" replace />} /></Routes></SessionContext.Provider>
}
