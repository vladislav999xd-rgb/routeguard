import { useEffect, useState } from 'react'
import { Link, useLocation, useSearchParams } from 'react-router-dom'
import { ArrowUpRight, CalendarCheck, CheckCircle2, Clock3, ListFilter, PauseCircle, RefreshCw, Search, ShieldQuestion } from 'lucide-react'
import { api, formatDate } from '../api'
import './courses.css'

const groups = {
  paused: ['Пауза в курсе', PauseCircle],
  start: ['Без записи', Clock3],
  review: ['На сверку', ShieldQuestion],
  booked: ['Записаны', CalendarCheck],
  hold: ['Отложены', ListFilter],
  done: ['Завершены', CheckCircle2],
} as const
type Group = keyof typeof groups
type Course = {
  id:number; patient_id:number; code:string; name:string; owner:string|null; service:string
  check:string|null; booking:string|null; done:number; total:number; group:Group; action:string
  last:string|null; callback:string|null; tasks:number
}
type Board = {
  counts:Partial<Record<Group,number>>; guests:number; courses:number; planned:number
  confirmed:number; started:number; as_of:string; rows?:Course[]
}

export default function Courses({ manager = false }: { manager?:boolean }) {
  const [board, setBoard] = useState<Board>()
  const [version, setVersion] = useState(0)
  const [error, setError] = useState('')
  const [params, setParams] = useSearchParams()
  const location = useLocation()
  const group = params.get('group') || ''
  const [search, setSearch] = useState<string>(location.state?.courseSearch || '')
  function filter(key:string, value:string) {
    const next = new URLSearchParams(params)
    if (value) next.set(key, value)
    else next.delete(key)
    setParams(next, {replace:true})
  }
  useEffect(() => {
    const controller = new AbortController()
    setBoard(undefined)
    setError('')
    api<Board>('/admin/courses/', { signal:controller.signal }).then(data => {
      if (!controller.signal.aborted) setBoard(data)
    }).catch(reason => { if (!controller.signal.aborted) setError(reason.message) })
    return () => controller.abort()
  }, [version])

  const matches = board?.rows?.filter(row => [row.name, row.code, row.owner, row.service].join(' ').toLowerCase().includes(search.trim().toLowerCase())) || []
  const results = matches.filter(row => !group || row.group === group)
  const keys = Object.keys(groups) as Group[]
  return <section className="care">
    <div className="care-heading">
      <div><h1>{manager ? 'Сводка по курсам' : 'Сопровождение курсов'}</h1>
        <p>Учебные данные{board && ' · На ' + formatDate(board.as_of)} · Отдел заботы</p></div>
      <button onClick={() => setVersion(v => v+1)} disabled={!board && !error}><RefreshCw size={16}/>Обновить</button>
    </div>
    {error ? <p role="alert">{error}</p> : !board ? <p role="status">Сверяем записи…</p> :
      !board.courses ? <div className="admin-state">Учебные курсы ещё не загружены. Попросите администратора импортировать план курсов.</div> : <>
      <div className="care-totals">
        <span>Гостей <b>{board.guests}</b></span><span>Курсов <b>{board.courses}</b></span>
        <span>Подтверждено сеансов <b>{board.confirmed} из {board.planned}</b></span>
      </div>
      <div className="care-groups">{keys.map(key => {
        const [label, Icon] = groups[key]
        const body = <><span><Icon size={17}/>{label}</span><b>{search ? matches.filter(row => row.group === key).length : board.counts[key] || 0}</b></>
        return manager ? <div key={key} className={key}>{body}</div> :
          <button key={key} className={key} aria-pressed={group===key}
            onClick={() => filter('group', key===group ? '' : key)}>{body}</button>
      })}</div>
      {manager ? <section className="care-report"><h2>Прохождение курсов</h2>
        {Object.entries({'Всего курсов':board.courses, 'Начали':board.started, 'Завершили':board.counts.done || 0}).map(([label,count]) =>
          <div key={label}><span>{label}</span><progress aria-label={label} value={count} max={board.courses}/><b>{count}</b></div>)}
        <p>Начатыми считаем курсы хотя бы с одним подтверждённым сеансом, включая завершённые. Запись сама по себе не увеличивает число выполненных сеансов.</p>
      </section> : <div className="care-panel">
        <div className="care-tools"><h2 aria-live="polite">Курсы · {results.length}</h2>
          <label><Search size={17}/><input aria-label="Поиск курса" type="search" placeholder="Гость, код, услуга или сотрудник" value={search} onChange={e=>setSearch(e.target.value)}/></label>
          {(search || group) && <button onClick={()=>{setSearch('');setParams({}, {replace:true})}}>Сбросить</button>}</div>
        <div className="care-line care-labels"><span>Гость и услуга</span><span>Выполнено</span><span>Следующее действие</span><span>Ответственный</span><span/></div>
        {!results.length && <div className="admin-state">По выбранным условиям курсов нет.</div>}
        {results.map(r => <article className="care-line" key={r.id}>
          <div><b>{r.name}</b><small>{r.code} · Курс №{r.id}</small><small>{r.service}</small></div>
          <div><b>{r.done} из {r.total}</b><progress aria-label="Выполнено сеансов" value={r.done} max={r.total}/>
            <small>Осталось {r.total-r.done}</small></div>
          <div><span className={'care-tag '+r.group}>{groups[r.group][0]}</span><div>{r.action}</div>
            <small>{r.booking ? 'Запись · '+formatDate(r.booking,true) : r.callback && r.group==='hold' ? 'Звонок · '+formatDate(r.callback,true) : r.check ? 'Контроль · '+formatDate(r.check) : ''}</small></div>
          <div>{r.owner || 'Не назначен'}<small>Открытых задач · {r.tasks}</small>{r.last && <small>{r.last}</small>}</div>
          <div className="care-actions">
            {['paused','start'].includes(r.group) && <Link className="care-call" to={'/app/patients/'+r.patient_id+'?route='+r.id}
              state={{returnTo:location.pathname+location.search,courseSearch:search,call:true}}>Разговор</Link>}
            <Link to={'/app/patients/'+r.patient_id+'?route='+r.id} state={{returnTo:location.pathname+location.search,courseSearch:search}}
            aria-label={'Открыть курс №'+r.id+' · '+r.name}>Открыть <ArrowUpRight size={15}/></Link>
          </div>
        </article>)}
      </div>}
    </>}
  </section>
}
