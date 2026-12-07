// Trade setup: one clear, rule-based answer for a stock — BUY, SELL (exit) or WAIT — with entry,
// stop-loss, target and quantity, plus how the exact same rule did on this stock's own history.
// The rule is fixed (not fitted to the stock), so the past record is an honest check, not a curve fit.

import type { Candle } from '@/types'
import { atr, ema, rsi } from './indicators'
import { toTick } from './market'

export type SetupAction = 'BUY' | 'SELL' | 'WAIT'
export type Trend = 'UP' | 'DOWN' | 'SIDEWAYS'

export const RULE = {
  fast: 50,
  slow: 200,
  rsiLow: 40,
  rsiHigh: 70,
  stopAtr: 2,
  targetAtr: 3,
  maxHold: 20,
  /** Round-trip cost (brokerage, taxes, slippage) charged on every past trade */
  cost: 0.0025,
  /** Share of equity risked per trade when sizing the quantity */
  riskPerTrade: 0.01,
} as const

export interface PastRecord {
  trades: number
  wins: number
  winRate: number
  /** Average result per trade, after costs, as a fraction of the entry price */
  avgReturn: number
  /** Average result per trade in R (multiples of the amount risked) */
  avgR: number
  totalReturn: number
  avgHold: number
  /** Same stop/target/hold, entering on every session regardless of signal — the "no rule" baseline */
  baseWinRate: number
  baseAvgReturn: number
  lastTrades: { entryDate: string; exitDate: string; entry: number; exit: number; ret: number; reason: 'target' | 'stop' | 'time' }[]
}

export interface TradeSetup {
  action: SetupAction
  trend: Trend
  headline: string
  reasons: string[]
  asOf: string
  entry: number
  stopLoss: number
  target: number
  riskPerShare: number
  rewardPerShare: number
  qty: number
  rsi: number
  atr: number
  record: PastRecord | null
}

interface Series {
  o: number[]; h: number[]; l: number[]; c: number[]
  fast: number[]; slow: number[]; rsi: number[]; atr: number[]
}

function series(bars: Candle[]): Series {
  const o = bars.map((b) => b.open), h = bars.map((b) => b.high), l = bars.map((b) => b.low), c = bars.map((b) => b.close)
  return { o, h, l, c, fast: ema(c, RULE.fast), slow: ema(c, RULE.slow), rsi: rsi(c, 14), atr: atr(h, l, c, 14) }
}

function trendAt(s: Series, i: number): Trend {
  const c = s.c[i], f = s.fast[i], sl = s.slow[i]
  if (!Number.isFinite(f) || !Number.isFinite(sl)) return 'SIDEWAYS'
  if (c > f && f > sl) return 'UP'
  if (c < f && f < sl) return 'DOWN'
  return 'SIDEWAYS'
}

const buySignal = (s: Series, i: number) => trendAt(s, i) === 'UP' && s.rsi[i] >= RULE.rsiLow && s.rsi[i] <= RULE.rsiHigh && s.atr[i] > 0

/** Walk a trade forward from a close entry at `i`: exit at stop, target, or after maxHold sessions. */
function walk(s: Series, i: number) {
  const entry = s.c[i]
  const stop = entry - RULE.stopAtr * s.atr[i]
  const target = entry + RULE.targetAtr * s.atr[i]
  const last = Math.min(s.c.length - 1, i + RULE.maxHold)
  for (let j = i + 1; j <= last; j++) {
    // Gaps fill at the open; if both levels sit inside one bar, assume the stop came first.
    if (s.l[j] <= stop) return { j, exit: Math.min(stop, s.o[j]), reason: 'stop' as const }
    if (s.h[j] >= target) return { j, exit: Math.max(target, s.o[j]), reason: 'target' as const }
  }
  if (last === i + RULE.maxHold) return { j: last, exit: s.c[last], reason: 'time' as const }
  return null // trade still open at the end of the data
}

function pastRecord(bars: Candle[], s: Series): PastRecord | null {
  const start = RULE.slow + 20
  const out: PastRecord['lastTrades'] = []
  let sumR = 0, hold = 0
  for (let i = start; i < s.c.length - 1; ) {
    if (!buySignal(s, i)) { i++; continue }
    const t = walk(s, i)
    if (!t) break
    const ret = t.exit / s.c[i] - 1 - RULE.cost
    sumR += ret / ((RULE.stopAtr * s.atr[i]) / s.c[i])
    hold += t.j - i
    out.push({ entryDate: String(bars[i].time), exitDate: String(bars[t.j].time), entry: s.c[i], exit: t.exit, ret, reason: t.reason })
    i = t.j + 1 // one trade at a time
  }
  let bN = 0, bWins = 0, bSum = 0
  for (let i = start; i < s.c.length - 1; i++) {
    if (!(s.atr[i] > 0)) continue
    const t = walk(s, i)
    if (!t) break
    const ret = t.exit / s.c[i] - 1 - RULE.cost
    bN++
    bWins += Number(ret > 0)
    bSum += ret
  }
  if (!out.length) return null
  const wins = out.filter((t) => t.ret > 0).length
  return {
    trades: out.length,
    wins,
    winRate: wins / out.length,
    avgReturn: out.reduce((a, t) => a + t.ret, 0) / out.length,
    avgR: sumR / out.length,
    totalReturn: out.reduce((a, t) => a * (1 + t.ret), 1) - 1,
    avgHold: hold / out.length,
    baseWinRate: bN ? bWins / bN : 0,
    baseAvgReturn: bN ? bSum / bN : 0,
    lastTrades: out.slice(-5).reverse(),
  }
}


