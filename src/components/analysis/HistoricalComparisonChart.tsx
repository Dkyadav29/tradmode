import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import type { AnalysisResult } from '@/lib/analysis'
import { useChartTheme } from '@/hooks/useChartTheme'
import { fmtDate } from '@/lib/utils'

/**
 * Normalised price paths (entry close = 100) of each historical match. Matches are
 * drawn as recessive context; only the current setup, the median path and the
 * selected match carry color, keeping identity within the validated palette.
 */
export function HistoricalComparisonChart({ result, selected, onSelect, height = 300 }: { result: AnalysisResult; selected: number | null; onSelect: (rank: number) => void; height?: number }) {
  const th = useChartTheme()
  const [cCurrent, cMedian, cSelected] = th.series
  const sel = result.matches.find((m) => m.rank === selected)

  return (
    <div>
      <div className="mb-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-muted-foreground">
        <LegendKey color={cCurrent} label="Current setup (to entry)" />
        <LegendKey color={cMedian} label="Median of matches" dashed />
        <LegendKey color={th.muted} label={`${result.matches.length} historical matches`} />
        {sel && <LegendKey color={cSelected} label={`Selected: #${sel.rank} · ${fmtDate(sel.entryDate)}`} />}
      </div>
      <div style={{ height }}>
        <ResponsiveContainer>
          <LineChart data={result.overlay} margin={{ top: 8, right: 12, bottom: 4, left: 0 }}>
            <CartesianGrid stroke={th.grid} vertical={false} />
            <XAxis dataKey="offset" {...th.axis} tickFormatter={(v) => (v === 0 ? 'Entry' : v > 0 ? `+${v}` : String(v))} label={{ value: 'Sessions from entry', position: 'insideBottomRight', offset: -2, fill: th.text, fontSize: 10 }} height={32} />
            <YAxis {...th.axis} domain={['auto', 'auto']} width={44} tickFormatter={(v) => Number(v).toFixed(0)} />
            <ReferenceLine x={0} stroke={th.text} strokeDasharray="3 3" />
            <ReferenceLine y={100} stroke={th.border} />
            <Tooltip
              {...th.tooltip}
              labelFormatter={(v) => `Session ${Number(v) > 0 ? '+' : ''}${v}`}
              formatter={(v: number, name: string) => [Number(v).toFixed(2), name]}
              itemSorter={(i) => -(i.value as number)}
              filterNull
            />
            {result.matches.map((m) => (
              <Line
                key={m.rank}
                dataKey={`m${m.rank}`}
                name={`Match #${m.rank}`}
                stroke={m.rank === selected ? cSelected : th.muted}
                strokeWidth={m.rank === selected ? 2 : 1}
                dot={false}
                isAnimationActive={false}
                activeDot={false}
                tooltipType={m.rank === selected ? undefined : 'none'}
                onClick={() => onSelect(m.rank)}
                style={{ cursor: 'pointer' }}
              />
            ))}
            <Line dataKey="median" name="Median" stroke={cMedian} strokeWidth={2} strokeDasharray="5 3" dot={false} isAnimationActive={false} connectNulls={false} />
            <Line dataKey="current" name="Current" stroke={cCurrent} strokeWidth={2} dot={false} isAnimationActive={false} connectNulls={false} />
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>
  )
}

function LegendKey({ color, label, dashed }: { color: string; label: string; dashed?: boolean }) {
  return (
    <span className="inline-flex items-center gap-1.5">
      <svg width="16" height="6" aria-hidden>
        <line x1="0" y1="3" x2="16" y2="3" stroke={color} strokeWidth="2" strokeDasharray={dashed ? '4 2' : undefined} />
      </svg>
      {label}
    </span>
  )
}
