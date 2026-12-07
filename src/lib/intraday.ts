// Same-day (intraday) AI analysis on 5-minute bars.
//
// Question answered: "from this bar, is the stock more likely to be up or down in the next
// 15 / 30 / 60 minutes, or by today's close — and how often has that kind of call been right?"
//
// Every feature uses only bars up to the forecast bar. Models are re-trained for each test
// day using only earlier days (walk-forward), so the accuracy shown is out-of-sample.
// No model is 100% accurate; the confidence table shows how accuracy changes when you act
// only on the model's strongest calls.

import { fitLogistic, fitRidge, standardiser } from './models'
import { quantile } from './utils'

export interface IBar {
  t: number // exchange wall-clock seconds (encoded as UTC)
  o: number
  h: number
  l: number
  c: number
  v: number
}

export type Horizon = 3 | 6 | 12 | 'close'
export const HORIZONS: { value: Horizon; label: string }[] = [
  { value: 3, label: '15 min' },
  { value: 6, label: '30 min' },
  { value: 12, label: '1 hour' },
  { value: 'close', label: 'To close' },
]

export type IModelId = 'ensemble' | 'logistic' | 'knn' | 'ridge' | 'base'
export const INTRADAY_MODELS: { id: IModelId; label: string; how: string }[] = [
  { id: 'ensemble', label: 'Ensemble', how: 'Average of the logistic, k-NN and ridge models.' },
  { id: 'logistic', label: 'Logistic regression', how: 'Learns the chance of a rise from 12 intraday features (recent 5–60 min returns, move since open, gap, position in the day’s range, time of day, volume vs normal, distance from VWAP, index move, recent volatility).' },
  { id: 'knn', label: 'k-nearest neighbours', how: 'Finds the 50 most similar past 5-minute moments of this stock and reports what followed.' },
  { id: 'ridge', label: 'Ridge regression', how: 'Linear model from the same 12 features to the expected return.' },
  { id: 'base', label: 'Base rate (baseline)', how: 'How often this stock rose over the same horizon, ignoring the current setup. A useful model must beat it.' },
]

export const FEATURE_LABELS = ['5-min return', '15-min return', '30-min return', '60-min return', 'Move since open', 'Opening gap', 'Position in day range', 'Time of day', 'Volume vs normal', 'Distance from VWAP', 'Index move today', 'Recent volatility']

interface Row {
  i: number
  day: number
  x: number[]
  y: number | null // return to the horizon target; null when it isn't reached today (the live bar)
}

export interface IForecast {
  model: IModelId
  probUp: number
  median: number
  p10: number
  p90: number
  n: number
}

export interface IEvaluation {
  model: IModelId
  tests: number
  days: number
  hitRate: number
  baseHitRate: number
  brier: number
  baseBrier: number
  /** Accuracy when acting only on calls at least this confident */
  confidence: { minProb: number; n: number; perDay: number; hitRate: number; avgMove: number; netMove: number }[]
}

const dayOf = (t: number) => Math.floor(t / 86400)

