// Strategy library. Each strategy turns daily bars into long-only entry/exit signals
// evaluated on the close of day t (no look-ahead). The backtester fills them at the
// open of t+1; the scanner reports today's state for every stock.

import type { Candle } from '@/types'
import { adx, atr, bollinger, ema, macd, priorHighest, priorLowest, roc, rsi, sma, stochastic, supertrend } from './indicators'

export type StrategyFamily = 'Trend following' | 'Breakout' | 'Mean reversion' | 'Momentum' | 'Volume' | 'Benchmark'

export interface StrategyParam {
  key: string
  label: string
  default: number
  min: number
  max: number
  step?: number
}

export interface StrategyDef {
  id: string
  label: string
  family: StrategyFamily
  entry: string
  exit: string
  /** Typical market conditions where it is designed to work */
  bestIn: string
  params: StrategyParam[]
  validate?: (p: Record<string, number>) => string | null
  signals: (bars: Candle[], p: Record<string, number>) => { entry: boolean[]; exit: boolean[] }
}

interface Series {
  o: number[]
  h: number[]
  l: number[]
  c: number[]
  v: number[]
  n: number
}

const series = (bars: Candle[]): Series => ({
  o: bars.map((b) => b.open),
  h: bars.map((b) => b.high),
  l: bars.map((b) => b.low),
  c: bars.map((b) => b.close),
  v: bars.map((b) => b.volume),
  n: bars.length,
})

const empty = (n: number) => ({ entry: new Array<boolean>(n).fill(false), exit: new Array<boolean>(n).fill(false) })
const crossAbove = (a: number[], b: number[], i: number) => i > 0 && a[i - 1] <= b[i - 1] && a[i] > b[i]
const crossBelow = (a: number[], b: number[], i: number) => i > 0 && a[i - 1] >= b[i - 1] && a[i] < b[i]
const constant = (n: number, v: number) => new Array<number>(n).fill(v)

