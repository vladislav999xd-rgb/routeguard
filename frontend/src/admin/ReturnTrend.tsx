import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'

type TrendRow = { period: string; detected: number; booked: number; attended: number }

function periodLabel(period: string) {
  return period.split('-').reverse().join('.')
}

export default function ReturnTrend({ rows }: { rows: TrendRow[] }) {
  return <ResponsiveContainer width="100%" height={230}>
    <BarChart data={rows} maxBarSize={34} margin={{ top: 10, right: 10, bottom: 4, left: 0 }}>
      <CartesianGrid vertical={false} stroke="var(--admin-line)" />
      <XAxis dataKey="period" tickFormatter={periodLabel} minTickGap={12} fontSize={11} tickLine={false}/>
      <YAxis allowDecimals={false} width={30} fontSize={12} axisLine={false} tickLine={false}/>
      <Tooltip labelFormatter={value => periodLabel(String(value))} cursor={{ fill: '#eef4f0' }}/>
      <Legend iconType="circle" iconSize={8} wrapperStyle={{ fontSize: 12 }}/>
      <Bar dataKey="detected" name="Выявлено" fill="#435653" isAnimationActive={false}/>
      <Bar dataKey="booked" name="Записано" fill="#96b9a7" isAnimationActive={false}/>
      <Bar dataKey="attended" name="Посещено" fill="#247458" isAnimationActive={false}/>
    </BarChart>
  </ResponsiveContainer>
}
