import { useEffect, useState } from 'react'

const clinicDate = new Intl.DateTimeFormat('ru-RU', {
  dateStyle: 'medium',
  timeZone: 'Asia/Yekaterinburg',
})

/** Calendar date shown in the UI; demo_date remains the scenario's reference date. */
export default function CurrentDate() {
  const [now, setNow] = useState(() => new Date())

  useEffect(() => {
    const refresh = () => setNow(new Date())
    const timer = window.setInterval(refresh, 60_000)
    document.addEventListener('visibilitychange', refresh)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', refresh)
    }
  }, [])

  return <time title="Текущая дата по времени клиники">{clinicDate.format(now)}</time>
}
