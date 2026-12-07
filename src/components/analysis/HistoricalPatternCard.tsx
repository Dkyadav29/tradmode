import { Newspaper, ShieldCheck } from 'lucide-react'
import type { HistoricalMatch } from '@/lib/analysis'
import { FORWARD_HORIZONS } from '@/lib/analysis'
import { cn, fmtDate, fmtNum, fmtPct, toneClass } from '@/lib/utils'

export function HistoricalPatternCard({ match, selected, onClick }: { match: HistoricalMatch; selected?: boolean; onClick: () => void }) {
  const m = match
  return (
    <button
      onClick={onClick}
      className={cn('w-full rounded-md border bg-card p-2.5 text-left transition-colors hover:border-ai/60 hover:bg-accent/30', selected && 'border-ai bg-ai-soft')}
      aria-pressed={selected}
    >
      <div className="flex items-start justify-between gap-2">
        <div>
          <div className="flex items-center gap-1.5 text-[12px] font-semibold">
            <span className="text-muted-foreground">#{m.rank}</span>
            {fmtDate(m.entryDate)}
          </div>
          <div className="text-[10.5px] text-muted-foreground">Window {fmtDate(m.windowStart)} → {fmtDate(m.windowEnd)}</div>
        </div>
        <div className="text-right">
          <div className="text-[10.5px] text-muted-foreground">Similarity</div>
          <div className="num text-[12px] font-semibold text-ai">{m.similarity.toFixed(0)}</div>
        </div>
      </div>
      <div className="mt-1 h-1 rounded bg-muted">
        <div className="h-1 rounded bg-ai" style={{ width: `${m.similarity}%` }} />
      </div>
      <div className="mt-2 grid grid-cols-4 gap-1 text-[11.5px]">
        <Cell label="Entry" value={fmtNum(m.entryPrice)} />
        <Cell label="Outcome" value={fmtPct(m.holdReturn, 1)} tone={m.holdReturn} />
        <Cell label="MFE" value={fmtPct(m.mfe, 1)} tone={m.mfe} />
        <Cell label="MAE" value={fmtPct(m.mae, 1)} tone={m.mae} />
        <Cell label="Max DD" value={fmtPct(m.maxDrawdown, 1)} tone={m.maxDrawdown} />
        <Cell label="Benchmark" value={fmtPct(m.benchReturn, 1)} tone={m.benchReturn} />
        <Cell label="Excess" value={fmtPct(m.excess, 1)} tone={m.excess} />
        <Cell label="Exit" value={m.exitReason.replace('Held ', '')} />
      </div>
      <div className="mt-1.5 flex gap-2 border-t pt-1.5 text-[10.5px]">
        {FORWARD_HORIZONS.map((h) => (
          <span key={h} className="text-muted-foreground">
            {h}d <span className={cn('num', m.forward[h] !== null && toneClass(m.forward[h] as number))}>{m.forward[h] === null ? 'n/a' : fmtPct(m.forward[h], 1)}</span>
          </span>
        ))}
      </div>
      <div className="mt-1 flex items-center gap-3 text-[10.5px] text-muted-foreground">
        <span className="inline-flex items-center gap-1"><Newspaper className="size-3" /> {m.newsIds.length} news items</span>
        <span className="inline-flex items-center gap-1" title={m.quality.notes.join('\n')}><ShieldCheck className="size-3" /> Data quality {m.quality.score}</span>
      </div>
    </button>
  )
}

function Cell({ label, value, tone }: { label: string; value: string; tone?: number }) {
  return (
    <div className="min-w-0">
      <div className="text-[10px] text-muted-foreground">{label}</div>
      <div className={cn('num truncate', tone !== undefined && toneClass(tone))}>{value}</div>
    </div>
  )
}
