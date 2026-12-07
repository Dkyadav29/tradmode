import type { ReactNode } from 'react'
import { useNavigate, Link } from 'react-router-dom'
import { ArrowRight, BrainCircuit, CalendarClock, CandlestickChart, Eye, History, Newspaper, Star, TrendingDown, TrendingUp, Wallet } from 'lucide-react'
import { Badge, Card, CardBody, CardHeader } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { Table, TBody, TD, TH, THead, TR } from '@/components/ui/table'
import { Change, DataSourceBadge, EmptyState, PageHeader, PaperBadge } from '@/components/common'
import { Sparkline } from '@/components/common/Sparkline'
import { PortfolioSummary } from '@/components/portfolio/PortfolioSummary'
import { PerformanceChart } from '@/components/portfolio/PerformanceChart'
import { NewsCard } from '@/components/news/NewsTimeline'
import { allQuotes, getQuote, indexQuotes } from '@/data/provider'
import { getIndex, getStock } from '@/data/stocks'
import { allNews, NEWS_FEED_NOTE, upcomingEvents } from '@/data/news'
import { usePortfolio } from '@/hooks/usePortfolio'
import { useAppStore } from '@/store/useAppStore'
import { cn, fmtDate, fmtINR, fmtNum, fmtPct, toneClass } from '@/lib/utils'
import { useMarketVersion } from '@/hooks/useLiveUpdates'
import { marketInfo } from '@/lib/market'