export const STRATEGIES: StrategyDef[] = [
  // ------------------------------------------------------------ trend following
  {
    id: 'sma-cross', label: 'SMA crossover', family: 'Trend following',
    entry: 'Fast SMA crosses above slow SMA', exit: 'Fast SMA crosses below slow SMA', bestIn: 'Sustained trends',
    params: [{ key: 'fast', label: 'Fast SMA', default: 20, min: 2, max: 200 }, { key: 'slow', label: 'Slow SMA', default: 50, min: 3, max: 400 }],
    validate: (p) => (p.fast >= p.slow ? 'Fast period must be shorter than slow period' : null),
    signals: (bars, p) => {
      const s = series(bars), f = sma(s.c, p.fast), sl = sma(s.c, p.slow), r = empty(s.n)
      for (let i = 1; i < s.n; i++) { r.entry[i] = crossAbove(f, sl, i); r.exit[i] = crossBelow(f, sl, i) }
      return r
    },
  },
  {
    id: 'golden-cross', label: 'Golden cross (50/200)', family: 'Trend following',
    entry: 'SMA 50 crosses above SMA 200', exit: 'SMA 50 crosses below SMA 200 (death cross)', bestIn: 'Long, multi-month trends',
    params: [],
    signals: (bars) => {
      const s = series(bars), f = sma(s.c, 50), sl = sma(s.c, 200), r = empty(s.n)
      for (let i = 1; i < s.n; i++) { r.entry[i] = crossAbove(f, sl, i); r.exit[i] = crossBelow(f, sl, i) }
      return r
    },
  },
  {
    id: 'ema-cross', label: 'EMA crossover', family: 'Trend following',
    entry: 'Fast EMA crosses above slow EMA', exit: 'Fast EMA crosses below slow EMA', bestIn: 'Trends; reacts faster than SMA',
    params: [{ key: 'fast', label: 'Fast EMA', default: 9, min: 2, max: 100 }, { key: 'slow', label: 'Slow EMA', default: 21, min: 3, max: 300 }],
    validate: (p) => (p.fast >= p.slow ? 'Fast period must be shorter than slow period' : null),
    signals: (bars, p) => {
      const s = series(bars), f = ema(s.c, p.fast), sl = ema(s.c, p.slow), r = empty(s.n)
      for (let i = 1; i < s.n; i++) { r.entry[i] = crossAbove(f, sl, i); r.exit[i] = crossBelow(f, sl, i) }
      return r
    },
  },
  {
    id: 'macd-cross', label: 'MACD signal crossover', family: 'Trend following',
    entry: 'MACD line crosses above its signal line', exit: 'MACD line crosses below its signal line', bestIn: 'Trend changes',
    params: [{ key: 'fast', label: 'Fast EMA', default: 12, min: 2, max: 50 }, { key: 'slow', label: 'Slow EMA', default: 26, min: 3, max: 100 }, { key: 'signal', label: 'Signal', default: 9, min: 2, max: 50 }],
    validate: (p) => (p.fast >= p.slow ? 'Fast period must be shorter than slow period' : null),
    signals: (bars, p) => {
      const s = series(bars), m = macd(s.c, p.fast, p.slow, p.signal), r = empty(s.n)
      for (let i = 1; i < s.n; i++) { r.entry[i] = crossAbove(m.line, m.signal, i); r.exit[i] = crossBelow(m.line, m.signal, i) }
      return r
    },
  },
  {
    id: 'supertrend', label: 'Supertrend', family: 'Trend following',
    entry: 'Supertrend flips to up-trend', exit: 'Supertrend flips to down-trend', bestIn: 'Trending stocks; ATR-based trailing exit',
    params: [{ key: 'period', label: 'ATR period', default: 10, min: 2, max: 50 }, { key: 'mult', label: 'Multiplier', default: 3, min: 0.5, max: 10, step: 0.5 }],
    signals: (bars, p) => {
      const s = series(bars), d = supertrend(s.h, s.l, s.c, p.period, p.mult), r = empty(s.n)
      for (let i = 1; i < s.n; i++) { r.entry[i] = d[i - 1] === -1 && d[i] === 1; r.exit[i] = d[i - 1] === 1 && d[i] === -1 }
      return r
    },
  },
  {
    id: 'adx-trend', label: 'ADX trend strength', family: 'Trend following',
    entry: 'ADX above threshold and +DI crosses above −DI', exit: '+DI crosses below −DI', bestIn: 'Strong directional moves only',
    params: [{ key: 'period', label: 'ADX period', default: 14, min: 5, max: 50 }, { key: 'threshold', label: 'Min ADX', default: 25, min: 10, max: 50 }],
    signals: (bars, p) => {
      const s = series(bars), a = adx(s.h, s.l, s.c, p.period), r = empty(s.n)
      for (let i = 1; i < s.n; i++) {
        r.entry[i] = a.adx[i] > p.threshold && a.plusDI[i] > a.minusDI[i] && !(a.adx[i - 1] > p.threshold && a.plusDI[i - 1] > a.minusDI[i - 1])
        r.exit[i] = crossBelow(a.plusDI, a.minusDI, i)
      }
      return r
    },
  },
  {
    id: 'ma-trend', label: 'Price vs moving average', family: 'Trend following',
    entry: 'Close crosses above its N-day SMA', exit: 'Close crosses below its N-day SMA', bestIn: 'Simple trend filter (e.g. 200-day)',
    params: [{ key: 'period', label: 'SMA period', default: 200, min: 5, max: 400 }],
    signals: (bars, p) => {
      const s = series(bars), m = sma(s.c, p.period), r = empty(s.n)
      for (let i = 1; i < s.n; i++) { r.entry[i] = crossAbove(s.c, m, i); r.exit[i] = crossBelow(s.c, m, i) }
      return r
    },
  },

  // ------------------------------------------------------------ breakout
  {
    id: 'breakout', label: 'Donchian channel breakout (Turtle)', family: 'Breakout',
    entry: 'Close above the highest high of the prior N days', exit: 'Close below the lowest low of the prior M days', bestIn: 'Range expansions, new trends',
    params: [{ key: 'entryN', label: 'Entry lookback N', default: 20, min: 5, max: 260 }, { key: 'exitN', label: 'Exit lookback M', default: 10, min: 2, max: 260 }],
    signals: (bars, p) => {
      const s = series(bars), hi = priorHighest(s.h, p.entryN), lo = priorLowest(s.l, p.exitN), r = empty(s.n)
      for (let i = 0; i < s.n; i++) { r.entry[i] = s.c[i] > hi[i]; r.exit[i] = s.c[i] < lo[i] }
      return r
    },
  },
  {
    id: 'high-52w', label: '52-week high breakout', family: 'Breakout',
    entry: 'Close above the prior 52-week (252-day) high', exit: 'Close below the N-day SMA', bestIn: 'Leaders making new highs',
    params: [{ key: 'exitMa', label: 'Exit SMA', default: 50, min: 5, max: 200 }],
    signals: (bars, p) => {
      const s = series(bars), hi = priorHighest(s.h, 252), m = sma(s.c, p.exitMa), r = empty(s.n)
      for (let i = 0; i < s.n; i++) { r.entry[i] = s.c[i] > hi[i]; r.exit[i] = s.c[i] < m[i] }
      return r
    },
  },
  {
    id: 'bb-breakout', label: 'Bollinger band breakout', family: 'Breakout',
    entry: 'Close above the upper band', exit: 'Close below the middle band (SMA)', bestIn: 'Volatility expansions',
    params: [{ key: 'period', label: 'Period', default: 20, min: 5, max: 100 }, { key: 'k', label: 'Std devs', default: 2, min: 0.5, max: 4, step: 0.5 }],
    signals: (bars, p) => {
      const s = series(bars), b = bollinger(s.c, p.period, p.k), r = empty(s.n)
      for (let i = 1; i < s.n; i++) { r.entry[i] = crossAbove(s.c, b.upper, i); r.exit[i] = crossBelow(s.c, b.mid, i) }
      return r
    },
  },

  {
    id: 'keltner', label: 'Keltner channel breakout', family: 'Breakout',
    entry: 'Close above EMA(N) + multiplier × ATR(10)', exit: 'Close below EMA(N)', bestIn: 'Strong moves, filtered by volatility',
    params: [{ key: 'period', label: 'EMA period', default: 20, min: 5, max: 100 }, { key: 'mult', label: 'ATR multiplier', default: 2, min: 0.5, max: 5, step: 0.5 }],
    signals: (bars, p) => {
      const s = series(bars), m = ema(s.c, p.period), a = atr(s.h, s.l, s.c, 10), up = m.map((x, i) => x + p.mult * a[i]), r = empty(s.n)
      for (let i = 1; i < s.n; i++) { r.entry[i] = crossAbove(s.c, up, i); r.exit[i] = crossBelow(s.c, m, i) }
      return r
    },
  },

  // ------------------------------------------------------------ mean reversion
  {
    id: 'rsi-reversion', label: 'RSI oversold reversal', family: 'Mean reversion',
    entry: 'RSI(14) below the lower band', exit: 'RSI(14) above the upper band', bestIn: 'Range-bound stocks',
    params: [{ key: 'low', label: 'RSI lower band', default: 30, min: 5, max: 50 }, { key: 'high', label: 'RSI upper band', default: 60, min: 40, max: 95 }],
    validate: (p) => (p.low >= p.high ? 'RSI lower band must be below upper band' : null),
    signals: (bars, p) => {
      const s = series(bars), x = rsi(s.c, 14), r = empty(s.n)
      for (let i = 0; i < s.n; i++) { r.entry[i] = x[i] < p.low; r.exit[i] = x[i] > p.high }
      return r
    },
  },
  {
    id: 'rsi2', label: 'RSI(2) pullback in up-trend (Connors)', family: 'Mean reversion',
    entry: 'Close above SMA 200 and RSI(2) below threshold', exit: 'Close above SMA 5', bestIn: 'Short dips inside long up-trends',
    params: [{ key: 'threshold', label: 'RSI(2) below', default: 10, min: 1, max: 40 }],
    signals: (bars, p) => {
      const s = series(bars), x = rsi(s.c, 2), m200 = sma(s.c, 200), m5 = sma(s.c, 5), r = empty(s.n)
      for (let i = 0; i < s.n; i++) { r.entry[i] = s.c[i] > m200[i] && x[i] < p.threshold; r.exit[i] = s.c[i] > m5[i] }
      return r
    },
  },
  {
    id: 'bb-reversion', label: 'Bollinger band reversion', family: 'Mean reversion',
    entry: 'Close below the lower band', exit: 'Close back above the middle band', bestIn: 'Range-bound, mean-reverting stocks',
    params: [{ key: 'period', label: 'Period', default: 20, min: 5, max: 100 }, { key: 'k', label: 'Std devs', default: 2, min: 0.5, max: 4, step: 0.5 }],
    signals: (bars, p) => {
      const s = series(bars), b = bollinger(s.c, p.period, p.k), r = empty(s.n)
      for (let i = 0; i < s.n; i++) { r.entry[i] = s.c[i] < b.lower[i]; r.exit[i] = s.c[i] > b.mid[i] }
      return r
    },
  },
  {
    id: 'stochastic', label: 'Stochastic oversold crossover', family: 'Mean reversion',
    entry: '%K crosses above %D while below the oversold level', exit: '%K above the overbought level', bestIn: 'Oscillating, range-bound prices',
    params: [{ key: 'period', label: '%K period', default: 14, min: 3, max: 50 }, { key: 'oversold', label: 'Oversold', default: 20, min: 5, max: 40 }, { key: 'overbought', label: 'Overbought', default: 80, min: 60, max: 95 }],
    validate: (p) => (p.oversold >= p.overbought ? 'Oversold must be below overbought' : null),
    signals: (bars, p) => {
      const s = series(bars), st = stochastic(s.h, s.l, s.c, p.period, 3), r = empty(s.n)
      for (let i = 1; i < s.n; i++) { r.entry[i] = crossAbove(st.k, st.d, i) && st.k[i] < p.oversold; r.exit[i] = st.k[i] > p.overbought }
      return r
    },
  },

  // ------------------------------------------------------------ momentum
  {
    id: 'roc-momentum', label: 'Rate-of-change momentum', family: 'Momentum',
    entry: 'N-day return crosses above the threshold while above SMA 200', exit: 'N-day return turns negative', bestIn: 'Persistent momentum',
    params: [{ key: 'period', label: 'ROC period (days)', default: 63, min: 5, max: 252 }, { key: 'threshold', label: 'Entry above (%)', default: 10, min: 0, max: 100 }],
    signals: (bars, p) => {
      const s = series(bars), x = roc(s.c, p.period), m200 = sma(s.c, 200), th = constant(s.n, p.threshold / 100), zero = constant(s.n, 0), r = empty(s.n)
      for (let i = 1; i < s.n; i++) { r.entry[i] = crossAbove(x, th, i) && s.c[i] > m200[i]; r.exit[i] = crossBelow(x, zero, i) }
      return r
    },
  },

  // ------------------------------------------------------------ volume
  {
    id: 'volume-breakout', label: 'Volume-confirmed breakout', family: 'Volume',
    entry: 'Close above the prior N-day high on volume ≥ X × its 20-day average', exit: 'Close below the 20-day SMA', bestIn: 'Breakouts backed by participation',
    params: [{ key: 'lookback', label: 'High lookback N', default: 20, min: 5, max: 120 }, { key: 'volMult', label: 'Volume multiple', default: 1.5, min: 1, max: 5, step: 0.1 }],
    signals: (bars, p) => {
      const s = series(bars), hi = priorHighest(s.h, p.lookback), avgV = sma(s.v, 20), m20 = sma(s.c, 20), r = empty(s.n)
      for (let i = 1; i < s.n; i++) { r.entry[i] = s.c[i] > hi[i] && s.v[i] >= p.volMult * avgV[i - 1]; r.exit[i] = s.c[i] < m20[i] }
      return r
    },
  },

  // ------------------------------------------------------------ benchmark
  {
    id: 'buy-hold', label: 'Buy & hold', family: 'Benchmark',
    entry: 'Buy on the first session', exit: 'Hold to the end', bestIn: 'Reference to compare every strategy against',
    params: [],
    signals: (bars) => empty(bars.length),
  },
]

