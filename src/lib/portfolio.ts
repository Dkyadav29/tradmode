// Position accounting for the paper-trading ledger (weighted-average cost method).
// Buy-side charges are tracked per position and released proportionally on each
// partial exit so realised P&L is always net of the charges actually configured.

import type { Order, ProductType } from '@/types'
import { getDaily, getQuote, sessionIndex, tradingDayList } from '@/data/provider'
import { getStock } from '@/data/stocks'

export interface Position {
  key: string
  symbol: string
  product: ProductType
  qty: number
  avgPrice: number
  /** Unreleased buy-side charges attributable to the open quantity */
  openBuyCharges: number
  realizedGross: number
  realizedNet: number
  chargesPaid: number
  orders: Order[]
  openedOn: string
}

export interface ClosedLot {
  orderId: string
  symbol: string
  product: ProductType
  qty: number
  avgCost: number
  exitPrice: number
  entryDate: string
  exitDate: string
  gross: number
  charges: number
  net: number
}

export interface HoldingView extends Position {
  ltp: number
  marketValue: number
  invested: number
  unrealized: number
  unrealizedNet: number
  unrealizedPct: number
  dayChange: number
  sector: string
}

export interface PortfolioState {
  cash: number
  positions: Position[]
  closed: ClosedLot[]
  realizedGross: number
  realizedNet: number
  totalCharges: number
}

const executed = (orders: Order[]) =>
  orders
    .filter((o) => o.status === 'EXECUTED' && o.price !== null)
    .sort((a, b) => (a.sessionDate === b.sessionDate ? (a.executedAt ?? '').localeCompare(b.executedAt ?? '') : a.sessionDate.localeCompare(b.sessionDate)))

export function derivePortfolio(orders: Order[], initialCash: number): PortfolioState {
  let cash = initialCash
  const pos = new Map<string, Position>()
  const closed: ClosedLot[] = []
  let totalCharges = 0

  for (const o of executed(orders)) {
    const price = o.price as number
    const key = `${o.symbol}|${o.product}`
    totalCharges += o.charges.total
    let p = pos.get(key)
    if (o.side === 'BUY') {
      cash -= o.qty * price + o.charges.total
      if (!p || p.qty === 0) {
        p = p ?? { key, symbol: o.symbol, product: o.product, qty: 0, avgPrice: 0, openBuyCharges: 0, realizedGross: 0, realizedNet: 0, chargesPaid: 0, orders: [], openedOn: o.sessionDate }
        p.openedOn = o.sessionDate
        pos.set(key, p)
      }
      p.avgPrice = (p.qty * p.avgPrice + o.qty * price) / (p.qty + o.qty)
      p.qty += o.qty
      p.openBuyCharges += o.charges.total
      p.chargesPaid += o.charges.total
      p.orders.push(o)
    } else {
      cash += o.qty * price - o.charges.total
      if (!p || p.qty <= 0) continue // rejected upstream; defensive
      const q = Math.min(o.qty, p.qty)
      const releasedBuyCharges = p.openBuyCharges * (q / p.qty)
      const gross = (price - p.avgPrice) * q
      const net = gross - o.charges.total - releasedBuyCharges
      closed.push({ orderId: o.id, symbol: o.symbol, product: o.product, qty: q, avgCost: p.avgPrice, exitPrice: price, entryDate: p.openedOn, exitDate: o.sessionDate, gross, charges: o.charges.total + releasedBuyCharges, net })
      p.openBuyCharges -= releasedBuyCharges
      p.qty -= q
      p.realizedGross += gross
      p.realizedNet += net
      p.chargesPaid += o.charges.total
      p.orders.push(o)
      if (p.qty === 0) p.openBuyCharges = 0
    }
  }

  const positions = [...pos.values()]
  return {
    cash,
    positions,
    closed: closed.reverse(),
    realizedGross: positions.reduce((a, p) => a + p.realizedGross, 0),
    realizedNet: positions.reduce((a, p) => a + p.realizedNet, 0),
    totalCharges,
  }
}

export function holdingViews(state: PortfolioState): HoldingView[] {
  return state.positions
    .filter((p) => p.qty > 0)
    .map((p) => {
      const q = getQuote(p.symbol)
      const marketValue = p.qty * q.last
      const invested = p.qty * p.avgPrice
      const unrealized = marketValue - invested
      return {
        ...p,
        ltp: q.last,
        marketValue,
        invested,
        unrealized,
        unrealizedNet: unrealized - p.openBuyCharges,
        unrealizedPct: invested ? unrealized / invested : 0,
        dayChange: p.qty * q.change,
        sector: getStock(p.symbol)?.sector ?? '—',
      }
    })
    .sort((a, b) => b.marketValue - a.marketValue)
}

export interface EquityPoint {
  date: string
  value: number
  cash: number
  invested: number
}

/** Rebuilds daily marked portfolio value from the order ledger and daily closes. */
export function equityHistory(orders: Order[], initialCash: number): EquityPoint[] {
  const ex = executed(orders)
  const days = tradingDayList()
  if (!ex.length) return [{ date: days[days.length - 1], value: initialCash, cash: initialCash, invested: 0 }]
  const start = Math.max(0, sessionIndex(ex[0].sessionDate) - 5)
  const qty = new Map<string, number>()
  const lastFill = new Map<string, number>()
  let cash = initialCash
  let k = 0
  const out: EquityPoint[] = []
  for (let i = start; i < days.length; i++) {
    const d = days[i]
    while (k < ex.length && ex[k].sessionDate <= d) {
      const o = ex[k++]
      const sign = o.side === 'BUY' ? 1 : -1
      qty.set(o.symbol, (qty.get(o.symbol) ?? 0) + sign * o.qty)
      lastFill.set(o.symbol, o.price as number)
      cash += -sign * o.qty * (o.price as number) - o.charges.total
    }
    let invested = 0
    // A stock opened from search may not have its prices loaded yet: fall back to its last fill price.
    for (const [s, q] of qty) if (q) invested += q * (getDaily(s)[i]?.close ?? lastFill.get(s) ?? 0)
    out.push({ date: d, value: cash + invested, cash, invested })
  }
  return out
}
