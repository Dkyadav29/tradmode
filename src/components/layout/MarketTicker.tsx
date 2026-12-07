import { useNavigate } from 'react-router-dom'
import { indexQuotes } from '@/data/provider'
import { getIndex } from '@/data/stocks'
import { cn, fmtNum } from '@/lib/utils'
import { Change } from '@/components/common'
import { useMarketVersion } from '@/hooks/useLiveUpdates'
import { useTickVersion } from '@/hooks/useLiveTicks'

/** Compact index summaries for the top bar. */
export function MarketTicker({ className }: { className?: string }) {
  useMarketVersion()
  useTickVersion()
  const quotes = indexQuotes()
  const navigate = useNavigate()
  return (
    <div className={cn('flex items-center gap-4 overflow-x-auto', className)}>
      {quotes.map((q) => (
        <button key={q.symbol} onClick={() => navigate(`/markets?index=${q.symbol}`)} className="flex shrink-0 items-baseline gap-1.5 rounded px-1 text-left hover:bg-accent/60" title="Open in Markets">
          <span className="text-[11px] font-medium text-muted-foreground">{getIndex(q.symbol)?.name}</span>
          <span className="num text-[12px] font-semibold">{fmtNum(q.last)}</span>
          <Change pct={q.changePct} showAbs={false} className="text-[11px]" />
        </button>
      ))}
    </div>
  )
}
