import { FEATURE_DEFS, type Features } from '@/lib/analysis'
import { cn, median } from '@/lib/utils'

const fmt = (v: number, f: string) => {
  if (!Number.isFinite(v)) return '—'
  if (f === 'pct') return `${(v * 100).toFixed(1)}%`
  if (f === 'x') return `${v.toFixed(2)}×`
  if (f === 'bp') return `${(v * 10000).toFixed(0)} bp`
  return v.toFixed(1)
}

/** Explainability: the observable inputs behind the similarity score. */
export function FeatureComparison({ anchor, matches, single }: { anchor: Features; matches?: Features[]; single?: Features }) {
  const cmp = single ? [single] : (matches ?? [])
  return (
    <table className="w-full text-[12px]">
      <thead>
        <tr className="text-[10.5px] uppercase tracking-wide text-muted-foreground">
          <th className="py-1 text-left font-medium">Input (as of feature date)</th>
          <th className="py-1 text-right font-medium">Weight</th>
          <th className="py-1 text-right font-medium">Current</th>
          <th className="py-1 text-right font-medium">{single ? 'This match' : 'Match median'}</th>
          <th className="py-1 text-right font-medium">Gap</th>
        </tr>
      </thead>
      <tbody>
        {FEATURE_DEFS.map((d) => {
          const a = anchor[d.key]
          const m = median(cmp.map((f) => f[d.key]).filter(Number.isFinite))
          const rel = Math.abs(a - m) / (Math.abs(a) + Math.abs(m) + 1e-9)
          return (
            <tr key={d.key} className="border-t border-border/50">
              <td className="py-1">{d.label}</td>
              <td className="num py-1 text-right text-muted-foreground">{d.w.toFixed(1)}</td>
              <td className="num py-1 text-right">{fmt(a, d.fmt)}</td>
              <td className="num py-1 text-right">{fmt(m, d.fmt)}</td>
              <td className="py-1 text-right">
                <span className={cn('rounded px-1 text-[10.5px]', rel < 0.15 ? 'bg-up-soft text-up' : rel < 0.4 ? 'bg-warn/15 text-warn' : 'bg-down-soft text-down')}>
                  {rel < 0.15 ? 'close' : rel < 0.4 ? 'moderate' : 'wide'}
                </span>
              </td>
            </tr>
          )
        })}
        <tr className="border-t border-border/50 text-muted-foreground">
          <td className="py-1" colSpan={5}>+ 20-session price-shape correlation (weight 0.9 in distance)</td>
        </tr>
      </tbody>
    </table>
  )
}
