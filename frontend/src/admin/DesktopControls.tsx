import { useEffect, useRef, useState } from 'react'
import { ArrowUpDown, CalendarCheck, CalendarDays, ChartNoAxesColumn, ChevronDown, ChevronLeft, ChevronRight, ChevronsUp, Equal, Minus, Search, SlidersHorizontal, Users, X } from 'lucide-react'

const levels = [
  ['all', 'Все пациенты', Users], ['high', 'Высокий', ChevronsUp], ['medium', 'Средний', Equal],
  ['low', 'Низкий', ChevronDown], ['none', 'Без маршрута', Minus],
] as const

export function PatientName({ name, code }: { name: string; code: string }) {
  const parts = name.trim().split(/\s+/)
  const letters = [parts[0], ...(parts.length > 1 ? parts.slice(-1) : [])].map(part => part[0]).join('')
  return <div className="desk-name"><span aria-hidden className={'desk-avatar color-' + (code.charCodeAt(code.length - 1) % 5)}>{letters}</span><div><b>{name}</b><small>{code}</small></div></div>
}

export function SearchBox({ value, change, placeholder }: { value:string; change:(value:string)=>void; placeholder:string }) {
  const input = useRef<HTMLInputElement>(null)
  useEffect(() => {
    const shortcut = (event: KeyboardEvent) => {
      if (event.key !== '/' || event.ctrlKey || event.metaKey || event.altKey || (event.target as HTMLElement)?.closest('input, textarea, select, [contenteditable], [role=dialog]')) return
      event.preventDefault()
      input.current?.focus()
    }
    document.addEventListener('keydown', shortcut)
    return () => document.removeEventListener('keydown', shortcut)
  }, [])
  return <div className="desk-search"><Search size={18}/><input ref={input} value={value} onChange={event => change(event.target.value)} aria-label={placeholder} placeholder={placeholder} onKeyDown={event => { if (event.key === 'Escape') change('') }}/>
    {value ? <button type="button" aria-label="Очистить поиск" onClick={() => { change(''); input.current?.focus() }}><X size={16}/></button> : <kbd>/</kbd>}</div>
}

type Selector = (key:string,value:string)=>void
type Counts = Record<string,number>
function levelCounts(counts?: Counts) {
  return counts ? { ...counts, all: Object.values(counts).reduce((a,b)=>a+b,0) } : {}
}
export function PriorityCards({ counts, value, change }: { counts?:Counts; value:string; change:Selector }) {
  const totals: Counts = levelCounts(counts)
  return <div className="desk-stats">{levels.map(([key,title,Icon]) => <button key={key} aria-pressed={key === value} onClick={() => change('priority',key === value ? 'all' : key)}>
    <span className={'desk-symbol '+key}><Icon size={20}/></span><span><small>{title}{key !== 'none' && key !== 'all' ? ' приоритет' : ''}</small><b>{totals[key] ?? '—'}</b></span>
  </button>)}</div>
}

function usePanel() {
  const holder = useRef<HTMLDivElement>(null)
  const [open,setOpen] = useState(false)
  useEffect(() => {
    if (!open) return
    const outside = (e:Event) => { if (!holder.current?.contains(e.target as Node)) setOpen(false) }
    const escape = (e:KeyboardEvent) => {
      if (e.key !== 'Escape') return
      setOpen(false)
      holder.current?.querySelector<HTMLButtonElement>('button[aria-expanded]')?.focus()
    }
    document.addEventListener('pointerdown', outside)
    document.addEventListener('focusin', outside)
    document.addEventListener('keydown', escape)
    return () => {
      document.removeEventListener('pointerdown',outside)
      document.removeEventListener('focusin',outside)
      document.removeEventListener('keydown',escape)
    }
  },[open])
  return {holder,open,setOpen}
}