/** Build feature rows; `horizon` decides the target. Rows of the last (possibly live) bar have y = null. */
export function buildRows(bars: IBar[], bench: IBar[], horizon: Horizon): Row[] {
  const n = bars.length
  const benchAt = new Map(bench.map((b) => [b.t, b.c]))
  const benchOpen = new Map<number, number>()
  for (const b of bench) if (!benchOpen.has(dayOf(b.t))) benchOpen.set(dayOf(b.t), b.o)
  // Index of each bar within its day, day boundaries, and typical cumulative volume by bar index.
  const dayStart: number[] = new Array(n)
  const dayEnd: number[] = new Array(n)
  for (let i = 0; i < n; i++) dayStart[i] = i > 0 && dayOf(bars[i - 1].t) === dayOf(bars[i].t) ? dayStart[i - 1] : i
  for (let i = n - 1; i >= 0; i--) dayEnd[i] = i < n - 1 && dayOf(bars[i + 1].t) === dayOf(bars[i].t) ? dayEnd[i + 1] : i
  const cumVolByIdx = new Map<number, number[]>() // bar-in-day index → cumulative volumes of previous days
  const rows: Row[] = []
  let lastBench = NaN
  let cumV = 0, cumPV = 0, hi = -Infinity, lo = Infinity
  const rets: number[] = []
  for (let i = 0; i < n; i++) {
    const b = bars[i]
    const k = i - dayStart[i]
    if (k === 0) {
      cumV = 0; cumPV = 0; hi = -Infinity; lo = Infinity
    }
    cumV += b.v
    cumPV += b.v * (b.h + b.l + b.c) / 3
    hi = Math.max(hi, b.h)
    lo = Math.min(lo, b.l)
    rets.push(i > 0 ? b.c / bars[i - 1].c - 1 : 0)
    if (benchAt.has(b.t)) lastBench = benchAt.get(b.t)!
    const prevCum = cumVolByIdx.get(k) ?? []
    const typical = prevCum.length ? prevCum.slice(-10).reduce((a, x) => a + x, 0) / Math.min(10, prevCum.length) : NaN
    const back = (m: number) => (i - m >= dayStart[i] ? b.c / bars[i - m].c - 1 : i - m >= 0 ? b.c / bars[i - m].c - 1 : NaN)
    const prevClose = dayStart[i] > 0 ? bars[dayStart[i] - 1].c : NaN
    const open = bars[dayStart[i]].o
    const r12 = rets.slice(-12)
    const vol12 = r12.length > 2 ? Math.sqrt(r12.reduce((a, x) => a + x * x, 0) / r12.length) : NaN
    const bo = benchOpen.get(dayOf(b.t))
    const x = [
      back(1), back(3), back(6), back(12),
      b.c / open - 1,
      open / prevClose - 1,
      hi > lo ? (b.c - lo) / (hi - lo) : 0.5,
      k / 75,
      typical > 0 ? cumV / typical : NaN,
      cumV > 0 ? b.c / (cumPV / cumV) - 1 : 0,
      bo && Number.isFinite(lastBench) ? lastBench / bo - 1 : 0,
      vol12,
    ]
    const j = horizon === 'close' ? dayEnd[i] : i + horizon
    const sameDay = j <= dayEnd[i] && j > i && j < n
    const isLast = i === n - 1
    if (x.every(Number.isFinite) && (sameDay || isLast)) rows.push({ i, day: dayOf(b.t), x, y: sameDay ? bars[j].c / b.c - 1 : null })
    // Record today's cumulative volume at this bar position, for later days' "volume vs normal"
    // (each position occurs once per day, and it is recorded after today's feature was computed).
    if (!cumVolByIdx.has(k)) cumVolByIdx.set(k, [])
    cumVolByIdx.get(k)!.push(cumV)
  }
  return rows
}

interface Trained {
  probUp: (x: number[]) => number
  dist: (x: number[]) => { median: number; p10: number; p90: number; probUp: number }
}

function train(model: IModelId, rows: Row[]): Trained | null {
  const tr = rows.filter((r) => r.y !== null) as (Row & { y: number })[]
  if (tr.length < 200) return null
  const ys = tr.map((r) => r.y)
  const base = { median: quantile(ys, 0.5), p10: quantile(ys, 0.1), p90: quantile(ys, 0.9), probUp: ys.filter((y) => y > 0).length / ys.length }
  if (model === 'base') return { probUp: () => base.probUp, dist: () => base }
  const z = standardiser(tr.map((r) => r.x))
  const X = tr.map((r) => z(r.x))
  if (model === 'logistic') {
    const f = fitLogistic(X, ys.map((y) => (y > 0 ? 1 : 0)), 80)
    return { probUp: (x) => f(z(x)), dist: (x) => ({ ...base, probUp: f(z(x)) }) }
  }
  if (model === 'ridge') {
    const f = fitRidge(X, ys, Math.max(1, tr.length * 0.05))
    const resid = X.map((r, i) => ys[i] - f(r))
    const d = (x: number[]) => {
      const m = f(z(x))
      return { median: m, p10: m + quantile(resid, 0.1), p90: m + quantile(resid, 0.9), probUp: resid.filter((e) => m + e > 0).length / resid.length }
    }
    return { probUp: (x) => d(x).probUp, dist: d }
  }
  if (model === 'knn') {
    const d = (x: number[]) => {
      const zx = z(x)
      const near = X.map((r, i) => ({ y: ys[i], d: r.reduce((a, v, j) => a + (v - zx[j]) ** 2, 0) })).sort((a, b) => a.d - b.d).slice(0, 50).map((q) => q.y)
      return { median: quantile(near, 0.5), p10: quantile(near, 0.1), p90: quantile(near, 0.9), probUp: near.filter((y) => y > 0).length / near.length }
    }
    return { probUp: (x) => d(x).probUp, dist: d }
  }
  // ensemble
  const parts = (['logistic', 'knn', 'ridge'] as IModelId[]).map((m) => train(m, rows)).filter((p): p is Trained => !!p)
  const d = (x: number[]) => {
    const ds = parts.map((p) => p.dist(x))
    const avg = (k: 'median' | 'p10' | 'p90' | 'probUp') => ds.reduce((a, q) => a + q[k], 0) / ds.length
    return { median: avg('median'), p10: avg('p10'), p90: avg('p90'), probUp: avg('probUp') }
  }
  return { probUp: (x) => d(x).probUp, dist: d }
}

