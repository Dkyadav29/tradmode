import { Star } from 'lucide-react'
import { getStock } from '@/data/stocks'
import { getQuote } from '@/data/provider'
import { Badge } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { Change, DataSourceBadge, Stat } from '@/components/common'
import { cn, fmtCompact, fmtDateTimeIST, fmtNum } from '@/lib/utils'
import { useAppStore } from '@/store/useAppStore'
import { useMarketVersion } from '@/hooks/useLiveUpdates'
import { cur } from '@/lib/market'
import { useTickVersion } from '@/hooks/useLiveTicks'

export function StockOverview({ symbol, className, compact }: { symbol: string; className?: string; compact?: boolean }) {
  const meta = getStock(symbol)
  useMarketVersion()
  useTickVersion()
  const q = getQuote(symbol)
  const watch = useAppStore((s) => s.watchlist.includes(symbol))
  const toggleWatch = useAppStore((s) => s.toggleWatch)
  if (!meta) return null
  const rangePos = (q.last - q.low52) / (q.high52 - q.low52 || 1)

  return (
    <div className={cn('flex flex-wrap items-center gap-x-6 gap-y-2', className)}>
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-1.5">
          <h2 className="text-base font-semibold tracking-tight">{meta.symbol}</h2>
          <Badge tone="outline">{meta.exchange}</Badge>
          <Badge tone={meta.status === 'ACTIVE' ? 'up' : 'down'}>{meta.status === 'ACTIVE' ? 'Active' : meta.status}</Badge>
          <DataSourceBadge />
          <Button variant="ghost" size="icon-sm" onClick={() => toggleWatch(symbol)} aria-label={watch ? 'Remove from watchlist' : 'Add to watchlist'} title={watch ? 'Remove from watchlist' : 'Add to watchlist'}>
            <Star className={cn(watch && 'fill-warn text-warn')} />
          </Button>
        </div>
        <div className="truncate text-xs text-muted-foreground">{meta.name} · {meta.sector} · {meta.industry}</div>
      </div>
      <div>
        <div className="num text-xl font-semibold leading-tight">{fmtNum(q.last)}</div>
        <Change value={q.change} pct={q.changePct} className="text-xs" />
      </div>
      {!compact && (
        <div className="flex flex-wrap gap-x-5 gap-y-1 [&>*]:min-w-[64px]">
          <Stat label="Open" value={fmtNum(q.open)} />
          <Stat label="High" value={fmtNum(q.high)} />
          <Stat label="Low" value={fmtNum(q.low)} />
          <Stat label="Prev close" value={fmtNum(q.prevClose)} />
          <Stat label="Volume" value={fmtCompact(q.volume)} />
          {meta.marketCapCr !== null && <Stat label="M-cap" value={`${cur()}${fmtCompact(meta.marketCapCr * 1e7)}`} />}
        </div>
      )}
      {!compact && (
        <div className="w-full min-w-[200px] sm:w-auto sm:flex-1">
          <div className="flex justify-between text-[11px] text-muted-foreground">
            <span>52W L <span className="num">{fmtNum(q.low52)}</span></span>
            <span>52W H <span className="num">{fmtNum(q.high52)}</span></span>
          </div>
          <div className="relative mt-1 h-1 rounded bg-muted">
            <div className="absolute top-1/2 size-2 -translate-x-1/2 -translate-y-1/2 rounded-full bg-primary" style={{ left: `${rangePos * 100}%` }} />
          </div>
          <div className="mt-1 text-[10.5px] text-muted-foreground">Prices as of {q.asOf ? fmtDateTimeIST(q.asOf) : '—'}</div>
        </div>
      )}
    </div>
  )
}