const statuses:Record<string,string> = {all:'Все статусы',active:'В работе',attention:'Требуют внимания',completed:'Завершены'}
const bookings:Record<string,string> = {all:'Любая запись',scheduled:'Записан',missing:'Без записи',missed:'Неявка',cancelled:'Отменена'}
const orders:Record<string,string> = {alpha:'По алфавиту',deadline:'По сроку',priority:'По приоритету'}
const options = (values:Record<string,string>) => Object.entries(values).map(([v,t]) => <option key={v} value={v}>{t}</option>)

type FiltersProps = {
  counts?: Counts; employees:{id:number;full_name:string}[]; change:Selector; reset:()=>void
  filters:{ priority:string; status:string; booking:string; assignee:string; sort:string }
  input:string; setInput:(value:string)=>void
}
export function Filters({counts,employees,filters,change,reset,input,setInput}:FiltersProps) {
  const {priority,status,booking,assignee,sort} = filters
  const {holder,open,setOpen} = usePanel()
  const totals: Counts = levelCounts(counts)
  const staff = Object.fromEntries(employees.map(e=>[String(e.id),e.full_name]))
  const chips = [
    ['priority',priority,'Приоритет · '+levels.find(l=>l[0]===priority)?.[1]],['booking',booking,bookings[booking]],
    ['status',status,statuses[status]],['assignee',assignee,staff[assignee] || 'Сотрудник'],
  ].filter(([,v])=>v !== 'all')
  return <>
    <div className="desk-toolbar">
      <SearchBox value={input} change={setInput} placeholder="Поиск по ФИО или коду"/>
      <div className="desk-select"><ChartNoAxesColumn size={17}/>Приоритет<ChevronDown size={16}/>
        <select aria-label="Приоритет" value={priority} onChange={e=>change('priority',e.target.value)}>
          {levels.map(([key,name])=><option key={key} value={key}>{key==='all'?'Все приоритеты':name}{totals[key]!=null?'  ·  '+totals[key]:''}</option>)}
        </select>
      </div>
      <div className="desk-select"><CalendarCheck size={17}/>Запись<ChevronDown size={16}/>
        <select aria-label="Запись" value={booking} onChange={e=>change('booking',e.target.value)}>{options(bookings)}</select>
      </div>
      <div className="desk-anchor" ref={holder}>
        <button className="desk-control" aria-expanded={open} onClick={()=>setOpen(!open)}><SlidersHorizontal size={17}/>Фильтры<ChevronDown size={16}/></button>
        {open && <div className="desk-pop desk-extra">
          <label>Статус маршрута<select value={status} onChange={e=>change('status',e.target.value)}>{options(statuses)}</select></label>
          <label>Ответственный<select value={assignee} onChange={e=>change('assignee',e.target.value)}><option value="all">Все сотрудники</option>{options(staff)}</select></label>
          <button className="desk-control" onClick={()=>setOpen(false)}>Готово</button>
        </div>}
      </div>
      <div className="desk-select"><ArrowUpDown size={17}/>{orders[sort]}<ChevronDown size={16}/>
        <select aria-label="Сортировка" value={sort} onChange={e=>change('sort',e.target.value)}>{options(orders)}</select>
      </div>
    </div>
    {(chips.length>0 || input || sort!=='alpha') && <div className="desk-chips">
      {chips.map(([key,,title])=><button key={key} onClick={()=>change(key,'all')} aria-label={'Снять фильтр '+title}>{title}<X size={14}/></button>)}
      <button onClick={reset}>Сбросить всё</button>
    </div>}
  </>
}

