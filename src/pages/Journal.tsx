import { useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Badge, Card, CardHeader, Field, Input, Select } from '@/components/ui/primitives'
import { Table, TBody, TD, TH, THead, TR, SortTH, useSort } from '@/components/ui/table'
import { EmptyState, PageHeader, PaperBadge, Stat } from '@/components/common'
import { usePortfolio } from '@/hooks/usePortfolio'
import { journalRows, type JournalRow } from '@/lib/journal'
import { cn, fmtINR, fmtNum, fmtPct, toneClass } from '@/lib/utils'

type K = 'date' | 'symbol' | 'pnl' | 'charges'

/** TradeJournalTable: every simulated order with its thesis and outcome. */
export function TradeJournalTable({ rows }: { rows: JournalRow[] }) {
  const navigate = useNavigate()
  const { sorted, sort, toggle } = useSort<JournalRow, K>(rows, { key: 'date', dir: 'desc' }, {
    date: (r) => r.order.sessionDate + r.order.createdAt, symbol: (r) => r.order.symbol, pnl: (r) => r.pnl ?? -Infinity, charges: (r) => r.order.charges.total,
  })
  if (!rows.length) return <EmptyState title="No journal entries match" />
  return (
    <Table>
      <THead>
        <TR>
          <SortTH k="date" sort={sort} onSort={toggle}>Session</SortTH>
          <SortTH k="symbol" sort={sort} onSort={toggle}>Stock</SortTH>
          <TH>Side</TH>
          <TH className="text-right">Qty @ price</TH>
          <TH className="text-right">Stop / target</TH>
          <TH>Rationale</TH>
          <TH>Context</TH>
          <SortTH k="charges" sort={sort} onSort={toggle} className="text-right">Charges</SortTH>
          <SortTH k="pnl" sort={sort} onSort={toggle} className="text-right">Net P&L</SortTH>
        </TR>
      </THead>
      <TBody>
        {sorted.map((r) => {
          const o = r.order
          return (
            <TR key={o.id} className="cursor-pointer" onClick={() => navigate(`/journal/${o.id}`)}>
              <TD className="text-muted-foreground">{o.sessionDate}</TD>
              <TD className="font-medium">{o.symbol}</TD>
              <TD><Badge tone={o.side === 'BUY' ? 'up' : 'down'}>{o.side}</Badge></TD>
              <TD className="num text-right">{o.qty} @ {o.price !== null ? fmtNum(o.price) : 'pending'}</TD>
              <TD className="num text-right text-muted-foreground">{o.stopLoss ? fmtNum(o.stopLoss) : '—'} / {o.target ? fmtNum(o.target) : '—'}</TD>
              <TD className="max-w-[260px] truncate whitespace-nowrap text-muted-foreground" title={o.rationale}>{o.rationale || <span className="italic">No rationale</span>}</TD>
              <TD>
                <div className="flex gap-1">
                  {o.analysis && <Badge tone="ai">Analysis n={o.analysis.sampleSize}</Badge>}
                  {o.newsIds.length > 0 && <Badge tone="muted">{o.newsIds.length} news</Badge>}
                  {o.lessons && <Badge tone="primary">Lessons</Badge>}
                </div>
              </TD>
              <TD className="num text-right">{fmtINR(o.charges.total)}</TD>
              <TD className={cn('num text-right', r.pnl !== null && toneClass(r.pnl))}>
                {r.pnl !== null ? fmtINR(r.pnl) : '—'}
                <div className="text-[10px] text-muted-foreground">{r.status}</div>
              </TD>
            </TR>
          )
        })}
      </TBody>
    </Table>
  )
}

export default function Journal() {
  const pf = usePortfolio()
  const [q, setQ] = useState('')
  const [side, setSide] = useState<'All' | 'BUY' | 'SELL'>('All')
  const [status, setStatus] = useState<'All' | JournalRow['status']>('All')
  const all = useMemo(() => journalRows(pf.orders, pf), [pf])
  const rows = all.filter((r) => (side === 'All' || r.order.side === side) && (status === 'All' || r.status === status) && (!q || r.order.symbol.includes(q.toUpperCase()) || (r.order.rationale ?? '').toLowerCase().includes(q.toLowerCase())))
  const realised = all.filter((r) => r.status === 'Realised' && r.pnl !== null)
  const wins = realised.filter((r) => (r.pnl as number) > 0).length
  const withRationale = all.filter((r) => r.order.rationale).length

  return (
    <div className="space-y-3">
      <PageHeader title="Trade Journal" description="Thesis, context and outcome for every simulated order. Open an entry to review it against what happened." badges={<PaperBadge />} />
      <Card className="grid grid-cols-2 gap-3 p-3 sm:grid-cols-5">
        <Stat label="Entries" value={all.length} />
        <Stat label="Realised exits" value={realised.length} sub={realised.length ? `${wins} profitable` : undefined} />
        <Stat label="Realised net P&L" value={fmtINR(pf.realizedNet, true)} tone={pf.realizedNet} />
        <Stat label="Total charges" value={fmtINR(pf.totalCharges)} />
        <Stat label="Entries with rationale" value={fmtPct(all.length ? withRationale / all.length : 0, 0, false)} />
      </Card>
      <Card>
        <CardHeader
          title="Entries"
          actions={
            <div className="flex flex-wrap items-end gap-2">
              <Field label="Search"><Input className="h-7 w-40" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Symbol or rationale" /></Field>
              <Field label="Side">
                <Select className="h-7 w-24" value={side} onChange={(e) => setSide(e.target.value as typeof side)}>
                  <option>All</option><option>BUY</option><option>SELL</option>
                </Select>
              </Field>
              <Field label="Outcome">
                <Select className="h-7 w-28" value={status} onChange={(e) => setStatus(e.target.value as typeof status)}>
                  <option>All</option><option>Realised</option><option>Marked</option><option>Pending</option><option>Cancelled</option>
                </Select>
              </Field>
            </div>
          }
        />
        <TradeJournalTable rows={rows} />
      </Card>
    </div>
  )
}
