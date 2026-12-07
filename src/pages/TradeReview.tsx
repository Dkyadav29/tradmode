import { useEffect, useMemo, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { ArrowLeft, Save } from 'lucide-react'
import { Badge, Card, CardBody, CardHeader, Textarea } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { EmptyState, Notice, PageHeader, PaperBadge, Stat } from '@/components/common'
import { StockChart } from '@/components/stock/StockChart'
import { TransactionCostBreakdown } from '@/components/trading/TransactionCostBreakdown'
import { NewsTimeline } from '@/components/news/NewsTimeline'
import { usePortfolio } from '@/hooks/usePortfolio'
import { journalRows, reviewPath } from '@/lib/journal'
import { roundTrip } from '@/lib/charges'
import { allNews } from '@/data/news'
import { getDaily, sessionIndex } from '@/data/provider'
import { useAppStore } from '@/store/useAppStore'
import { fmtDate, fmtDateTimeIST, fmtINR, fmtNum, fmtPct } from '@/lib/utils'

export default function TradeReview() {
  const { id } = useParams()
  const pf = usePortfolio()
  const cfg = useAppStore((s) => s.chargeConfig)
  const update = useAppStore((s) => s.updateJournal)
  const indicators = useAppStore((s) => s.indicators)
  const order = pf.orders.find((o) => o.id === id)
  const row = useMemo(() => (order ? journalRows([order], pf)[0] : null), [order, pf])
  const [rationale, setRationale] = useState(order?.rationale ?? '')
  const [lessons, setLessons] = useState(order?.lessons ?? '')
  const [savedAt, setSavedAt] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState<string | null>(null)
  useEffect(() => {
    setRationale(order?.rationale ?? '')
    setLessons(order?.lessons ?? '')
  }, [order?.id])

  const candles = useMemo(() => {
    if (!order) return []
    const i = sessionIndex(order.sessionDate)
    return getDaily(order.symbol).slice(Math.max(0, i - 60))
  }, [order])
  const news = useMemo(() => {
    const ids = new Set(order?.newsIds ?? [])
    return allNews().filter((n) => ids.has(n.id))
  }, [order])

  if (!order || !row) {
    return <Card><EmptyState title="Journal entry not found" description="It may belong to a paper account that was reset." action={<Button size="sm" asChild><Link to="/journal">Back to journal</Link></Button>} /></Card>
  }

  const path = order.side === 'BUY' ? reviewPath(order) : null
  const closed = pf.closed.find((c) => c.orderId === order.id)
  const plan = order.side === 'BUY' && order.price !== null && order.stopLoss && order.target
    ? { win: roundTrip(cfg, order.product, order.qty, order.price, order.target).netPnl, loss: roundTrip(cfg, order.product, order.qty, order.price, order.stopLoss).netPnl }
    : null
  const firstHit = path && (path.targetHit || path.stopHit)
    ? path.targetHit && (!path.stopHit || path.targetHit <= path.stopHit) ? `Target touched first on ${fmtDate(path.targetHit)}` : `Stop-loss touched first on ${fmtDate(path.stopHit!)}`
    : path ? 'Neither stop nor target has been touched since entry' : null

  const dirty = rationale !== (order.rationale ?? '') || lessons !== (order.lessons ?? '')

  return (
    <div className="space-y-3">
      <PageHeader
        title={`Trade review · ${order.symbol} ${order.side}`}
        description={`${order.qty} @ ${order.price !== null ? fmtNum(order.price) : 'pending'} · session ${order.sessionDate}${order.seeded ? ' (seeded demo trade)' : ` · placed ${fmtDateTimeIST(order.createdAt)}`}`}
        badges={<><PaperBadge /><Badge tone={order.status === 'EXECUTED' ? 'up' : 'warn'}>{order.status}</Badge></>}
        actions={<Button variant="outline" size="sm" asChild><Link to="/journal"><ArrowLeft /> Journal</Link></Button>}
      />

      <div className="grid gap-3 lg:grid-cols-2">
        <Card>
          <CardHeader title="Original thesis" subtitle="What was known and planned at decision time" />
          <CardBody className="space-y-3">
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <Stat label="Entry" value={order.price !== null ? fmtNum(order.price) : '—'} />
              <Stat label="Stop-loss" value={order.stopLoss ? fmtNum(order.stopLoss) : '—'} />
              <Stat label="Target" value={order.target ? fmtNum(order.target) : '—'} />
              <Stat label="Planned risk : reward" value={plan && plan.loss < 0 ? `1 : ${(plan.win / -plan.loss).toFixed(2)}` : '—'} sub={plan ? `Risk ${fmtINR(plan.loss, true)}` : undefined} />
            </div>
            <div>
              <div className="mb-1 text-[11px] font-medium text-muted-foreground">Trade rationale</div>
              <Textarea rows={3} value={rationale} onChange={(e) => setRationale(e.target.value)} placeholder="Why was this trade taken?" />
            </div>
            <div>
              <div className="mb-1 text-[11px] font-medium text-muted-foreground">Historical comparison used</div>
              {order.analysis ? (
                <div className="rounded-md border border-ai/30 bg-ai/5 p-2 text-[12px]">
                  Analysis as of {order.analysis.anchorDate}: n = {order.analysis.sampleSize} matches, {order.analysis.holdingPeriod}-session hold. Median past outcome {fmtPct(order.analysis.medianReturn)}, positive in {fmtPct(order.analysis.positiveFrequency, 0, false)} of matches, benchmark median {fmtPct(order.analysis.benchmarkMedian)}.
                  <div className="mt-1 text-[10.5px] text-muted-foreground">Match entries: {order.analysis.matchDates.slice(0, 6).join(', ')}{order.analysis.matchDates.length > 6 ? '…' : ''}</div>
                </div>
              ) : (
                <p className="text-[12px] text-muted-foreground">None attached. Use “Attach to next trade” in AI Historical Analysis before ordering.</p>
              )}
            </div>
          </CardBody>
        </Card>

        <Card>
          <CardHeader title="Outcome" subtitle="Measured from exchange prices after the entry session" />
          <CardBody className="space-y-3">
            {order.side === 'BUY' && path && (
              <>
                <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                  <Stat label="Last price" value={fmtNum(path.ltp)} />
                  <Stat label="Marked P&L (net of entry charges)" value={row.pnl !== null ? fmtINR(row.pnl) : '—'} tone={row.pnl ?? 0} sub={fmtPct(row.pnlPct)} />
                  <Stat label="Max favourable since entry" value={fmtPct(path.mfe)} tone={path.mfe} />
                  <Stat label="Max adverse since entry" value={fmtPct(path.mae)} tone={path.mae} />
                </div>
                <Notice tone={path.stopHit && (!path.targetHit || path.stopHit < path.targetHit) ? 'warn' : 'info'}>
                  {firstHit}. {path.sessions} sessions observed. Daily bars cannot tell which level printed first within a single day.
                </Notice>
              </>
            )}
            {order.side === 'SELL' && (
              closed ? (
                <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                  <Stat label="Exit price" value={fmtNum(closed.exitPrice)} />
                  <Stat label="Average cost" value={fmtNum(closed.avgCost)} />
                  <Stat label="Gross" value={fmtINR(closed.gross)} tone={closed.gross} />
                  <Stat label="Net after all charges" value={fmtINR(closed.net)} tone={closed.net} />
                </div>
              ) : <p className="text-[12px] text-muted-foreground">Order not executed.</p>
            )}
            {order.status === 'OPEN' && <Notice tone="warn">This order is still resting and has no outcome.</Notice>}
            <div>
              <div className="mb-1 text-[11px] font-medium text-muted-foreground">Lessons learned</div>
              <Textarea rows={3} value={lessons} onChange={(e) => setLessons(e.target.value)} placeholder="What would you repeat or change?" />
            </div>
            <div className="flex items-center justify-end gap-2">
              {saveError && <span role="alert" className="text-[11px] text-down">{saveError}</span>}
              {savedAt && !dirty && !saveError && <span className="text-[11px] text-muted-foreground">Saved {savedAt}</span>}
              <Button
                size="sm"
                disabled={!dirty || saving}
                onClick={async () => {
                  setSaving(true)
                  setSaveError(null)
                  try {
                    await update(order.id, { rationale: rationale.trim() || undefined, lessons: lessons.trim() || undefined })
                    setSavedAt(new Date().toLocaleTimeString())
                  } catch (e) {
                    setSaveError(e instanceof Error ? e.message : String(e))
                  } finally {
                    setSaving(false)
                  }
                }}
              >
                <Save /> Save notes
              </Button>
            </div>
          </CardBody>
        </Card>
      </div>

      <div className="grid gap-3 lg:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
        <Card>
          <CardHeader title="Price path around the trade" subtitle="Entry/exit markers · stop and target lines" />
          <StockChart
            candles={candles}
            height={300}
            indicators={{ ...indicators, rsi: false, macd: false }}
            markers={[{ date: order.sessionDate, side: order.side, text: `${order.side} ${order.qty}` }]}
            priceLines={[
              ...(order.price !== null ? [{ price: order.price, title: 'Entry', tone: 'primary' as const }] : []),
              ...(order.stopLoss ? [{ price: order.stopLoss, title: 'Stop', tone: 'down' as const, dashed: true }] : []),
              ...(order.target ? [{ price: order.target, title: 'Target', tone: 'up' as const, dashed: true }] : []),
            ]}
            showTools={false}
          />
        </Card>
        <Card>
          <CardHeader title="Costs" />
          <CardBody>
            <TransactionCostBreakdown {...(order.side === 'BUY' ? { buy: order.charges } : { sell: order.charges })} hideZero />
          </CardBody>
        </Card>
      </div>

      <Card>
        <CardHeader title="News available at decision time" subtitle="Items published on or before the entry session, as recorded with the order" />
        <CardBody>
          <NewsTimeline items={news} symbol={order.symbol} compact empty="No news was recorded with this order." />
        </CardBody>
      </Card>
      <p className="text-[11px] text-muted-foreground">
        This review compares recorded inputs with the subsequent price path. It is a calculation over observable data, not a judgement of whether the decision was correct.
      </p>
    </div>
  )
}