const fromDay = (day:string) => new Date(day+'T12:00:00Z')
const iso = (date:Date) => date.toISOString().slice(0,10)
const offset = (day:string,n:number) => {
  const date = fromDay(day)
  date.setUTCDate(date.getUTCDate()+n)
  return iso(date)
}
const weekday = (day:string) => (fromDay(day).getUTCDay()+6)%7
const days = ['Пн','Вт','Ср','Чт','Пт','Сб','Вс']
const shortDate = (day:string,month:'long'|'short'='short') => fromDay(day).toLocaleDateString('ru-RU',{timeZone:'UTC',day:'numeric',month,...(month==='long'?{year:'numeric'}:{})})
export const clinicTime = (instant:string) => new Date(instant).toLocaleTimeString('ru-RU',{timeZone:'Asia/Yekaterinburg',hour:'2-digit',minute:'2-digit'})
type DayProps = {day:string; today:string; onDay:(day:string)=>void}
export function WeekStrip({day,today,onDay}:DayProps) {
  return <div className="desk-week">{days.map((label,i)=>{
    const date=offset(day,i-weekday(day))
    return <button key={date} aria-pressed={date===day} onClick={()=>onDay(date)}><small>{label}{date===today?' · Сегодня':date===offset(today,1)?' · Завтра':''}</small>{shortDate(date)}</button>
  })}</div>
}

export function DayPicker({day,today,onDay}:DayProps) {
  const {holder,open,setOpen} = usePanel()
  const [cursor,setCursor] = useState(day)
  const first = cursor.slice(0,7)+'-01'
  const move = (n:number) => {
    const d = fromDay(first)
    d.setUTCMonth(d.getUTCMonth()+n)
    setCursor(iso(d))
  }
  const pick = (date:string) => {
    if (!/^\d{4}-/.test(date)) return
    onDay(date)
    setOpen(false)
    holder.current?.querySelector<HTMLButtonElement>('.desk-date')?.focus()
  }
  const start = offset(first,-weekday(first))
  const last = new Date(Date.UTC(fromDay(first).getUTCFullYear(),fromDay(first).getUTCMonth()+1,0)).getUTCDate()
  return <div ref={holder} className="desk-anchor desk-day">
    <button aria-label="Предыдущий день" onClick={()=>onDay(offset(day,-1))}><ChevronLeft/></button>
    <button className="desk-date" aria-label={'Дата расписания, '+shortDate(day,'long')} aria-expanded={open} onClick={()=>{setCursor(day);setOpen(!open)}}><CalendarDays/>{shortDate(day,'long')}<ChevronDown/></button>
    <button aria-label="Следующий день" onClick={()=>onDay(offset(day,1))}><ChevronRight/></button>
    {open && <div className="desk-pop desk-calendar">
      <div className="desk-month"><button aria-label="Предыдущий месяц" onClick={()=>move(-1)}><ChevronLeft/></button>
        <b>{fromDay(first).toLocaleDateString('ru-RU',{month:'long',year:'numeric',timeZone:'UTC'})}</b>
        <button aria-label="Следующий месяц" onClick={()=>move(1)}><ChevronRight/></button></div>
      <div className="desk-grid">{days.map(d=><span key={d}>{d}</span>)}
        {Array.from({length:Math.ceil((weekday(first)+last)/7)*7},(_,i)=>{
          const date=offset(start,i)
          return <button key={date} data-date={date} tabIndex={date===cursor?0:-1} aria-pressed={date===day} aria-label={shortDate(date,'long')}
            className={(date.slice(0,7)===first.slice(0,7)?'':'dim ')+(date===today?'today':'')}
            onKeyDown={e=>{
              const n=({ArrowUp:-7,ArrowDown:7,ArrowLeft:-1,ArrowRight:1} as Record<string,number>)[e.key]
              if(!n)return
              e.preventDefault()
              const next=offset(date,n)
              setCursor(next)
              requestAnimationFrame(()=>holder.current?.querySelector<HTMLButtonElement>('[data-date="'+next+'"]')?.focus())
            }}
            onClick={()=>pick(date)}>{Number(date.slice(-2))}</button>
        })}
      </div>
      <div className="desk-month">{['Сегодня','Завтра','Через неделю'].map((t,i)=><button key={t} onClick={()=>pick(offset(today,[0,1,7][i]))}>{t}</button>)}</div>
    </div>}
  </div>
}
