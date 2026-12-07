// Portfolio risk measures computed from the exchange price history. These are
// descriptive statistics of past co-movement, not forecasts.

import type { Order, RiskThresholds } from '@/types'
import { benchmarkSymbol, getDaily } from '@/data/provider'
import { correlation, mean } from './utils'
import { logReturns, maxDrawdown } from './indicators'
import type { EquityPoint, HoldingView } from './portfolio'

const WINDOW = 120

const tailReturns = (symbol: string) => logReturns(getDaily(symbol).slice(-(WINDOW + 1)).map((c) => c.close))

export function betaVs(symbol: string, benchmark = benchmarkSymbol()) {
  const a = tailReturns(symbol)
  const b = tailReturns(benchmark)
  const mb = mean(b)
  const ma = mean(a)
  let cov = 0
  let vb = 0
  for (let i = 0; i < a.length; i++) {
    cov += (a[i] - ma) * (b[i] - mb)
    vb += (b[i] - mb) ** 2
  }
  return vb ? cov / vb : NaN
}

export function correlationMatrix(symbols: string[]) {
  const rets = symbols.map(tailReturns)
  return symbols.map((_, i) => symbols.map((__, j) => (i === j ? 1 : correlation(rets[i], rets[j]))))
}

/** Annualised volatility of the current weights applied to trailing returns. */
export function portfolioVol(holdings: HoldingView[]) {
  const total = holdings.reduce((a, h) => a + h.marketValue, 0)
  if (!total) return NaN
  const rets = holdings.map((h) => tailReturns(h.symbol))
  const daily = rets[0].map((_, t) => holdings.reduce((a, h, k) => a + (h.marketValue / total) * rets[k][t], 0))
  const m = mean(daily)
  return Math.sqrt(daily.reduce((a, r) => a + (r - m) ** 2, 0) / (daily.length - 1)) * Math.sqrt(252)
}

export interface StopExposure {
  symbol: string
  qty: number
  ltp: number
  stop: number | null
  lossAtStop: number | null
  /** Last price is already at or below the stop */
  breached: boolean
}

/** Uses the stop-loss of the most recent buy for each open holding. */
export function stopExposure(holdings: HoldingView[], orders: Order[]): StopExposure[] {
  return holdings.map((h) => {
    const lastBuy = [...orders].reverse().find((o) => o.symbol === h.symbol && o.side === 'BUY' && o.status === 'EXECUTED' && o.stopLoss)
    const stop = lastBuy?.stopLoss ?? null
    const breached = stop !== null && h.ltp <= stop
    return { symbol: h.symbol, qty: h.qty, ltp: h.ltp, stop, breached, lossAtStop: stop !== null ? (breached ? 0 : (stop - h.ltp) * h.qty) : null }
  })
}

export interface Warning {
  level: 'warn' | 'info'
  text: string
}

export function riskWarnings(holdings: HoldingView[], equity: number, curve: EquityPoint[], t: RiskThresholds, stops: StopExposure[]): Warning[] {
  const w: Warning[] = []
  for (const h of holdings) {
    const pct = (h.marketValue / equity) * 100
    if (pct > t.maxPositionPct) w.push({ level: 'warn', text: `${h.symbol} is ${pct.toFixed(1)}% of equity (limit ${t.maxPositionPct}%).` })
  }
  const bySector = new Map<string, number>()
  holdings.forEach((h) => bySector.set(h.sector, (bySector.get(h.sector) ?? 0) + h.marketValue))
  for (const [s, v] of bySector) {
    const pct = (v / equity) * 100
    if (pct > t.maxSectorPct) w.push({ level: 'warn', text: `${s} sector is ${pct.toFixed(1)}% of equity (limit ${t.maxSectorPct}%).` })
  }
  for (const s of stops) {
    if (s.stop === null) w.push({ level: 'info', text: `${s.symbol} has no stop-loss recorded.` })
    else if (s.breached) w.push({ level: 'warn', text: `${s.symbol} last price ${s.ltp.toFixed(2)} is at or below its stop ${s.stop.toFixed(2)}.` })
    else if (s.lossAtStop !== null && (-s.lossAtStop / equity) * 100 > t.maxRiskPerTradePct)
      w.push({ level: 'warn', text: `${s.symbol}: loss to stop is ${((-s.lossAtStop / equity) * 100).toFixed(2)}% of equity (limit ${t.maxRiskPerTradePct}%).` })
  }
  const dd = maxDrawdown(curve.map((p) => p.value))
  if (-dd * 100 > t.maxPortfolioDrawdownPct) w.push({ level: 'warn', text: `Historical max drawdown ${(dd * 100).toFixed(1)}% exceeds the ${t.maxPortfolioDrawdownPct}% threshold.` })
  return w
}
