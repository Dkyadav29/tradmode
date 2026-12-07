// Journal outcomes derived from the ledger and the exchange price history.

import type { Order } from '@/types'
import type { PortfolioState } from './portfolio'
import { getDaily, getQuote, sessionIndex, tradingDayList } from '@/data/provider'

export type OutcomeStatus = 'Realised' | 'Marked' | 'Pending' | 'Cancelled'

export interface JournalRow {
  order: Order
  status: OutcomeStatus
  /** Net P&L: realised for sells, marked-to-last-price (after entry charges) for buys */
  pnl: number | null
  pnlPct: number | null
}

export function journalRows(orders: Order[], pf: PortfolioState): JournalRow[] {
  const closedById = new Map(pf.closed.map((c) => [c.orderId, c]))
  return orders.map((o) => {
    if (o.status === 'OPEN') return { order: o, status: 'Pending', pnl: null, pnlPct: null }
    if (o.status !== 'EXECUTED' || o.price === null) return { order: o, status: 'Cancelled', pnl: null, pnlPct: null }
    if (o.side === 'SELL') {
      const c = closedById.get(o.id)
      return { order: o, status: 'Realised', pnl: c?.net ?? null, pnlPct: c ? c.net / (c.avgCost * c.qty) : null }
    }
    const ltp = getQuote(o.symbol).last
    const pnl = (ltp - o.price) * o.qty - o.charges.total
    return { order: o, status: 'Marked', pnl, pnlPct: pnl / (o.price * o.qty) }
  })
}

export interface PathReview {
  sessions: number
  maxHigh: number
  minLow: number
  mfe: number
  mae: number
  targetHit: string | null
  stopHit: string | null
  ltp: number
}

/** What price did after a buy, using bars strictly after the entry session. */
export function reviewPath(o: Order): PathReview | null {
  if (o.price === null) return null
  const d = getDaily(o.symbol)
  const days = tradingDayList()
  const i0 = sessionIndex(o.sessionDate)
  const after = d.slice(i0 + 1)
  const ltp = getQuote(o.symbol).last
  if (!after.length) return { sessions: 0, maxHigh: o.price, minLow: o.price, mfe: 0, mae: 0, targetHit: null, stopHit: null, ltp }
  let targetHit: string | null = null
  let stopHit: string | null = null
  after.forEach((c, k) => {
    if (o.target && !targetHit && c.high >= o.target) targetHit = days[i0 + 1 + k]
    if (o.stopLoss && !stopHit && c.low <= o.stopLoss) stopHit = days[i0 + 1 + k]
  })
  const maxHigh = Math.max(...after.map((c) => c.high))
  const minLow = Math.min(...after.map((c) => c.low))
  return { sessions: after.length, maxHigh, minLow, mfe: maxHigh / o.price - 1, mae: minLow / o.price - 1, targetHit, stopHit, ltp }
}
