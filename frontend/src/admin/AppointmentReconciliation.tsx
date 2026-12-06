import { formatDate } from '../api'

export type Reconciliation = {
  step_id: number
  state: 'completed' | 'scheduled' | 'missing' | 'cancelled' | 'missed' | 'attendance_unconfirmed' | 'unknown' | 'ambiguous' | 'out_of_window' | 'dependency_conflict' | 'medical_review' | 'blocked'
  source: 'synthetic' | 'local' | null
  starts_at: string | null
  booking_actor: 'doctor' | 'patient' | 'front_desk' | 'unknown' | null
}

const labels: Record<Reconciliation['state'], string> = {
  completed: 'Посещение состоялось; выполнение этапа проверяется отдельно',
  scheduled: 'Есть запись в допустимом интервале',
  missing: 'Подтверждённой записи нет',
  cancelled: 'Запись отменена',
  missed: 'Посещение пропущено',
  attendance_unconfirmed: 'Посещение требует подтверждения',
  unknown: 'Сведения о записи недоступны',
  ambiguous: 'Несколько возможных записей — требуется проверка',
  out_of_window: 'Запись вне подтверждённого интервала',
  dependency_conflict: 'Не выполнена подтверждённая зависимость',
  medical_review: 'Требуется медицинское уточнение',
  blocked: 'Действие по этапу заблокировано',
}
const actorLabels: Record<string, string> = { doctor: 'Врач', patient: 'Пациент', front_desk: 'Администратор', unknown: 'Источник не установлен' }

export default function AppointmentReconciliation({ rows, steps }: { rows: Reconciliation[]; steps: Array<{id: number; service_name: string; status: string}> }) {
  if (!rows.length) return null
  return <section className="admin-reconciliation" aria-label="Сверка записей с маршрутом">
    <h3>Сверка назначений и записей</h3>
    <p>Запись подтверждает время посещения, но сама по себе не доказывает выполнение врачебного назначения.</p>
    {rows.map((row) => {
      const step = steps.find((item) => item.id === row.step_id)
      return <div className="admin-reconciliation-row" key={row.step_id}>
        <div><b>{step?.service_name || 'Организационный этап'}</b><small>{labels[row.state]}</small></div>
        <div><small>{row.starts_at ? formatDate(row.starts_at, true) : 'Время не подтверждено'}</small><small>{row.booking_actor ? actorLabels[row.booking_actor] : 'Кто записал — неизвестно'}{row.source === 'synthetic' ? ' · синтетический источник' : row.source === 'local' ? ' · запись МедМаршрута' : ''}</small></div>
      </div>
    })}
  </section>
}
