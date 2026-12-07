import { useMemo } from 'react'
import { Download, Printer } from 'lucide-react'
import { Bar, BarChart, CartesianGrid, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { Card, CardBody, CardHeader } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { Table, TBody, TD, TH, THead, TR } from '@/components/ui/table'
import { EmptyState, PageHeader, PaperBadge, Stat } from '@/components/common'
import { usePortfolio } from '@/hooks/usePortfolio'
import { useChartTheme } from '@/hooks/useChartTheme'
import { journalRows } from '@/lib/journal'
import { chargeLabels } from '@/lib/charges'
import { currentMarket } from '@/lib/market'
import { cn, fmtINR, fmtPct, toneClass } from '@/lib/utils'

function download(name: string, rows: (string | number)[][]) {
  const csv = rows.map((r) => r.map((c) => `"${String(c).replace(/"/g, '""')}"`).join(',')).join('\n')
  const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }))
  const a = document.createElement('a')
  a.href = url
  a.download = name
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export default function Reports() {
  const pf = usePortfolio()
  const th = useChartTheme()
  const rows = useMemo(() => journalRows(pf.orders, pf), [pf])

  const monthly = useMemo(() => {
    const m = new Map<string, number>()
    pf.closed.forEach((c) => m.set(c.exitDate.slice(0, 7), (m.get(c.exitDate.slice(0, 7)) ?? 0) + c.net))
    return [...m.entries()].sort().map(([month, net]) => ({ month, net }))
  }, [pf.closed])

  const chargeTotals = useMemo(() => {
    const ex = pf.orders.filter((o) => o.status === 'EXECUTED')
    return chargeLabels(currentMarket()).map((l) => ({ label: l.label, value: ex.reduce((a, o) => a + o.charges[l.key], 0) }))
  }, [pf.orders])
  const turnover = pf.orders.filter((o) => o.status === 'EXECUTED').reduce((a, o) => a + o.charges.turnover, 0)

  const wins = pf.closed.filter((c) => c.net > 0)
  const losses = pf.closed.filter((c) => c.net <= 0)

  const exportTrades = () =>
    download('trdomode-trades.csv', [
      ['id', 'session', 'symbol', 'side', 'type', 'product', 'qty', 'price', 'status', 'charges', 'net_pnl', 'outcome', 'stop', 'target', 'rationale', 'lessons'],
      ...rows.map((r) => [r.order.id, r.order.sessionDate, r.order.symbol, r.order.side, r.order.orderType, r.order.product, r.order.qty, r.order.price ?? '', r.order.status, r.order.charges.total, r.pnl?.toFixed(2) ?? '', r.status, r.order.stopLoss ?? '', r.order.target ?? '', r.order.rationale ?? '', r.order.lessons ?? '']),
    ])
  const exportHoldings = () =>
    download('trdomode-holdings.csv', [
      ['symbol', 'product', 'qty', 'avg_cost', 'ltp', 'market_value', 'unrealised', 'charges_paid'],
      ...pf.holdings.map((h) => [h.symbol, h.product, h.qty, h.avgPrice.toFixed(2), h.ltp, h.marketValue.toFixed(2), h.unrealized.toFixed(2), h.chargesPaid.toFixed(2)]),
    ])

  return (
    <div className="space-y-3">
      <PageHeader
        title="Reports"
        description="Performance, charges and trade statistics for the simulated account."
        badges={<PaperBadge />}
        actions={
          <>
            <Button variant="outline" size="sm" onClick={exportTrades}><Download /> Trades CSV</Button>
            <Button variant="outline" size="sm" onClick={exportHoldings}><Download /> Holdings CSV</Button>
            <Button variant="outline" size="sm" onClick={() => window.print()}><Printer /> Print</Button>
          </>
        }
      />
      <Card className="grid grid-cols-2 gap-x-4 gap-y-3 p-3 sm:grid-cols-4 xl:grid-cols-8">
        <Stat label="Portfolio value" value={fmtINR(pf.equity, true)} />
        <Stat label="Overall return" value={fmtPct(pf.totalReturn)} tone={pf.totalReturn} />
        <Stat label="Realised net" value={fmtINR(pf.realizedNet, true)} tone={pf.realizedNet} />
        <Stat label="Unrealised" value={fmtINR(pf.unrealized, true)} tone={pf.unrealized} />
        <Stat label="Closed trades" value={pf.closed.length} sub={pf.closed.length ? `${wins.length} won · ${losses.length} lost` : undefined} />
        <Stat label="Avg win / loss" value={`${wins.length ? fmtINR(wins.reduce((a, c) => a + c.net, 0) / wins.length, true) : '—'} / ${losses.length ? fmtINR(losses.reduce((a, c) => a + c.net, 0) / losses.length, true) : '—'}`} />
        <Stat label="Turnover" value={fmtINR(turnover, true)} />
        <Stat label="Charges / turnover" value={fmtPct(turnover ? pf.totalCharges / turnover : 0, 3, false)} />
      </Card>
      <div className="grid gap-3 lg:grid-cols-2">
        <Card>
          <CardHeader title="Realised net P&L by month" />
          <CardBody>
            {monthly.length === 0 ? (
              <EmptyState title="No realised P&L yet" className="py-6" />
            ) : (
              <div style={{ height: 220 }}>
                <ResponsiveContainer>
                  <BarChart data={monthly} margin={{ top: 4, right: 8, left: 4, bottom: 0 }}>
                    <CartesianGrid stroke={th.grid} vertical={false} />
                    <XAxis dataKey="month" {...th.axis} />
                    <YAxis {...th.axis} width={60} tickFormatter={(v) => fmtINR(v, true)} />
                    <Tooltip {...th.tooltip} cursor={{ fill: th.grid }} formatter={(v: number) => [fmtINR(v), 'Net P&L']} />
                    <Bar dataKey="net" radius={[4, 4, 0, 0]} isAnimationActive={false} maxBarSize={40}>
                      {monthly.map((m) => <Cell key={m.month} fill={m.net >= 0 ? th.up : th.down} />)}
                    </Bar>
                  </BarChart>
                </ResponsiveContainer>
              </div>
            )}
          </CardBody>
        </Card>
        <Card>
          <CardHeader title="Charges by type" subtitle="All executed simulated orders · estimates" />
          <Table>
            <THead>
              <TR><TH>Item</TH><TH className="text-right">Amount</TH><TH className="text-right">Share</TH></TR>
            </THead>
            <TBody>
              {chargeTotals.map((c) => (
                <TR key={c.label}>
                  <TD>{c.label}</TD>
                  <TD className="num text-right">{fmtINR(c.value)}</TD>
                  <TD className="num text-right text-muted-foreground">{pf.totalCharges ? fmtPct(c.value / pf.totalCharges, 1, false) : '—'}</TD>
                </TR>
              ))}
              <TR className="font-semibold"><TD>Total</TD><TD className="num text-right">{fmtINR(pf.totalCharges)}</TD><TD /></TR>
            </TBody>
          </Table>
        </Card>
      </div>
      <Card>
        <CardHeader title="P&L by stock" />
        <Table>
          <THead>
            <TR><TH>Stock</TH><TH className="text-right">Realised net</TH><TH className="text-right">Unrealised</TH><TH className="text-right">Charges paid</TH></TR>
          </THead>
          <TBody>
            {pf.positions.map((p) => {
              const h = pf.holdings.find((x) => x.key === p.key)
              return (
                <TR key={p.key}>
                  <TD className="font-medium">{p.symbol} <span className="text-[10.5px] text-muted-foreground">{p.product}</span></TD>
                  <TD className={cn('num text-right', toneClass(p.realizedNet))}>{fmtINR(p.realizedNet)}</TD>
                  <TD className={cn('num text-right', toneClass(h?.unrealized ?? 0))}>{h ? fmtINR(h.unrealized) : '—'}</TD>
                  <TD className="num text-right">{fmtINR(p.chargesPaid)}</TD>
                </TR>
              )
            })}
          </TBody>
        </Table>
      </Card>
      <p className="text-[11px] text-muted-foreground">Simulated paper-trading results. Not a tax statement — consult current rules and your broker’s contract notes for actual charges and capital-gains treatment.</p>
    </div>
  )
}
