import { useMemo } from 'react'
import { ExternalLink } from 'lucide-react'
import type { NewsItem } from '@/types'
import { measuredMove } from '@/lib/newsImpact'
import { Badge } from '@/components/ui/primitives'
import { EmptyState, SentimentBadge } from '@/components/common'
import { cn, fmtDateTimeIST, fmtPct, toneClass } from '@/lib/utils'

/** Single news item with timing evidence. */
export function NewsCard({ item, symbol, compact }: { item: NewsItem; symbol?: string; compact?: boolean }) {
  const move = useMemo(() => measuredMove(item, symbol ?? item.symbols[0]), [item, symbol])
  const afterClose = item.publishedAt.slice(11, 16) > '15:30'
  return (
    <article className="group rounded-md border bg-card p-2.5">
      <div className="flex flex-wrap items-center gap-1.5 text-[10.5px] text-muted-foreground">
        <span>{fmtDateTimeIST(item.publishedAt)}</span>
        <span>·</span>
        <span>{item.source}</span>
        <Badge tone="outline">{item.category}</Badge>
        <SentimentBadge s={item.sentiment} />
        {item.symbols.length === 0 ? <Badge tone="muted">Market-wide</Badge> : item.symbols.slice(0, 3).map((s) => <Badge key={s} tone="primary">{s}</Badge>)}
        {item.symbols.length > 3 && <Badge tone="muted">+{item.symbols.length - 3}</Badge>}
        {item.sourceKind === 'demo' && <Badge tone="warn">Demo</Badge>}
        {item.tagger === 'rules' && <span title="Category and sentiment were assigned automatically by keyword rules and can be wrong." className="cursor-help underline decoration-dotted">auto-tagged</span>}
      </div>
      <h4 className="mt-1 text-[13px] font-medium leading-snug">{item.headline}</h4>
      {!compact && item.summary && <p className="mt-0.5 text-[12px] text-muted-foreground">{item.summary}</p>}
      <div className="mt-1.5 flex flex-wrap items-center justify-between gap-2 text-[11px]">
        {move ? (
          <span className="text-muted-foreground" title="Measured on the first tradable session. Co-occurrence is not evidence of cause.">
            {move.symbol} on {move.sessionDate}
            {afterClose && ' (next session; published after close)'}: <span className={cn('num', toneClass(move.dayReturn))}>{fmtPct(move.dayReturn)}</span>
            {move.next3Return !== null && <> · next 3: <span className={cn('num', toneClass(move.next3Return))}>{fmtPct(move.next3Return)}</span></>}
            {' · '}
            <span className={move.label === 'Unusual move' ? 'text-warn' : ''}>{move.label} ({move.zScore.toFixed(1)}σ)</span>
          </span>
        ) : (
          <span className="text-muted-foreground">Price move not measurable</span>
        )}
        <a href={item.url} target="_blank" rel="noreferrer noopener" className="inline-flex items-center gap-1 text-primary hover:underline" title={item.sourceKind === 'demo' ? 'Placeholder link — demo items have no real source article' : 'Open the source article'}>
          Source{item.sourceKind === 'demo' ? ' (demo)' : ''} <ExternalLink className="size-3" />
        </a>
      </div>
    </article>
  )
}

/** Chronological news list with a vertical timeline rail. */
export function NewsTimeline({ items, symbol, compact, empty }: { items: NewsItem[]; symbol?: string; compact?: boolean; empty?: string }) {
  if (!items.length) return <EmptyState title="No news in this range" description={empty ?? 'Try widening the date range or clearing filters.'} />
  return (
    <ol className="relative space-y-2 pl-4 before:absolute before:bottom-2 before:left-[5px] before:top-2 before:w-px before:bg-border">
      {items.map((n) => (
        <li key={n.id} className="relative">
          <span className={cn('absolute -left-4 top-3 size-[11px] rounded-full border-2 border-background', n.sentiment === 'positive' ? 'bg-up' : n.sentiment === 'negative' ? 'bg-down' : 'bg-muted-foreground')} />
          <NewsCard item={n} symbol={symbol} compact={compact} />
        </li>
      ))}
    </ol>
  )
}

export function CausationNote({ className }: { className?: string }) {
  return (
    <p className={cn('text-[11px] text-muted-foreground', className)}>
      Moves are measured on the first session the market could react (after-close items map to the next session) and scaled by the stock’s trailing volatility. A same-day move shows timing, not cause; other news, sector flows or market moves may explain it.
    </p>
  )
}
