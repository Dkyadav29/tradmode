import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { Ban } from 'lucide-react'
import type { Order } from '@/types'
import { Badge, Card, CardBody, CardHeader, Field, Input, Select } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/overlays'
import { Table, TBody, TD, TH, THead, TR, SortTH, useSort } from '@/components/ui/table'
import { DataSourceBadge, EmptyState, PageHeader, PaperBadge } from '@/components/common'
import { PortfolioSummary } from '@/components/portfolio/PortfolioSummary'
import { PerformanceChart } from '@/components/portfolio/PerformanceChart'
import { AllocationBars } from '@/components/portfolio/AllocationBars'
import { HoldingsTable } from '@/components/portfolio/HoldingsTable'
import { usePortfolio } from '@/hooks/usePortfolio'
import { journalRows, type JournalRow } from '@/lib/journal'
import { type ClosedLot } from '@/lib/portfolio'
import { useAppStore } from '@/store/useAppStore'
import { cn, fmtINR, fmtNum, fmtPct, toneClass } from '@/lib/utils'

export default function Portfolio() {
  const pf = usePortfolio()
  const cancel = useAppStore((s) => s.cancelOrder)
  const delivery = pf.holdings.filter((h) => h.product === 'CNC')
  const intraday = pf.holdings.filter((h) => h.product === 'MIS')
  const openOrders = pf.orders.filter((o) => o.status === 'OPEN')

  return (
    <div className="space-y-3">
      <PageHeader title="Portfolio" description="Simulated holdings marked at the latest exchange price. Weighted-average cost; charges tracked per position." badges={<><PaperBadge /><DataSourceBadge /></>} />
      <Card className="p-3">
        <PortfolioSummary pf={pf} wide />
      </Card>
      <div className="grid gap-3 xl:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <Card>
          <CardHeader title="Portfolio performance" subtitle="Daily marked value rebuilt from the order ledger" />
          <CardBody>
            <PerformanceChart curve={pf.curve} height={260} />
          </CardBody>
        </Card>
        <Card>
          <CardHeader title="Asset allocation" subtitle="Share of total portfolio value" />
          <CardBody>
            <AllocationBars holdings={pf.holdings} cash={pf.cash} />
          </CardBody>
        </Card>
      </div>
      <Card>
        <Tabs defaultValue="holdings">
          <div className="border-b px-3 py-2">
            <TabsList>
              <TabsTrigger value="holdings">Holdings ({delivery.length})</TabsTrigger>
              <TabsTrigger value="open">Open positions ({intraday.length + openOrders.length})</TabsTrigger>
              <TabsTrigger value="closed">Closed positions ({pf.closed.length})</TabsTrigger>
              <TabsTrigger value="tx">Transactions ({pf.orders.length})</TabsTrigger>
            </TabsList>
          </div>
          <TabsContent value="holdings">
            <HoldingsTable holdings={delivery} />
          </TabsContent>
          <TabsContent value="open" className="space-y-3 pb-2">
            <div>
              <div className="px-3 pt-2 text-[11px] font-medium text-muted-foreground">Intraday (MIS) positions</div>
              {intraday.length ? <HoldingsTable holdings={intraday} /> : <p className="px-3 py-2 text-xs text-muted-foreground">No intraday positions. (The simulator does not auto square-off.)</p>}
            </div>
            <div>
              <div className="px-3 text-[11px] font-medium text-muted-foreground">Resting orders</div>
              {openOrders.length === 0 ? (
                <p className="px-3 py-2 text-xs text-muted-foreground">No open orders.</p>
              ) : (
                <Table>
                  <TBody>
                    {openOrders.map((o) => (
                      <TR key={o.id}>
                        <TD><Badge tone={o.side === 'BUY' ? 'up' : 'down'}>{o.side}</Badge> <span className="font-medium">{o.symbol}</span></TD>
                        <TD className="text-muted-foreground">{o.orderType} · {o.product}</TD>
                        <TD className="num text-right">{o.qty} @ {fmtNum(o.limitPrice ?? o.triggerPrice ?? 0)}</TD>
                        <TD className="text-right"><Button variant="ghost" size="xs" onClick={() => cancel(o.id)}><Ban /> Cancel</Button></TD>
                      </TR>
                    ))}
                  </TBody>
                </Table>
              )}
            </div>
          </TabsContent>
          <TabsContent value="closed">
            <ClosedTable rows={pf.closed} />
          </TabsContent>
          <TabsContent value="tx">
            <Transactions rows={journalRows(pf.orders, pf)} />
          </TabsContent>
        </Tabs>
      </Card>
    </div>
  )
}