const byId = new Map(STRATEGIES.map((s) => [s.id, s]))
export const getStrategy = (id: string) => byId.get(id) ?? STRATEGIES[0]
export const defaultParams = (id: string) => Object.fromEntries(getStrategy(id).params.map((p) => [p.key, p.default]))

export function validateParams(id: string, p: Record<string, number>): string[] {
  const def = getStrategy(id)
  const errs: string[] = []
  for (const q of def.params) {
    const v = p[q.key]
    if (!Number.isFinite(v) || v < q.min || v > q.max) errs.push(`${q.label} must be between ${q.min} and ${q.max}`)
  }
  const extra = def.validate?.(p)
  if (extra) errs.push(extra)
  return errs
}

export type SignalState = 'BUY' | 'SELL' | 'HOLD' | 'NONE'

export interface ScanResult {
  state: SignalState
  /** Session of the most recent entry signal, if any */
  lastEntry: string | null
  lastExit: string | null
  /** For HOLD: sessions since the open entry */
  heldFor: number | null
}

/** Today's state for one stock: a fresh entry or exit signal, still in a position, or flat. */
export function scan(id: string, bars: Candle[], p: Record<string, number>): ScanResult {
  const n = bars.length
  if (!n || id === 'buy-hold') return { state: 'NONE', lastEntry: null, lastExit: null, heldFor: null }
  const { entry, exit } = getStrategy(id).signals(bars, p)
  let inPos = false
  let since = -1
  let lastEntry: number | null = null
  let lastExit: number | null = null
  for (let i = 0; i < n; i++) {
    if (!inPos && entry[i]) {
      inPos = true
      since = i
      lastEntry = i
    } else if (inPos && exit[i]) {
      inPos = false
      lastExit = i
    }
  }
  const last = n - 1
  const state: SignalState = lastEntry === last ? 'BUY' : lastExit === last ? 'SELL' : inPos ? 'HOLD' : 'NONE'
  return {
    state,
    lastEntry: lastEntry !== null ? String(bars[lastEntry].time) : null,
    lastExit: lastExit !== null ? String(bars[lastExit].time) : null,
    heldFor: inPos ? last - since : null,
  }
}
