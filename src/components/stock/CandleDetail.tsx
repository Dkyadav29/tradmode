import { X } from 'lucide-react'
import type { Candle } from '@/types'
import { cn, fmtCompact, fmtDate, fmtNum, fmtPct, toneClass } from '@/lib/utils'
import { newsForSymbol } from '@/data/news'
import { addDays, holidayName, daysBetween } from '@/data/calendar'
import { useMarketVersion } from '@/hooks/useLiveUpdates'
import { marketInfo } from '@/lib/market'

function closedHoliday(prev: Candle | undefined, date: string) {
  if (!prev || typeof prev.time !== 'string') return null
  for (let d = addDays(prev.time, 1); d < date; d = addDays(d, 1)) {
    const h = holidayName(d)
    if (h) return h
  }
  return null
}

/** Details of a candle the user clicked on the chart. */
export function CandleDetail({ symbol, candle, prev, onClose }: { symbol: string; candle: Candle; prev?: Candle; onClose: () => void }) {
  const ref = prev?.close ?? candle.open
  const chg = candle.close / ref - 1
  const intraday = typeof candle.time === 'number'
  const date = intraday ? new Date((candle.time as number) * 1000).toISOString().slice(0, 10) : (candle.time as string)
  const label = intraday ? `${date} ${new Date((candle.time as number) * 1000).toISOString().slice(11, 16)} ${marketInfo().tzLabel}` : fmtDate(date)
  useMarketVersion()
  const news = intraday ? [] : newsForSymbol(symbol).filter((n) => n.sessionDate === date)
  const gap = !intraday && prev && typeof prev.time === 'string' ? daysBetween(prev.time, date) : 0

  return (
    <div className="animate-fade-in rounded-md border bg-muted/30 p-2.5">
      <div className="mb-1.5 flex items-center justify-between">
        <div className="text-xs font-semibold">Selected candle · {label}</div>
        <button onClick={onClose} className="rounded p-0.5 text-muted-foreground hover:bg-accent" aria-label="Clear selection">
          <X className="size-3.5" />
        </button>
      </div>
      <div className="grid grid-cols-3 gap-x-3 gap-y-1 text-[12px] sm:grid-cols-6">
        {[
          ['Open', fmtNum(candle.open)],
          ['High', fmtNum(candle.high)],
          ['Low', fmtNum(candle.low)],
          ['Close', fmtNum(candle.close)],
          ['Volume', fmtCompact(candle.volume)],
        ].map(([k, v]) => (
          <div key={k}>
            <div className="text-[10.5px] text-muted-foreground">{k}</div>
            <div className="num">{v}</div>
          </div>
        ))}
        <div>
          <div className="text-[10.5px] text-muted-foreground">Change</div>
          <div className={cn('num', toneClass(chg))}>{fmtPct(chg)}</div>
        </div>
      </div>
      {gap > 4 && (
        <div className="mt-1.5 text-[11px] text-warn">
          {gap - 1} calendar days with no bars before this session (market closed
          {closedHoliday(prev, date) ? `: ${closedHoliday(prev, date)}` : ''}).
        </div>
      )}
      {news.length > 0 && (
        <div className="mt-2 border-t pt-1.5 text-[11px]">
          <div className="mb-0.5 text-muted-foreground">News attributed to this session (timing only, not cause):</div>
          {news.map((n) => (
            <div key={n.id} className="truncate">• {n.headline}</div>
          ))}
        </div>
      )}
    </div>
  )
}
