// Daily-bar backtester. Signals are evaluated on the close of session t and filled
// at the open of t+1 (plus slippage), so a signal never uses the bar it trades on.

import type { AnyChargeConfig } from '@/types'
import { getDaily, tradingDayList } from '@/data/provider'
import { computeCharges } from './charges'
import { maxDrawdown } from './indicators'
import { getStrategy } from './strategies'
import { mean } from './utils'

export interface BacktestConfig {
  symbols: string[]
  /** Strategy id from src/lib/strategies.ts */
  strategy: string
  /** Strategy parameters (see each strategy's `params`) */
  params: Record<string, number>
  stopPct: number
  targetPct: number
  sizingPct: number
  from: string
  to: string
  initialCapital: number
  slippageBps: number
  includeCosts: boolean
  benchmark: string
  /** Fraction of the date range reserved as out-of-sample (0–0.5) */
  oosFraction: number
}

export interface BtTrade {
  symbol: string
  entryDate: string
  exitDate: string
  entry: number
  exit: number
  qty: number
  gross: number
  costs: number
  net: number
  reason: string
  oos: boolean
}

export interface Metrics {
  totalReturn: number
  cagr: number
  maxDrawdown: number
  trades: number
  winRate: number
  profitFactor: number
  avgWin: number
  avgLoss: number
}

export interface BacktestResult {
  equity: { date: string; strategy: number; benchmark: number; gross: number }[]
  trades: BtTrade[]
  metrics: Metrics
  grossReturn: number
  netReturn: number
  totalCosts: number
  inSample: Metrics
  outSample: Metrics
  splitDate: string | null
  benchmarkReturn: number
}

function metricsFor(curve: number[], trades: BtTrade[], sessions: number): Metrics {
  const start = curve[0]
  const end = curve[curve.length - 1]
  const wins = trades.filter((t) => t.net > 0)
  const losses = trades.filter((t) => t.net <= 0)
  const grossWin = wins.reduce((a, t) => a + t.net, 0)
  const grossLoss = -losses.reduce((a, t) => a + t.net, 0)
  const years = Math.max(sessions / 252, 1 / 252)
  return {
    totalReturn: end / start - 1,
    cagr: Math.pow(end / start, 1 / years) - 1,
    maxDrawdown: maxDrawdown(curve),
    trades: trades.length,
    winRate: trades.length ? wins.length / trades.length : NaN,
    profitFactor: grossLoss > 0 ? grossWin / grossLoss : grossWin > 0 ? Infinity : NaN,
    avgWin: wins.length ? mean(wins.map((t) => t.net)) : NaN,
    avgLoss: losses.length ? mean(losses.map((t) => t.net)) : NaN,
  }
}

