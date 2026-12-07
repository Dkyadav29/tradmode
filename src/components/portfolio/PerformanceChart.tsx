import { useMemo, useState } from 'react'
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import type { EquityPoint } from '@/lib/portfolio'
import { benchmarkSymbol, getDaily, sessionIndex } from '@/data/provider'
import { Segmented } from '@/components/ui/primitives'
import { useChartTheme } from '@/hooks/useChartTheme'
import { fmtCompact, fmtDate, fmtINR, fmtPct } from '@/lib/utils'
import { marketInfo } from '@/lib/market'

type Range = '1M' | '3M' | '6M' | 'ALL'
const N: Record<Range, number> = { '1M': 21, '3M': 63, '6M': 126, ALL: Infinity }

/** Portfolio value vs the market benchmark (NIFTY 50 or S&P 500) scaled to the same starting value. */
export function PerformanceChart({ curve, height = 240 }: { curve: EquityPoint[]; height?: number }) {
  const th = useChartTheme()
  const [range, setRange] = useState<Range>('ALL')
  const data = useMemo(() => {
    const slice = curve.slice(-Math.min(curve.length, N[range]))
    if (!slice.length) return []
    const nifty = getDaily(benchmarkSymbol())
    const b0 = nifty[sessionIndex(slice[0].date)]?.close ?? 1
    return slice.map((p) => ({ date: p.date, portfolio: p.value, benchmark: (slice[0].value * (nifty[sessionIndex(p.date)]?.close ?? b0)) / b0 }))
  }, [curve, range])
  const last = data[data.length - 1]
  const ret = last ? last.portfolio / data[0].portfolio - 1 : 0
  const bret = last ? last.benchmark / data[0].benchmark - 1 : 0

  return (
    <div>
      <div className="mb-1 flex flex-wrap items-center justify-between gap-2 text-[11px]">
        <div className="flex gap-4 text-muted-foreground">
          <span className="inline-flex items-center gap-1.5"><Key color={th.series[0]} /> Portfolio <span className="num text-foreground">{fmtPct(ret)}</span></span>
          <span className="inline-flex items-center gap-1.5"><Key color={th.series[1]} dashed /> {marketInfo().benchmarkName} (same start) <span className="num text-foreground">{fmtPct(bret)}</span></span>
        </div>
        <Segmented value={range} onChange={setRange} size="xs" options={(['1M', '3M', '6M', 'ALL'] as Range[]).map((r) => ({ value: r, label: r === 'ALL' ? 'All' : r }))} />
      </div>
      <div style={{ height }}>
        <ResponsiveContainer>
          <LineChart data={data} margin={{ top: 6, right: 8, left: 0, bottom: 0 }}>
            <CartesianGrid stroke={th.grid} vertical={false} />
            <XAxis dataKey="date" {...th.axis} minTickGap={40} tickFormatter={(d) => fmtDate(d).slice(3)} />
            <YAxis {...th.axis} width={56} domain={['auto', 'auto']} tickFormatter={(v) => fmtCompact(v)} />
            <Tooltip {...th.tooltip} labelFormatter={(d) => fmtDate(String(d))} formatter={(v: number, n: string) => [fmtINR(v, true), n === 'portfolio' ? 'Portfolio' : `${marketInfo().benchmarkName} (scaled)`]} />
            <Line dataKey="benchmark" stroke={th.series[1]} strokeWidth={2} strokeDasharray="5 3" dot={false} isAnimationActive={false} />
            <Line dataKey="portfolio" stroke={th.series[0]} strokeWidth={2} dot={false} isAnimationActive={false} />
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>
  )
}

function Key({ color, dashed }: { color: string; dashed?: boolean }) {
  return (
    <svg width="14" height="6" aria-hidden>
      <line x1="0" y1="3" x2="14" y2="3" stroke={color} strokeWidth="2" strokeDasharray={dashed ? '4 2' : undefined} />
    </svg>
  )
}
