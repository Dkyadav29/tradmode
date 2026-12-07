import { useMemo, useState } from 'react'
import { Plus, Trash2 } from 'lucide-react'
import type { Exchange, Order, ProductType, Side } from '@/types'
import { addCharges, computeCharges } from '@/lib/charges'
import { derivePortfolio } from '@/lib/portfolio'
import { Button } from '@/components/ui/button'
import { Badge, Field, Input, Segmented, Select } from '@/components/ui/primitives'
import { Table, TBody, TD, TH, THead, TR } from '@/components/ui/table'
import { Stat } from '@/components/common'
import { cn, fmtINR, fmtNum, toneClass } from '@/lib/utils'
import { useAppStore } from '@/store/useAppStore'
import { TransactionCostBreakdown } from './TransactionCostBreakdown'
import { marketInfo, toTick } from '@/lib/market'

interface Leg {
  id: number
  side: Side
  qty: number
  price: number
}

let nextId = 10

/**
 * Multi-leg expense and P&L calculator. Supports several entries and partial exits;
 * cost basis uses the weighted-average method, the same ledger logic as the portfolio.
 */
export function ExpenseCalculator({ defaultPrice, symbol }: { defaultPrice: number; symbol: string }) {
  const base = useAppStore((s) => s.chargeConfig)
  const [product, setProduct] = useState<ProductType>('CNC')
  const [exchange, setExchange] = useState<Exchange>('exchange' in base ? base.exchange : 'NSE')
  const round = toTick
  const [legs, setLegs] = useState<Leg[]>([
    { id: 1, side: 'BUY', qty: 20, price: round(defaultPrice) },
    { id: 2, side: 'BUY', qty: 10, price: round(defaultPrice * 0.97) },
    { id: 3, side: 'SELL', qty: 15, price: round(defaultPrice * 1.06) },
  ])
  const cfg = useMemo(() => ({ ...base, exchange }), [base, exchange])

  const calc = useMemo(() => {
    const errors: Record<number, string> = {}
    let held = 0
    const orders: Order[] = []
    legs.forEach((l, i) => {
      if (!(l.qty > 0) || !(l.price > 0)) {
        errors[l.id] = 'Enter quantity and price'
        return
      }
      if (l.side === 'SELL' && l.qty > held) {
        errors[l.id] = `Exceeds open quantity (${held})`
        return
      }
      held += l.side === 'BUY' ? l.qty : -l.qty
      const charges = computeCharges(cfg, { side: l.side, product, qty: l.qty, price: l.price })
      const ts = `2000-01-01T00:00:${String(i).padStart(2, '0')}Z`
      orders.push({ id: `leg${l.id}`, symbol, side: l.side, orderType: 'LIMIT', product, qty: l.qty, price: l.price, status: 'EXECUTED', createdAt: ts, executedAt: ts, sessionDate: '2000-01-01', charges, newsIds: [] })
    })
    const pf = derivePortfolio(orders, 0)
    const pos = pf.positions[0]
    const buys = orders.filter((o) => o.side === 'BUY')
    const sells = orders.filter((o) => o.side === 'SELL')
    const zero = computeCharges(cfg, { side: 'BUY', product, qty: 0, price: 0 })
    return {
      errors,
      orders,
      buyCharges: buys.reduce((a, o) => addCharges(a, o.charges), zero),
      sellCharges: sells.reduce((a, o) => addCharges(a, o.charges), zero),
      grossBuy: buys.reduce((a, o) => a + o.qty * (o.price as number), 0),
      grossSell: sells.reduce((a, o) => a + o.qty * (o.price as number), 0),
      openQty: pos?.qty ?? 0,
      avg: pos?.avgPrice ?? 0,
      realizedGross: pf.realizedGross,
      realizedNet: pf.realizedNet,
      openBuyCharges: pos?.openBuyCharges ?? 0,
      closed: pf.closed,
      totalCharges: pf.totalCharges,
    }
  }, [legs, cfg, product, symbol])

  const update = (id: number, patch: Partial<Leg>) => setLegs((ls) => ls.map((l) => (l.id === id ? { ...l, ...patch } : l)))

  return (
    <div className="grid gap-3 xl:grid-cols-[1.25fr_1fr]">
      <div className="space-y-2.5">
        <div className="flex flex-wrap items-end gap-2">
          {marketInfo().hasIntraday && (
            <>
              <Segmented<ProductType> value={product} onChange={setProduct} options={[{ value: 'CNC', label: 'Delivery' }, { value: 'MIS', label: 'Intraday' }]} />
              <Field label="Exchange" className="w-24">
                <Select value={exchange} onChange={(e) => setExchange(e.target.value as Exchange)}>
                  <option value="NSE">NSE</option>
                  <option value="BSE">BSE</option>
                </Select>
              </Field>
            </>
          )}
          <Badge tone="warn" className="mb-2">Estimates · configurable rates</Badge>
        </div>
        <Table>
          <THead>
            <TR>
              <TH>#</TH>
              <TH>Side</TH>
              <TH>Qty</TH>
              <TH>Price</TH>
              <TH className="text-right">Charges</TH>
              <TH />
            </TR>
          </THead>
          <TBody>
            {legs.map((l, i) => {
              const o = calc.orders.find((x) => x.id === `leg${l.id}`)
              return (
                <TR key={l.id}>
                  <TD className="text-muted-foreground">{i + 1}</TD>
                  <TD>
                    <Select value={l.side} onChange={(e) => update(l.id, { side: e.target.value as Side })} className="h-7 w-20" aria-label="Side">
                      <option value="BUY">Buy</option>
                      <option value="SELL">Sell</option>
                    </Select>
                  </TD>
                  <TD>
                    <Input type="number" min={1} className="h-7 w-20" value={l.qty || ''} onChange={(e) => update(l.id, { qty: Math.floor(Number(e.target.value)) })} aria-label="Quantity" />
                  </TD>
                  <TD>
                    <Input type="number" step="0.05" className="h-7 w-28" value={l.price || ''} onChange={(e) => update(l.id, { price: Number(e.target.value) })} aria-label="Price" />
                    {calc.errors[l.id] && <div className="mt-0.5 text-[10.5px] text-down">{calc.errors[l.id]}</div>}
                  </TD>
                  <TD className="num text-right">{o ? fmtINR(o.charges.total) : '—'}</TD>
                  <TD className="text-right">
                    <Button variant="ghost" size="icon-sm" disabled={legs.length === 1} onClick={() => setLegs((ls) => ls.filter((x) => x.id !== l.id))} aria-label="Remove leg">
                      <Trash2 />
                    </Button>
                  </TD>
                </TR>
              )
            })}
          </TBody>
        </Table>
        <div className="flex gap-2">
          <Button variant="outline" size="sm" onClick={() => setLegs((ls) => [...ls, { id: nextId++, side: 'BUY', qty: 10, price: round(defaultPrice) }])}>
            <Plus /> Add entry
          </Button>
          <Button variant="outline" size="sm" onClick={() => setLegs((ls) => [...ls, { id: nextId++, side: 'SELL', qty: Math.max(1, calc.openQty), price: round(defaultPrice * 1.05) }])} disabled={calc.openQty === 0}>
            <Plus /> Add exit
          </Button>
        </div>
        <div className="grid grid-cols-2 gap-3 rounded-md border p-2.5 sm:grid-cols-4">
          <Stat label="Average cost" value={calc.avg ? fmtNum(calc.avg) : '—'} />
          <Stat label="Open quantity" value={calc.openQty} />
          <Stat label="Realised gross" value={fmtINR(calc.realizedGross)} tone={calc.realizedGross} />
          <Stat label="Realised net" value={fmtINR(calc.realizedNet)} tone={calc.realizedNet} title="Gross minus sell charges and the proportional share of buy charges" />
        </div>
        {calc.closed.length > 0 && (
          <div className="text-[11.5px] text-muted-foreground">
            {[...calc.closed].reverse().map((c, i) => (
              <div key={c.orderId}>
                Exit {i + 1}: {c.qty} @ {fmtNum(c.exitPrice)} vs avg {fmtNum(c.avgCost)} → gross <span className={toneClass(c.gross)}>{fmtINR(c.gross)}</span>, charges {fmtINR(c.charges)}, net{' '}
                <span className={cn('font-medium', toneClass(c.net))}>{fmtINR(c.net)}</span>
              </div>
            ))}
            {calc.openQty > 0 && <div>Open: {calc.openQty} shares carry {fmtINR(calc.openBuyCharges)} of unreleased buy charges.</div>}
          </div>
        )}
      </div>
      <div className="rounded-md border p-2.5">
        <TransactionCostBreakdown buy={calc.buyCharges} sell={calc.grossSell ? calc.sellCharges : undefined} showPnl={calc.openQty === 0} />
        {calc.openQty > 0 && calc.grossSell > 0 && (
          <p className="mt-2 text-[11px] text-muted-foreground">Position partially open — net P&L is shown as realised figures on the left.</p>
        )}
      </div>
    </div>
  )
}