/**
 * Today's setup for a stock from its daily bars. `price` is the live price (defaults to the last close);
 * `equity`/`cash`/`held` size the quantity and decide whether SELL applies.
 */
export function tradeSetup(bars: Candle[], opts: { price?: number; equity: number; cash: number; held: number }): TradeSetup | null {
  if (bars.length < RULE.slow + 40) return null
  const s = series(bars)
  const i = bars.length - 1
  const trend = trendAt(s, i)
  const a = s.atr[i]
  const r = s.rsi[i]
  const entry = opts.price && opts.price > 0 ? opts.price : s.c[i]
  const stopLoss = toTick(entry - RULE.stopAtr * a)
  const target = toTick(entry + RULE.targetAtr * a)
  const riskPerShare = entry - stopLoss
  const record = pastRecord(bars, s)
  const fmt = (x: number) => x.toFixed(2)
  const reasons: string[] = []

  const trendText = {
    UP: `Trend is UP: price ${fmt(s.c[i])} is above the 50-day average (${fmt(s.fast[i])}), which is above the 200-day average (${fmt(s.slow[i])}).`,
    DOWN: `Trend is DOWN: price ${fmt(s.c[i])} is below the 50-day average (${fmt(s.fast[i])}), which is below the 200-day average (${fmt(s.slow[i])}).`,
    SIDEWAYS: `No clear trend: the price and the 50/200-day averages (${fmt(s.fast[i])} / ${fmt(s.slow[i])}) are mixed.`,
  }[trend]
  reasons.push(trendText)

  let action: SetupAction = 'WAIT'
  let headline = ''
  if (trend === 'UP' && r >= RULE.rsiLow && r <= RULE.rsiHigh) {
    reasons.push(`RSI ${r.toFixed(0)} is in the healthy ${RULE.rsiLow}–${RULE.rsiHigh} zone (not overbought).`)
    if (record && record.avgReturn <= 0) {
      headline = 'Signal is BUY, but this rule lost money on this stock before — wait'
      reasons.push(`On ${record.trades} past signals this rule averaged ${(record.avgReturn * 100).toFixed(2)}% per trade after costs on this stock, so it is not trusted here.`)
    } else {
      action = 'BUY'
      headline = 'BUY — up-trend with room to run'
    }
  } else if (trend === 'UP' && r > RULE.rsiHigh) {
    headline = 'WAIT — up-trend, but overbought; wait for a dip'
    reasons.push(`RSI ${r.toFixed(0)} is above ${RULE.rsiHigh}: the stock has run up fast. Buying here often means buying the top of a short move.`)
  } else if (trend === 'UP') {
    headline = 'WAIT — up-trend, but momentum is weak'
    reasons.push(`RSI ${r.toFixed(0)} is below ${RULE.rsiLow}: the up-trend is losing strength.`)
  } else if (trend === 'DOWN') {
    action = opts.held > 0 ? 'SELL' : 'WAIT'
    headline = opts.held > 0 ? 'SELL — you hold it and the trend is DOWN' : 'AVOID — trend is DOWN, do not buy'
    reasons.push(opts.held > 0 ? `You hold ${opts.held} shares. Exiting limits further loss while the trend is down.` : 'Buying in a down-trend fights the market. Short selling is not simulated, so the only action is to stay out.')
  } else {
    headline = 'WAIT — no clear direction'
    reasons.push('Without a trend there is no edge in either direction. Wait until the trend turns UP.')
  }
  if (action !== 'SELL' && opts.held > 0 && s.c[i] < s.fast[i]) reasons.push(`You hold ${opts.held} shares and the price is below the 50-day average — consider tightening your stop.`)

  const byRisk = riskPerShare > 0 ? Math.floor((opts.equity * RULE.riskPerTrade) / riskPerShare) : 0
  const byCash = Math.floor(opts.cash / (entry * 1.003))
  const qty = action === 'BUY' ? Math.max(0, Math.min(byRisk, byCash)) : action === 'SELL' ? opts.held : 0

  return { action, trend, headline, reasons, asOf: String(bars[i].time), entry, stopLoss, target, riskPerShare, rewardPerShare: target - entry, qty, rsi: r, atr: a, record }
}
