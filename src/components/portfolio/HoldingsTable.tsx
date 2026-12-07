import { useState } from 'react'
import { Link } from 'react-router-dom'
import type { HoldingView } from '@/lib/portfolio'
import { Table, TBody, TD, TH, THead, TR, SortTH, useSort } from '@/components/ui/table'
import { Badge } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent } from '@/components/ui/overlays'
import { EmptyState, Stat } from '@/components/common'
import { cn, fmtINR, fmtNum, fmtPct, toneClass } from '@/lib/utils'
import { useAppStore } from '@/store/useAppStore'

type K = 'symbol' | 'qty' | 'avg' | 'ltp' | 'value' | 'pnl' | 'pct' | 'day'

export function HoldingsTable({ holdings, compact }: { holdings: HoldingView[]; compact?: boolean }) {
  const [detail, setDetail] = useState<HoldingView | null>(null)
  const { sorted, sort, toggle } = useSort<HoldingView, K>(holdings, { key: 'value', dir: 'desc' }, {
    symbol: (h) => h.symbol, qty: (h) => h.qty, avg: (h) => h.avgPrice, ltp: (h) => h.ltp, value: (h) => h.marketValue, pnl: (h) => h.unrealized, pct: (h) => h.unrealizedPct, day: (h) => h.dayChange,
  })
  if (!holdings.length) return <EmptyState title="No open holdings" description="Place a simulated buy from Manual Trading." action={<Button size="sm" asChild><Link to="/trade">Go to Manual Trading</Link></Button>} />

  return (
    <>
      <Table>
        <THead>
          <TR>
            <SortTH k="symbol" sort={sort} onSort={toggle}>Stock</SortTH>
            <SortTH k="qty" sort={sort} onSort={toggle} className="text-right">Qty</SortTH>
            <SortTH k="avg" sort={sort} onSort={toggle} className="text-right">Avg cost</SortTH>
            <SortTH k="ltp" sort={sort} onSort={toggle} className="text-right">LTP</SortTH>
            {!compact && <SortTH k="value" sort={sort} onSort={toggle} className="text-right">Value</SortTH>}
            <SortTH k="pnl" sort={sort} onSort={toggle} className="text-right">P&L</SortTH>
            <SortTH k="pct" sort={sort} onSort={toggle} className="text-right">Return</SortTH>
            {!compact && <SortTH k="day" sort={sort} onSort={toggle} className="text-right">Day</SortTH>}
          </TR>
        </THead>
        <TBody>
          {sorted.map((h) => (
            <TR key={h.key} className="cursor-pointer" onClick={() => setDetail(h)}>
              <TD>
                <div className="flex items-center gap-1.5">
                  <span className="font-medium">{h.symbol}</span>
                  {h.product === 'MIS' && <Badge tone="warn">MIS</Badge>}
                </div>
                {!compact && <div className="text-[10.5px] text-muted-foreground">{h.sector}</div>}
              </TD>
              <TD className="num text-right">{h.qty}</TD>
              <TD className="num text-right">{fmtNum(h.avgPrice)}</TD>
              <TD className="num text-right">{fmtNum(h.ltp)}</TD>
              {!compact && <TD className="num text-right">{fmtINR(h.marketValue, true)}</TD>}
              <TD className={cn('num text-right', toneClass(h.unrealized))}>{fmtINR(h.unrealized, true)}</TD>
              <TD className={cn('num text-right', toneClass(h.unrealizedPct))}>{fmtPct(h.unrealizedPct)}</TD>
              {!compact && <TD className={cn('num text-right', toneClass(h.dayChange))}>{fmtINR(h.dayChange, true)}</TD>}
            </TR>
          ))}
        </TBody>
      </Table>
      <HoldingDetail holding={detail} onClose={() => setDetail(null)} />
    </>
  )
}

function HoldingDetail({ holding: h, onClose }: { holding: HoldingView | null; onClose: () => void }) {
  const selectSymbol = useAppStore((s) => s.selectSymbol)
  if (!h) return null
  const ret = (h.unrealizedNet + h.realizedNet) / (h.invested || 1)
  return (
    <Dialog open={!!h} onOpenChange={(o) => !o && onClose()}>
      <DialogContent wide title={`${h.symbol} · ${h.product === 'CNC' ? 'Delivery' : 'Intraday'} holding`} description="Weighted-average cost. Marked at the latest exchange price.">
        <div className="space-y-3 p-4">
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <Stat label="Quantity" value={h.qty} />
            <Stat label="Average cost" value={fmtNum(h.avgPrice)} />
            <Stat label="Current marked value" value={fmtINR(h.marketValue)} sub={`LTP ${fmtNum(h.ltp)}`} />
            <Stat label="Unrealised (net of entry charges)" value={fmtINR(h.unrealizedNet)} tone={h.unrealizedNet} />
            <Stat label="Realised net (this position)" value={fmtINR(h.realizedNet)} tone={h.realizedNet} />
            <Stat label="Charges paid" value={fmtINR(h.chargesPaid)} />
            <Stat label="Unreleased buy charges" value={fmtINR(h.openBuyCharges)} />
            <Stat label="Return incl. realised" value={fmtPct(ret)} tone={ret} />
          </div>
          <div>
            <div className="mb-1 text-[11px] font-medium text-muted-foreground">Purchase & sale history</div>
            <Table>
              <THead>
                <TR>
                  <TH>Session</TH>
                  <TH>Side</TH>
                  <TH className="text-right">Qty</TH>
                  <TH className="text-right">Price</TH>
                  <TH className="text-right">Charges</TH>
                  <TH />
                </TR>
              </THead>
              <TBody>
                {h.orders.map((o) => (
                  <TR key={o.id}>
                    <TD>{o.sessionDate}</TD>
                    <TD><Badge tone={o.side === 'BUY' ? 'up' : 'down'}>{o.side}</Badge></TD>
                    <TD className="num text-right">{o.qty}</TD>
                    <TD className="num text-right">{fmtNum(o.price ?? 0)}</TD>
                    <TD className="num text-right">{fmtINR(o.charges.total)}</TD>
                    <TD className="text-right"><Link className="text-xs text-primary hover:underline" to={`/journal/${o.id}`}>Review</Link></TD>
                  </TR>
                ))}
              </TBody>
            </Table>
          </div>
          <div className="flex justify-end gap-2">
            <Button variant="outline" asChild onClick={() => selectSymbol(h.symbol)}><Link to="/analysis">Analyse</Link></Button>
            <Button variant="sell" asChild onClick={() => selectSymbol(h.symbol)}><Link to="/trade">Trade</Link></Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  )
}
