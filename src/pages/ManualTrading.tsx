import { useCallback, useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { BrainCircuit, Calculator, ListOrdered, Newspaper, Wallet } from 'lucide-react'
import type { Candle } from '@/types'
import { Card, CardBody, CardHeader } from '@/components/ui/primitives'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/overlays'
import { PaperBadge, PageHeader, ErrorBoundary, Stat, EmptyState } from '@/components/common'
import { StockOverview } from '@/components/stock/StockOverview'
import { StockSearch } from '@/components/stock/StockSearch'
import { ChartToolbar } from '@/components/stock/ChartToolbar'
import { StockChart, type ChartPriceLine, type ForecastPoint } from '@/components/stock/StockChart'
import { ForecastPanel } from '@/components/stock/ForecastPanel'
import { NextMovePanel } from '@/components/stock/NextMovePanel'
import { CandleDetail } from '@/components/stock/CandleDetail'
import { OrderEntryPanel } from '@/components/trading/OrderEntryPanel'
import { TradeSetupCard, type TicketPreset } from '@/components/trading/TradeSetupCard'
import { OrderBook } from '@/components/trading/OrderBook'
import { ExpenseCalculator } from '@/components/trading/ExpenseCalculator'
import { NewsTimeline, CausationNote } from '@/components/news/NewsTimeline'
import { Button } from '@/components/ui/button'
import { useChartData } from '@/hooks/useChartData'
import { usePortfolio } from '@/hooks/usePortfolio'
import { newsForSymbol } from '@/data/news'
import { getQuote } from '@/data/provider'
import { getStock } from '@/data/stocks'
import { useAppStore } from '@/store/useAppStore'
import { fmtINR, fmtNum, fmtPct } from '@/lib/utils'
import { Link } from 'react-router-dom'
import { useMarketVersion } from '@/hooks/useLiveUpdates'
import { marketInfo } from '@/lib/market'

export default function ManualTrading() {
  const symbol = useAppStore((s) => s.selectedSymbol)
  const selectSymbol = useAppStore((s) => s.selectSymbol)
  const indicators = useAppStore((s) => s.indicators)
  const analysis = useAppStore((s) => s.analyses[symbol])
  const [params] = useSearchParams()
  const { candles, warmup, intraday, markers, minuteStatus, minuteMessage } = useChartData(symbol)
  const [lines, setLines] = useState<ChartPriceLine[]>([])
  const [sel, setSel] = useState<{ c: Candle; prev?: Candle } | null>(null)
  const onLines = useCallback((l: ChartPriceLine[]) => setLines(l), [])
  const [nextLines, setNextLines] = useState<ChartPriceLine[]>([])
  const onNextLines = useCallback((l: ChartPriceLine[]) => setNextLines(l), [])
  const [cone, setCone] = useState<ForecastPoint[] | undefined>(undefined)
  const onCone = useCallback((p: ForecastPoint[] | undefined) => setCone(p), [])
  const [preset, setPreset] = useState<TicketPreset | null>(null)
  const pf = usePortfolio()
  const position = pf.holdings.filter((h) => h.symbol === symbol)
  useMarketVersion()
  const news = newsForSymbol(symbol, false).slice(0, 25)

  useEffect(() => {
    const s = params.get('symbol')
    if (s && getStock(s) && s !== symbol) selectSymbol(s)
  }, [params, symbol, selectSymbol])
  useEffect(() => setSel(null), [symbol, candles])
  useEffect(() => setPreset(null), [symbol])

  return (
    <div className="space-y-3">
      <PageHeader
        title="Manual Trading"
        description="Chart, plan and record simulated trades with estimated charges."
        badges={<PaperBadge />}
        actions={<StockSearch className="w-64" placeholder="Change stock…" onSelect={selectSymbol} />}
      />
      <Card className="p-3">
        <StockOverview symbol={symbol} />
      </Card>

      <div className="grid gap-3 xl:grid-cols-[minmax(0,1fr)_340px]">
        <div className="min-w-0 space-y-3">
          <Card>
            <CardHeader title={`${symbol} price chart`} subtitle={minuteStatus === 'loading' ? 'Loading 1-minute prices…' : minuteStatus === 'error' && !intraday ? `${minuteMessage ?? '1-minute prices unavailable'} Showing daily bars.` : intraday ? `Intraday bars · times in ${marketInfo().tzLabel}` : 'Daily bars · split/bonus-adjusted'} actions={<ChartToolbar />} />
            <ErrorBoundary label="Chart">
              <StockChart candles={candles} warmup={warmup} intraday={intraday} indicators={indicators} priceLines={intraday ? [...lines, ...nextLines] : lines} markers={markers} onSelect={(c, prev) => setSel({ c, prev })} height={420} forecast={cone} />
            </ErrorBoundary>
            {intraday && (
              <div className="border-t p-2">
                <ErrorBoundary label="Next move">
                  <NextMovePanel symbol={symbol} onLines={onNextLines} onUse={setPreset} />
                </ErrorBoundary>
              </div>
            )}
            <div className="border-t p-2">
              <ErrorBoundary label="Forecast">
                <ForecastPanel symbol={symbol} intraday={intraday} onPoints={onCone} />
              </ErrorBoundary>
            </div>
            <div className="border-t p-2">
              {sel ? (
                <CandleDetail symbol={symbol} candle={sel.c} prev={sel.prev} onClose={() => setSel(null)} />
              ) : (
                <p className="text-[11px] text-muted-foreground">Click any candle to inspect it. Arrows mark your simulated entries (B) and exits (S); lines show the ticket’s entry, stop and target.</p>
              )}
            </div>
          </Card>

          <Card>
            <Tabs defaultValue="orders">
              <div className="border-b px-3 py-2">
                <TabsList>
                  <TabsTrigger value="orders"><ListOrdered /> Orders</TabsTrigger>
                  <TabsTrigger value="calc"><Calculator /> Expense calculator</TabsTrigger>
                  <TabsTrigger value="position"><Wallet /> Position</TabsTrigger>
                </TabsList>
              </div>
              <TabsContent value="orders">
                <OrderBook symbol={symbol} limit={12} />
              </TabsContent>
              <TabsContent value="calc" className="p-3">
                <ExpenseCalculator key={symbol} symbol={symbol} defaultPrice={getQuote(symbol).last} />
              </TabsContent>
              <TabsContent value="position" className="p-3">
                {position.length === 0 ? (
                  <EmptyState title={`No open position in ${symbol}`} description="Simulated buys will appear here with average cost and charges." />
                ) : (
                  position.map((h) => (
                    <div key={h.key} className="grid grid-cols-2 gap-3 sm:grid-cols-6">
                      <Stat label="Product" value={h.product === 'CNC' ? 'Delivery' : 'Intraday'} />
                      <Stat label="Quantity" value={h.qty} />
                      <Stat label="Average cost" value={fmtNum(h.avgPrice)} />
                      <Stat label="Marked value" value={fmtINR(h.marketValue)} sub={`LTP ${fmtNum(h.ltp)}`} />
                      <Stat label="Unrealised" value={fmtINR(h.unrealized)} tone={h.unrealized} sub={fmtPct(h.unrealizedPct)} />
                      <Stat label="Charges paid" value={fmtINR(h.chargesPaid)} />
                    </div>
                  ))
                )}
              </TabsContent>
            </Tabs>
          </Card>
        </div>

        <div className="space-y-3">
          <ErrorBoundary label="Trade setup">
            <TradeSetupCard symbol={symbol} onUse={setPreset} />
          </ErrorBoundary>
          <Card>
            <CardHeader title="Order ticket" subtitle={`${symbol} · last price ${fmtNum(getQuote(symbol).last)}`} />
            <CardBody>
              <OrderEntryPanel symbol={symbol} onLinesChange={onLines} preset={preset} />
            </CardBody>
          </Card>
          <Card className="border-ai/30">
            <CardHeader title="Historical context" icon={<BrainCircuit />} actions={<Button variant="ai" size="xs" asChild><Link to="/analysis">Open AI analysis</Link></Button>} />
            <CardBody className="text-[12px]">
              {analysis ? (
                <div className="space-y-1">
                  <div className="text-muted-foreground">Last analysis ({analysis.anchorDate}, {analysis.holdingPeriod}-session hold, n = {analysis.sampleSize})</div>
                  <div className="flex justify-between"><span>Median past outcome</span><span className="num">{fmtPct(analysis.medianReturn)}</span></div>
                  <div className="flex justify-between"><span>Positive in past matches</span><span className="num">{fmtPct(analysis.positiveFrequency, 0, false)}</span></div>
                  <div className="flex justify-between"><span>Benchmark median</span><span className="num">{fmtPct(analysis.benchmarkMedian)}</span></div>
                  <p className="pt-1 text-[10.5px] text-muted-foreground">Attached to the next simulated order as journal context. Historical observation, not a forecast.</p>
                </div>
              ) : (
                <p className="text-muted-foreground">No saved analysis for {symbol}. Run one in AI Historical Analysis to attach historical context to your journal.</p>
              )}
            </CardBody>
          </Card>
          <Card>
            <CardHeader title="News timeline" subtitle={symbol} icon={<Newspaper />} />
            <div className="max-h-[520px] overflow-y-auto p-3">
              <CausationNote className="mb-2" />
              <NewsTimeline items={news} symbol={symbol} compact />
            </div>
          </Card>
        </div>
      </div>
    </div>
  )
}
