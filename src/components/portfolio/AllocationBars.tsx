import { useMemo, useState } from 'react'
import type { HoldingView } from '@/lib/portfolio'
import { Segmented } from '@/components/ui/primitives'
import { useChartTheme } from '@/hooks/useChartTheme'
import { fmtINR } from '@/lib/utils'

/** Allocation as horizontal bars (easier to compare than a pie). Folds past 7 categories into "Other". */
export function AllocationBars({ holdings, cash }: { holdings: HoldingView[]; cash: number }) {
  const th = useChartTheme()
  const [by, setBy] = useState<'stock' | 'sector'>('sector')
  const rows = useMemo(() => {
    const m = new Map<string, number>()
    holdings.forEach((h) => {
      const k = by === 'stock' ? h.symbol : h.sector
      m.set(k, (m.get(k) ?? 0) + h.marketValue)
    })
    let list = [...m.entries()].sort((a, b) => b[1] - a[1])
    if (list.length > 7) list = [...list.slice(0, 6), ['Other', list.slice(6).reduce((a, [, v]) => a + v, 0)]]
    list.push(['Cash', cash])
    const total = list.reduce((a, [, v]) => a + v, 0)
    return list.map(([k, v]) => ({ k, v, pct: total ? v / total : 0 }))
  }, [holdings, cash, by])

  return (
    <div>
      <div className="mb-2 flex justify-end">
        <Segmented value={by} onChange={setBy} size="xs" options={[{ value: 'sector', label: 'Sector' }, { value: 'stock', label: 'Stock' }]} />
      </div>
      <div className="space-y-1.5">
        {rows.map((r, i) => (
          <div key={r.k} className="group" title={`${r.k}: ${fmtINR(r.v, true)} (${(r.pct * 100).toFixed(1)}%)`}>
            <div className="flex justify-between text-[11.5px]">
              <span>{r.k}</span>
              <span className="num text-muted-foreground">{(r.pct * 100).toFixed(1)}%</span>
            </div>
            <div className="mt-0.5 h-1.5 rounded bg-muted">
              <div className="h-1.5 rounded transition-all group-hover:opacity-80" style={{ width: `${r.pct * 100}%`, background: r.k === 'Cash' || r.k === 'Other' ? th.muted : th.series[i % 8] }} />
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}