function simulate(cfg: BacktestConfig, charges: AnyChargeConfig, withCosts: boolean) {
  const days = tradingDayList()
  const i0 = Math.max(1, days.findIndex((d) => d >= cfg.from))
  let i1 = days.length - 1
  while (i1 > 0 && days[i1] > cfg.to) i1--
  const span = i1 - i0 + 1
  const splitIdx = cfg.oosFraction > 0 ? i0 + Math.floor(span * (1 - cfg.oosFraction)) : null
  const slip = withCosts ? cfg.slippageBps / 10000 : 0
  const perSymbol = cfg.initialCapital / cfg.symbols.length
  const curves: number[][] = []
  const trades: BtTrade[] = []
  let totalCosts = 0

  for (const symbol of cfg.symbols) {
    const d = getDaily(symbol)
    const { entry, exit } = getStrategy(cfg.strategy).signals(d, cfg.params)
    if (cfg.strategy === 'buy-hold') entry[i0 - 1] = true
    let cash = perSymbol
    let qty = 0
    let entryPx = 0
    let entryDate = ''
    let entryCost = 0
    const curve: number[] = []
    const close = (i: number, px: number, reason: string) => {
      const c = withCosts ? computeCharges(charges, { side: 'SELL', product: 'CNC', qty, price: px }).total : 0
      cash += qty * px - c
      totalCosts += c
      const gross = (px - entryPx) * qty
      trades.push({ symbol, entryDate, exitDate: days[i], entry: entryPx, exit: px, qty, gross, costs: entryCost + c, net: gross - entryCost - c, reason, oos: splitIdx !== null && days[i] >= days[splitIdx] })
      qty = 0
    }
    for (let i = i0; i <= i1; i++) {
      const bar = d[i]
      if (qty > 0) {
        const stop = cfg.stopPct > 0 ? entryPx * (1 - cfg.stopPct / 100) : -Infinity
        const tgt = cfg.targetPct > 0 ? entryPx * (1 + cfg.targetPct / 100) : Infinity
        if (bar.open <= stop) close(i, bar.open * (1 - slip), 'Stop (gap)')
        else if (bar.low <= stop) close(i, stop * (1 - slip), 'Stop-loss')
        else if (bar.open >= tgt) close(i, bar.open * (1 - slip), 'Target (gap)')
        else if (bar.high >= tgt) close(i, tgt * (1 - slip), 'Target')
        else if (exit[i - 1]) close(i, bar.open * (1 - slip), 'Exit signal')
      } else if (entry[i - 1] && i < i1) {
        const px = bar.open * (1 + slip)
        const budget = (cash * cfg.sizingPct) / 100
        let q = Math.floor(budget / px)
        let c = withCosts ? computeCharges(charges, { side: 'BUY', product: 'CNC', qty: q, price: px }).total : 0
        while (q > 0 && q * px + c > cash) {
          q--
          c = withCosts ? computeCharges(charges, { side: 'BUY', product: 'CNC', qty: q, price: px }).total : 0
        }
        if (q > 0) {
          cash -= q * px + c
          totalCosts += c
          qty = q
          entryPx = px
          entryCost = c
          entryDate = days[i]
        }
      }
      curve.push(cash + qty * bar.close)
    }
    if (qty > 0) close(i1, d[i1].close * (1 - slip), 'End of test')
    curve[curve.length - 1] = cash
    curves.push(curve)
  }
  const equity = curves[0].map((_, k) => curves.reduce((a, c) => a + c[k], 0))
  return { equity, trades, totalCosts, i0, i1, splitIdx }
}

export function runBacktest(cfg: BacktestConfig, charges: AnyChargeConfig): BacktestResult {
  const days = tradingDayList()
  const net = simulate(cfg, charges, cfg.includeCosts)
  const gross = simulate(cfg, charges, false)
  const bench = getDaily(cfg.benchmark)
  const b0 = bench[net.i0].close
  const equity = net.equity.map((v, k) => ({
    date: days[net.i0 + k],
    strategy: v,
    gross: gross.equity[k],
    benchmark: (cfg.initialCapital * bench[net.i0 + k].close) / b0,
  }))
  const sessions = net.i1 - net.i0 + 1
  const split = net.splitIdx
  let inSample = metricsFor(net.equity, net.trades, sessions)
  let outSample = inSample
  if (split !== null) {
    const k = split - net.i0
    inSample = metricsFor(net.equity.slice(0, k + 1), net.trades.filter((t) => !t.oos), k + 1)
    outSample = metricsFor(net.equity.slice(k), net.trades.filter((t) => t.oos), sessions - k)
  }
  return {
    equity,
    trades: net.trades,
    metrics: metricsFor(net.equity, net.trades, sessions),
    grossReturn: gross.equity[gross.equity.length - 1] / cfg.initialCapital - 1,
    netReturn: net.equity[net.equity.length - 1] / cfg.initialCapital - 1,
    totalCosts: net.totalCosts,
    inSample,
    outSample,
    splitDate: split !== null ? days[split] : null,
    benchmarkReturn: bench[net.i1].close / b0 - 1,
  }
}