type CK = 'symbol' | 'exitDate' | 'qty' | 'net' | 'gross'
function ClosedTable({ rows }: { rows: ClosedLot[] }) {
  const { sorted, sort, toggle } = useSort<ClosedLot, CK>(rows, { key: 'exitDate', dir: 'desc' }, { symbol: (r) => r.symbol, exitDate: (r) => r.exitDate, qty: (r) => r.qty, net: (r) => r.net, gross: (r) => r.gross })
  if (!rows.length) return <EmptyState title="No closed positions yet" description="Realised P&L appears after a simulated sell." />
  return (
    <Table>
      <THead>
        <TR>
          <SortTH k="symbol" sort={sort} onSort={toggle}>Stock</SortTH>
          <TH>Opened</TH>
          <SortTH k="exitDate" sort={sort} onSort={toggle}>Exited</SortTH>
          <SortTH k="qty" sort={sort} onSort={toggle} className="text-right">Qty</SortTH>
          <TH className="text-right">Avg cost</TH>
          <TH className="text-right">Exit</TH>
          <SortTH k="gross" sort={sort} onSort={toggle} className="text-right">Gross</SortTH>
          <TH className="text-right">Charges</TH>
          <SortTH k="net" sort={sort} onSort={toggle} className="text-right">Net P&L</SortTH>
        </TR>
      </THead>
      <TBody>
        {sorted.map((c) => (
          <TR key={c.orderId}>
            <TD className="font-medium"><Link to={`/journal/${c.orderId}`} className="hover:underline">{c.symbol}</Link></TD>
            <TD className="text-muted-foreground">{c.entryDate}</TD>
            <TD className="text-muted-foreground">{c.exitDate}</TD>
            <TD className="num text-right">{c.qty}</TD>
            <TD className="num text-right">{fmtNum(c.avgCost)}</TD>
            <TD className="num text-right">{fmtNum(c.exitPrice)}</TD>
            <TD className={cn('num text-right', toneClass(c.gross))}>{fmtINR(c.gross)}</TD>
            <TD className="num text-right">{fmtINR(c.charges)}</TD>
            <TD className={cn('num text-right font-medium', toneClass(c.net))}>{fmtINR(c.net)}</TD>
          </TR>
        ))}
      </TBody>
    </Table>
  )
}