/** Forecast from the latest bar using every earlier completed outcome. */
export function forecastNow(rows: Row[], model: IModelId): IForecast | null {
  const last = rows[rows.length - 1]
  if (!last) return null
  const m = train(model, rows.filter((r) => r.y !== null && r.i < last.i))
  if (!m) return null
  return { model, ...m.dist(last.x), n: rows.filter((r) => r.y !== null).length }
}

const THRESHOLDS = [0.5, 0.55, 0.6, 0.65, 0.7]

/**
 * Walk-forward: for each of the last `testDays` complete days, train on earlier days only and
 * predict every bar of that day. costPct = round-trip trading cost as a fraction of value.
 */
export function evaluateIntraday(rows: Row[], model: IModelId, costPct: number, testDays = 20): IEvaluation | null {
  const days = Array.from(new Set(rows.map((r) => r.day))).sort((a, b) => a - b)
  const complete = days.filter((d) => rows.some((r) => r.day === d && r.y !== null))
  // At least 10 days are kept for training only, so every tested day has a real history behind it.
  const tests = complete.slice(Math.max(10, complete.length - testDays))
  const recs: { p: number; base: number; y: number }[] = []
  for (const d of tests) {
    const before = rows.filter((r) => r.day < d)
    const m = train(model, before)
    const b = train('base', before)
    if (!m || !b) continue
    for (const r of rows) if (r.day === d && r.y !== null) recs.push({ p: m.probUp(r.x), base: b.probUp(r.x), y: r.y })
  }
  if (!recs.length) return null
  const up = (y: number) => (y > 0 ? 1 : 0)
  const hit = (p: number, y: number) => (p >= 0.5) === (y > 0)
  const nDays = tests.length
  return {
    model,
    tests: recs.length,
    days: nDays,
    hitRate: recs.filter((r) => hit(r.p, r.y)).length / recs.length,
    baseHitRate: recs.filter((r) => hit(r.base, r.y)).length / recs.length,
    brier: recs.reduce((a, r) => a + (r.p - up(r.y)) ** 2, 0) / recs.length,
    baseBrier: recs.reduce((a, r) => a + (r.base - up(r.y)) ** 2, 0) / recs.length,
    confidence: THRESHOLDS.map((th) => {
      const sel = recs.filter((r) => Math.max(r.p, 1 - r.p) >= th)
      const moves = sel.map((r) => (r.p >= 0.5 ? r.y : -r.y)) // return earned by following the call
      const avg = moves.length ? moves.reduce((a, x) => a + x, 0) / moves.length : NaN
      return { minProb: th, n: sel.length, perDay: sel.length / Math.max(1, nDays), hitRate: sel.length ? sel.filter((r) => hit(r.p, r.y)).length / sel.length : NaN, avgMove: avg, netMove: avg - costPct }
    }),
  }
}

/** Parse the API's [t, o, h, l, c, v] rows. */
export const toBars = (rows: [number, number, number, number, number, number][]): IBar[] => rows.map(([t, o, h, l, c, v]) => ({ t, o, h, l, c, v }))