export default function Dashboard() {
  const navigate = useNavigate()
  const selectSymbol = useAppStore((s) => s.selectSymbol)
  const setMode = useAppStore((s) => s.setMode)
  const watchlist = useAppStore((s) => s.watchlist).filter((s) => getStock(s))
  const toggleWatch = useAppStore((s) => s.toggleWatch)
  const recent = useAppStore((s) => s.recent).filter((s) => getStock(s))
  const analyses = useAppStore((s) => s.analyses)
  const orders = useAppStore((s) => s.orders)
  const pf = usePortfolio()
  useMarketVersion()
  const quotes = allQuotes().sort((a, b) => b.changePct - a.changePct)
  const gainers = quotes.slice(0, 5)
  const losers = [...quotes].reverse().slice(0, 5)
  const news = allNews().slice(0, 5)
  const events = upcomingEvents().slice(0, 6)
  const openOrders = orders.filter((o) => o.status === 'OPEN')

  const open = (symbol: string, mode: 'manual' | 'ai' = 'manual') => {
    selectSymbol(symbol)
    setMode(mode)
    navigate(mode === 'ai' ? '/analysis' : '/trade')
  }

  return (
    <div className="space-y-3">
      <PageHeader
        title="Dashboard"
        description="Market overview, your simulated portfolio and recent research."
        badges={<><DataSourceBadge showAsOf /><PaperBadge /></>}
        actions={
          <>
            <Button variant="buy" size="sm" onClick={() => open(recent[0] ?? marketInfo().defaultSymbol)}><CandlestickChart /> Manual trade</Button>
            <Button variant="ai" size="sm" onClick={() => open(recent[0] ?? marketInfo().defaultSymbol, 'ai')}><BrainCircuit /> AI analysis</Button>
          </>
        }
      />

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {indexQuotes().map((q) => (
          <Card key={q.symbol} className="cursor-pointer p-3 transition-colors hover:border-primary/40" onClick={() => navigate(`/markets?index=${q.symbol}`)}>
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0">
                <div className="truncate text-[11px] font-medium text-muted-foreground">{getIndex(q.symbol)?.name}</div>
                <div className="num text-[15px] font-semibold">{fmtNum(q.last)}</div>
                <Change value={q.change} pct={q.changePct} className="text-[11px]" />
              </div>
              <Sparkline symbol={q.symbol} n={60} width={80} height={32} />
            </div>
          </Card>
        ))}
      </div>

      <div className="grid gap-3 xl:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
        <Card>
          <CardHeader title="Portfolio summary" icon={<Wallet />} actions={<Button variant="ghost" size="xs" asChild><Link to="/portfolio">Details <ArrowRight /></Link></Button>} />
          <CardBody className="space-y-3">
            <PortfolioSummary pf={pf} />
            <PerformanceChart curve={pf.curve} height={200} />
          </CardBody>
        </Card>
        <Card>
          <CardHeader title="Watchlist" icon={<Star />} subtitle="Click to trade" />
          {watchlist.length === 0 ? (
            <EmptyState title="Watchlist is empty" description="Star a stock from its overview to add it." />
          ) : (
            <Table>
              <TBody>
                {watchlist.map((s) => {
                  const q = getQuote(s)
                  return (
                    <TR key={s} className="cursor-pointer" onClick={() => open(s)}>
                      <TD>
                        <div className="font-medium">{s}</div>
                        <div className="max-w-[140px] truncate text-[10.5px] text-muted-foreground">{getStock(s)?.name}</div>
                      </TD>
                      <TD><Sparkline symbol={s} /></TD>
                      <TD className="text-right">
                        <div className="num">{fmtNum(q.last)}</div>
                        <Change pct={q.changePct} showAbs={false} className="text-[11px]" />
                      </TD>
                      <TD className="w-8 text-right">
                        <Button variant="ghost" size="icon-sm" aria-label={`Remove ${s} from watchlist`} onClick={(e) => { e.stopPropagation(); toggleWatch(s) }}>
                          <Star className="fill-warn text-warn" />
                        </Button>
                      </TD>
                    </TR>
                  )
                })}
              </TBody>
            </Table>
          )}
        </Card>
      </div>

      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-4">
        <MoversCard title="Top gainers" icon={<TrendingUp />} rows={gainers} onOpen={open} />
        <MoversCard title="Top losers" icon={<TrendingDown />} rows={losers} onOpen={open} />
        <Card>
          <CardHeader title="Active simulated trades" icon={<CandlestickChart />} />
          <CardBody className="space-y-1.5">
            {pf.holdings.length === 0 && openOrders.length === 0 && <EmptyState title="No active trades" className="py-4" />}
            {pf.holdings.slice(0, 5).map((h) => (
              <button key={h.key} onClick={() => open(h.symbol)} className="flex w-full items-center justify-between rounded px-1 py-0.5 text-left text-[12px] hover:bg-accent/50">
                <span><span className="font-medium">{h.symbol}</span> <span className="text-muted-foreground">× {h.qty}</span></span>
                <span className={cn('num', toneClass(h.unrealizedPct))}>{fmtPct(h.unrealizedPct)}</span>
              </button>
            ))}
            {openOrders.map((o) => (
              <div key={o.id} className="flex items-center justify-between px-1 text-[12px]">
                <span><Badge tone="warn">OPEN</Badge> {o.side} {o.qty} {o.symbol}</span>
                <span className="num text-muted-foreground">@ {fmtNum(o.limitPrice ?? o.triggerPrice ?? 0)}</span>
              </div>
            ))}
          </CardBody>
        </Card>
        <Card>
          <CardHeader title="Recently viewed" icon={<Eye />} />
          <CardBody className="flex flex-wrap gap-1.5">
            {recent.map((s) => {
              const q = getQuote(s)
              return (
                <button key={s} onClick={() => open(s)} className="rounded-md border px-2 py-1 text-left hover:bg-accent/50">
                  <div className="text-[12px] font-medium">{s}</div>
                  <Change pct={q.changePct} showAbs={false} className="text-[10.5px]" />
                </button>
              )
            })}
          </CardBody>
        </Card>
      </div>

      <div className="grid gap-3 xl:grid-cols-3">
        <Card className="xl:col-span-2">
          <CardHeader title="Recent company & market news" icon={<Newspaper />} actions={<Button variant="ghost" size="xs" asChild><Link to="/news">All news <ArrowRight /></Link></Button>} />
          <CardBody className="space-y-2">
            {news.length === 0 && <EmptyState title="News feed not connected" description={NEWS_FEED_NOTE} className="py-4" />}
            {news.map((n) => <NewsCard key={n.id} item={n} compact />)}
          </CardBody>
        </Card>
        <div className="space-y-3">
          <Card className="border-ai/30">
            <CardHeader title="Historical analysis summaries" icon={<History />} />
            <CardBody className="space-y-1.5 text-[12px]">
              {Object.keys(analyses).length === 0 ? (
                <EmptyState title="No saved analyses" description="Run AI Historical Analysis and attach it to a trade." className="py-4" action={<Button variant="ai" size="xs" onClick={() => open(recent[0] ?? marketInfo().defaultSymbol, 'ai')}>Start an analysis</Button>} />
              ) : (
                Object.entries(analyses).map(([s, a]) => (
                  <button key={s} onClick={() => open(s, 'ai')} className="flex w-full items-center justify-between rounded px-1 py-0.5 text-left hover:bg-accent/50">
                    <span><span className="font-medium">{s}</span> <span className="text-muted-foreground">· {a.holdingPeriod}d · n={a.sampleSize}</span></span>
                    <span className="text-muted-foreground">median <span className={cn('num', toneClass(a.medianReturn ?? 0))}>{fmtPct(a.medianReturn)}</span></span>
                  </button>
                ))
              )}
            </CardBody>
          </Card>
          <Card>
            <CardHeader title="Upcoming earnings & events" icon={<CalendarClock />} subtitle="Results dates arrive with the corporate-events feed" />
            <CardBody className="space-y-1 text-[12px]">
              {events.length === 0 && <EmptyState title="No scheduled events" className="py-4" />}
              {events.map((e) => (
                <button key={e.symbol} onClick={() => open(e.symbol)} className="flex w-full justify-between rounded px-1 py-0.5 hover:bg-accent/50">
                  <span className="font-medium">{e.symbol}</span>
                  <span className="text-muted-foreground">{fmtDate(e.date)} · results</span>
                </button>
              ))}
            </CardBody>
          </Card>
          <Card>
            <CardHeader title="Simulated cash" />
            <CardBody className="text-[12px] text-muted-foreground">
              <span className="num text-[15px] font-semibold text-foreground">{fmtINR(pf.cash, true)}</span> available of {fmtINR(pf.initialCash, true)} starting balance. Reset your paper account anytime from Settings.
            </CardBody>
          </Card>
        </div>
      </div>
    </div>
  )
}

function MoversCard({ title, icon, rows, onOpen }: { title: string; icon: ReactNode; rows: ReturnType<typeof allQuotes>; onOpen: (s: string) => void }) {
  return (
    <Card>
      <CardHeader title={title} icon={icon} subtitle="TrdoMode universe · last session" />
      <Table>
        <THead>
          <TR>
            <TH>Stock</TH>
            <TH className="text-right">LTP</TH>
            <TH className="text-right">Chg</TH>
          </TR>
        </THead>
        <TBody>
          {rows.map((q) => (
            <TR key={q.symbol} className="cursor-pointer" onClick={() => onOpen(q.symbol)}>
              <TD className="font-medium">{q.symbol}</TD>
              <TD className="num text-right">{fmtNum(q.last)}</TD>
              <TD className="text-right"><Change pct={q.changePct} showAbs={false} /></TD>
            </TR>
          ))}
        </TBody>
      </Table>
    </Card>
  )
}