type TK = 'date' | 'symbol' | 'qty' | 'price' | 'pnl' | 'charges'
export function Transactions({ rows }: { rows: JournalRow[] }) {
  const [symbol, setSymbol] = useState('All')
  const [type, setType] = useState<'All' | Order['orderType']>('All')
  const [pnl, setPnl] = useState<'All' | 'Profit' | 'Loss'>('All')
  const [from, setFrom] = useState('')
  const [to, setTo] = useState('')
  const symbols = useMemo(() => Array.from(new Set(rows.map((r) => r.order.symbol))).sort(), [rows])
  const filtered = useMemo(
    () =>
      rows.filter((r) => {
        const o = r.order
        if (symbol !== 'All' && o.symbol !== symbol) return false
        if (type !== 'All' && o.orderType !== type) return false
        if (pnl === 'Profit' && !(r.pnl !== null && r.pnl > 0)) return false
        if (pnl === 'Loss' && !(r.pnl !== null && r.pnl <= 0)) return false
        if (from && o.sessionDate < from) return false
        if (to && o.sessionDate > to) return false
        return true
      }),
    [rows, symbol, type, pnl, from, to],
  )
  const { sorted, sort, toggle } = useSort<JournalRow, TK>(filtered, { key: 'date', dir: 'desc' }, {
    date: (r) => r.order.sessionDate + r.order.createdAt, symbol: (r) => r.order.symbol, qty: (r) => r.order.qty, price: (r) => r.order.price ?? 0, pnl: (r) => r.pnl ?? -Infinity, charges: (r) => r.order.charges.total,
  })
  return (
    <div>
      <div className="grid grid-cols-2 gap-2 border-b p-3 sm:grid-cols-5">
        <Field label="Stock">
          <Select value={symbol} onChange={(e) => setSymbol(e.target.value)}>
            <option>All</option>
            {symbols.map((s) => <option key={s}>{s}</option>)}
          </Select>
        </Field>
        <Field label="Order type">
          <Select value={type} onChange={(e) => setType(e.target.value as typeof type)}>
            <option value="All">All</option>
            <option value="MARKET">Market</option>
            <option value="LIMIT">Limit</option>
            <option value="SL">Stop-loss</option>
          </Select>
        </Field>
        <Field label="P&L status">
          <Select value={pnl} onChange={(e) => setPnl(e.target.value as typeof pnl)}>
            <option>All</option>
            <option>Profit</option>
            <option>Loss</option>
          </Select>
        </Field>
        <Field label="From session">
          <Input type="date" value={from} onChange={(e) => setFrom(e.target.value)} />
        </Field>
        <Field label="To session">
          <Input type="date" value={to} onChange={(e) => setTo(e.target.value)} />
        </Field>
      </div>
      {sorted.length === 0 ? (
        <EmptyState title="No transactions match" />
      ) : (
        <Table>
          <THead>
            <TR>
              <SortTH k="date" sort={sort} onSort={toggle}>Session</SortTH>
              <SortTH k="symbol" sort={sort} onSort={toggle}>Stock</SortTH>
              <TH>Side / type</TH>
              <SortTH k="qty" sort={sort} onSort={toggle} className="text-right">Qty</SortTH>
              <SortTH k="price" sort={sort} onSort={toggle} className="text-right">Price</SortTH>
              <SortTH k="charges" sort={sort} onSort={toggle} className="text-right">Charges</SortTH>
              <SortTH k="pnl" sort={sort} onSort={toggle} className="text-right">Net P&L</SortTH>
              <TH>Status</TH>
            </TR>
          </THead>
          <TBody>
            {sorted.map((r) => (
              <TR key={r.order.id}>
                <TD className="text-muted-foreground">{r.order.sessionDate}</TD>
                <TD className="font-medium"><Link to={`/journal/${r.order.id}`} className="hover:underline">{r.order.symbol}</Link></TD>
                <TD><Badge tone={r.order.side === 'BUY' ? 'up' : 'down'}>{r.order.side}</Badge> <span className="text-muted-foreground">{r.order.orderType} · {r.order.product}</span></TD>
                <TD className="num text-right">{r.order.qty}</TD>
                <TD className="num text-right">{r.order.price !== null ? fmtNum(r.order.price) : '—'}</TD>
                <TD className="num text-right">{fmtINR(r.order.charges.total)}</TD>
                <TD className={cn('num text-right', r.pnl !== null && toneClass(r.pnl))}>{r.pnl !== null ? `${fmtINR(r.pnl)} (${fmtPct(r.pnlPct)})` : '—'}</TD>
                <TD><Badge tone={r.status === 'Realised' ? 'primary' : r.status === 'Marked' ? 'muted' : r.status === 'Pending' ? 'warn' : 'outline'}>{r.status}</Badge></TD>
              </TR>
            ))}
          </TBody>
        </Table>
      )}
    </div>
  )
}
