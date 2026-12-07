import { Bar, BarChart, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import type { AnalysisResult } from '@/lib/analysis'
import { Stat } from '@/components/common'
import { useChartTheme } from '@/hooks/useChartTheme'
import { fmtINR, fmtPct } from '@/lib/utils'
import { roundTrip } from '@/lib/charges'
import { useAppStore } from '@/store/useAppStore'
import { cur } from '@/lib/market'

/** Summary of what followed the historical matches. Descriptive, not predictive. */
export function HistoricalOutcomeStats({ result }: { result: AnalysisResult }) {
  const th = useChartTheme()
  const cfg = useAppStore((s) => s.chargeConfig)
  const s = result.stats
  if (!s) return null
  const { entryPrice, qty } = result.params
  const pnlAt = (r: number) => roundTrip(cfg, 'CNC', qty, entryPrice, entryPrice * (1 + r)).netPnl
  const pos = Math.round(s.positiveFreq * s.n)

  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-4">
        <Stat label="Median return" value={fmtPct(s.median)} tone={s.median} sub={`90% bootstrap: ${fmtPct(s.ciLow)} to ${fmtPct(s.ciHigh)}`} />
        <Stat label="Mean return" value={fmtPct(s.mean)} tone={s.mean} sub={`Std dev ${fmtPct(s.std, 2, false)}`} />
        <Stat label="Positive outcomes" value={`${pos} of ${s.n}`} sub={`${fmtPct(s.positiveFreq, 0, false)} of past matches`} />
        <Stat label="Negative outcomes" value={`${Math.round(s.negativeFreq * s.n)} of ${s.n}`} sub={`${fmtPct(s.negativeFreq, 0, false)} of past matches`} />
        <Stat label="Best observed" value={fmtPct(s.best)} tone={s.best} />
        <Stat label="Worst observed" value={fmtPct(s.worst)} tone={s.worst} />
        <Stat label="Median max drawdown" value={fmtPct(s.medianDrawdown)} tone={s.medianDrawdown} sub={`Worst ${fmtPct(s.worstDrawdown)}`} />
        <Stat label="Median MFE / MAE" value={`${fmtPct(s.medianMfe, 1)} / ${fmtPct(s.medianMae, 1)}`} />
        <Stat label="Benchmark median" value={fmtPct(s.benchMedian)} tone={s.benchMedian} sub="Same windows" />
        <Stat label="Median excess vs benchmark" value={fmtPct(s.excessMedian)} tone={s.excessMedian} sub={`Beat benchmark in ${Math.round(s.beatBenchmarkFreq * s.n)} of ${s.n}`} />
        <Stat label="Sample size" value={`n = ${s.n}`} sub={`${result.candidates} sessions screened`} />
        <Stat label="Holding period" value={`${result.holding} sessions`} sub={result.params.exit.mode === 'target-stop' ? 'Target/stop exits applied' : 'Close-to-close'} />
      </div>

      <div className="grid gap-3 md:grid-cols-2">
        <div>
          <div className="mb-1 text-[11px] font-medium text-muted-foreground">Distribution of past outcomes (n = {s.n})</div>
          <div style={{ height: 140 }}>
            <ResponsiveContainer>
              <BarChart data={s.histogram} margin={{ top: 4, right: 4, left: -18, bottom: 0 }} barCategoryGap={2}>
                <XAxis dataKey="bucket" {...th.axis} interval={0} tick={{ ...th.axis.tick, fontSize: 9 }} />
                <YAxis {...th.axis} allowDecimals={false} width={36} />
                <Tooltip {...th.tooltip} cursor={{ fill: th.grid }} formatter={(v: number) => [v, 'Matches']} labelFormatter={(l) => `From ${l}`} />
                <Bar dataKey="count" radius={[4, 4, 0, 0]} isAnimationActive={false}>
                  {s.histogram.map((h) => (
                    <Cell key={h.bucket} fill={h.from >= 0 ? th.up : th.down} />
                  ))}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          </div>
        </div>
        <div className="rounded-md border bg-muted/20 p-2.5 text-[12px]">
          <div className="mb-1 text-[11px] font-medium text-muted-foreground">
            Applied to your proposal: {qty} × {cur()}{entryPrice.toFixed(2)} (net of estimated round-trip charges)
          </div>
          {[
            ['Worst observed', s.worst],
            ['Median observed', s.median],
            ['Best observed', s.best],
          ].map(([k, r]) => (
            <div key={k as string} className="flex justify-between py-0.5">
              <span className="text-muted-foreground">{k} ({fmtPct(r as number)})</span>
              <span className={`num ${pnlAt(r as number) >= 0 ? 'text-up' : 'text-down'}`}>{fmtINR(pnlAt(r as number))}</span>
            </div>
          ))}
          <p className="mt-1.5 text-[10.5px] text-muted-foreground">
            These are what the past analogues' returns would have meant for this position size. They are not a forecast or a probability of any outcome.
          </p>
        </div>
      </div>
    </div>
  )
}
