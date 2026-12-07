import { useMemo, useState } from 'react'
import { Search } from 'lucide-react'
import type { NewsCategory, Sentiment } from '@/types'
import { Card, CardBody, CardHeader, Field, Input, Select, Segmented } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { DataSourceBadge, Notice, PageHeader } from '@/components/common'
import { NewsTimeline, CausationNote } from '@/components/news/NewsTimeline'
import { StockChart, type ChartMarker } from '@/components/stock/StockChart'
import { allNews, NEWS_CATEGORIES, NEWS_FEED_CONNECTED, NEWS_FEED_NOTE } from '@/data/news'
import { STOCKS } from '@/data/stocks'
import { benchmarkSymbol, getDaily } from '@/data/provider'
import { marketInfo } from '@/lib/market'
import { DATASET_END, addDays } from '@/data/calendar'
import { useAppStore } from '@/store/useAppStore'
import { cn } from '@/lib/utils'
import { useMarketVersion } from '@/hooks/useLiveUpdates'

const PAGE = 30

export default function News() {
  const selected = useAppStore((s) => s.selectedSymbol)
  const indicators = useAppStore((s) => s.indicators)
  const [symbol, setSymbol] = useState<string>(selected)
  const [cats, setCats] = useState<Set<NewsCategory>>(new Set())
  const [sentiment, setSentiment] = useState<'all' | Sentiment>('all')
  const [scope, setScope] = useState<'stock' | 'market' | 'all'>('stock')
  const [from, setFrom] = useState(addDays(DATASET_END, -365))
  const [to, setTo] = useState(DATASET_END)
  const [q, setQ] = useState('')
  const [limit, setLimit] = useState(PAGE)

  const mv = useMarketVersion()
  const items = useMemo(
    () =>
      allNews().filter((n) => {
        if (scope === 'stock' && !n.symbols.includes(symbol)) return false
        if (scope === 'market' && n.symbols.length !== 0) return false
        if (cats.size && !cats.has(n.category)) return false
        if (sentiment !== 'all' && n.sentiment !== sentiment) return false
        if (from && n.sessionDate < from) return false
        if (to && n.sessionDate > to) return false
        if (q && !(n.headline + ' ' + n.summary).toLowerCase().includes(q.toLowerCase())) return false
        return true
      }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [symbol, cats, sentiment, scope, from, to, q, mv],
  )

  const candles = useMemo(() => {
    const d = getDaily(scope === 'market' ? benchmarkSymbol() : symbol)
    return d.filter((c) => (c.time as string) >= from && (c.time as string) <= to)
  }, [symbol, scope, from, to, mv])
  const markers = useMemo<ChartMarker[]>(() => items.map((n) => ({ date: n.sessionDate, text: '', sentiment: n.sentiment })), [items])

  const toggleCat = (c: NewsCategory) =>
    setCats((s) => {
      const n = new Set(s)
      if (n.has(c)) n.delete(c)
      else n.add(c)
      return n
    })

  return (
    <div className="space-y-3">
      <PageHeader title="Market News" description="Company, sector and market events with the price behaviour around them." badges={<DataSourceBadge />} />
      {!NEWS_FEED_CONNECTED && <Notice tone="warn" title="News feed not connected">{NEWS_FEED_NOTE}</Notice>}
      <Card>
        <CardHeader title="Filters" />
        <CardBody className="space-y-2.5">
          <div className="grid grid-cols-2 gap-2 md:grid-cols-6">
            <Field label="Scope">
              <Segmented value={scope} onChange={(v) => { setScope(v); setLimit(PAGE) }} options={[{ value: 'stock', label: 'Stock' }, { value: 'market', label: 'Market' }, { value: 'all', label: 'All' }]} />
            </Field>
            <Field label="Stock">
              <Select value={symbol} disabled={scope !== 'stock'} onChange={(e) => { setSymbol(e.target.value); setLimit(PAGE) }}>
                {STOCKS.map((s) => <option key={s.symbol}>{s.symbol}</option>)}
              </Select>
            </Field>
            <Field label="Sentiment">
              <Select value={sentiment} onChange={(e) => setSentiment(e.target.value as typeof sentiment)}>
                <option value="all">All</option>
                <option value="positive">Positive</option>
                <option value="neutral">Neutral</option>
                <option value="negative">Negative</option>
              </Select>
            </Field>
            <Field label="From"><Input type="date" value={from} max={to} onChange={(e) => setFrom(e.target.value)} /></Field>
            <Field label="To"><Input type="date" value={to} min={from} max={DATASET_END} onChange={(e) => setTo(e.target.value)} /></Field>
            <Field label="Search">
              <div className="relative">
                <Search className="absolute left-2 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
                <Input className="pl-7" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Headline text" />
              </div>
            </Field>
          </div>
          <div className="flex flex-wrap gap-1">
            {NEWS_CATEGORIES.map((c) => (
              <button key={c} onClick={() => toggleCat(c)} aria-pressed={cats.has(c)} className={cn('rounded-full border px-2 py-0.5 text-[11px] transition-colors', cats.has(c) ? 'border-primary bg-primary/15 text-primary' : 'text-muted-foreground hover:text-foreground')}>
                {c}
              </button>
            ))}
            {cats.size > 0 && <Button variant="ghost" size="xs" onClick={() => setCats(new Set())}>Clear categories</Button>}
          </div>
        </CardBody>
      </Card>

      <div className="grid gap-3 xl:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)]">
        <Card className="h-fit xl:sticky xl:top-24">
          <CardHeader title={`${scope === 'market' ? marketInfo().benchmarkName : symbol} with news markers`} subtitle="Circles mark the first tradable session for each filtered item (green positive · red negative · grey neutral)" />
          <StockChart candles={candles} indicators={{ ...indicators, rsi: false, macd: false }} markers={markers} height={340} showTools={false} />
          <CausationNote className="border-t p-2" />
        </Card>
        <Card>
          <CardHeader title={`${items.length} item${items.length === 1 ? '' : 's'}`} subtitle="Newest first" />
          <CardBody>
            <NewsTimeline items={items.slice(0, limit)} symbol={scope === 'stock' ? symbol : undefined} />
            {items.length > limit && (
              <div className="mt-2 flex justify-center">
                <Button variant="outline" size="sm" onClick={() => setLimit((l) => l + PAGE)}>Show more ({items.length - limit} remaining)</Button>
              </div>
            )}
          </CardBody>
        </Card>
      </div>
    </div>
  )
}
