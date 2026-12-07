// AI model types for historical outcome estimation. Every model is trained only on
// sessions whose outcome was already known on the forecast date (no look-ahead), and
// is scored by walk-forward testing: re-trained at each past test date, predicting the
// next H sessions, and compared with what actually happened and with a naive baseline.
// Everything runs in the browser on the loaded exchange data — free, no external AI API.

import { FEATURE_DEFS, WARMUP, features, precompute, type FeatureKey, type Precomputed } from './analysis'
import { sma } from './indicators'
import { getDaily } from '@/data/provider'
import { addDays, nextTradingDay } from '@/data/calendar'
import { mulberry32 } from './random'
import { quantile } from './utils'

export type ModelId = 'ensemble' | 'knn' | 'ridge' | 'logistic' | 'regime' | 'monte-carlo' | 'base-rate'

export interface ModelInfo {
  id: ModelId
  label: string
  kind: 'Machine learning' | 'Similarity search' | 'Statistical' | 'Simulation' | 'Ensemble' | 'Baseline'
  summary: string
  how: string
}

export const MODELS: ModelInfo[] = [
  { id: 'ensemble', label: 'Ensemble', kind: 'Ensemble', summary: 'Average of the k-NN, ridge, regime and Monte Carlo models.', how: 'Takes the median return, range and up-probability of four different models and averages them. Combining models with different assumptions usually reduces the error of any single one.' },
  { id: 'knn', label: 'k-nearest neighbours', kind: 'Similarity search', summary: 'Outcomes of the 30 most similar past setups of this stock.', how: 'Standardises 10 technical features (returns, volatility, volume, trend, RSI, MACD, index move), finds the 30 past sessions closest to today, and reports what happened over the next H sessions after them.' },
  { id: 'ridge', label: 'Ridge regression', kind: 'Machine learning', summary: 'Linear model from the 10 features to the H-session return.', how: 'Fits a regularised linear regression on every earlier session of this stock (features → return over the next H sessions). The range comes from the model\'s own past errors.' },
  { id: 'logistic', label: 'Logistic regression', kind: 'Machine learning', summary: 'Probability that the H-session return is positive.', how: 'Fits a regularised logistic classifier (gradient descent) to predict whether the stock rose over the next H sessions. It outputs a probability only; the range shown is the base rate.' },
  { id: 'regime', label: 'Regime model', kind: 'Statistical', summary: 'Past outcomes in the same trend and volatility regime.', how: 'Classifies each session by trend (above/below the 200-day average) and volatility (low/medium/high tercile) and reports outcomes from past sessions in today\'s regime.' },
  { id: 'monte-carlo', label: 'Monte Carlo simulation', kind: 'Simulation', summary: '2,000 simulated paths from the last year of daily returns.', how: 'Re-samples blocks of five consecutive daily returns from the past 252 sessions to build 2,000 possible H-session paths, and reports their distribution.' },
  { id: 'base-rate', label: 'Base rate (baseline)', kind: 'Baseline', summary: 'All past H-session returns of this stock, unconditioned.', how: 'Ignores today\'s setup entirely. Any model worth using should beat this baseline in the walk-forward test.' },
]

export interface Forecast {
  model: ModelId
  /** Median expected return over H sessions (fraction); null when the model only gives a probability */
  median: number | null
  p10: number
  p90: number
  probUp: number
  /** Training samples used */
  n: number
}

export interface Evaluation {
  tests: number
  /** Share of tests where the predicted direction was right */
  hitRate: number
  baseHitRate: number
  /** Mean absolute error of the median forecast (null for probability-only models) */
  mae: number | null
  baseMae: number
  /** Share of actual outcomes inside the 10–90% range (target ≈ 80%) */
  coverage: number
  brier: number
  baseBrier: number
}

interface Sample {
  i: number
  x: number[]
  y: number
}

const KEYS = FEATURE_DEFS.map((d) => d.key as FeatureKey)

const sampleCache = new WeakMap<Precomputed, Map<number, Sample[]>>()

/**
 * A placeholder bar, not a traded session: zero volume with a flat open = high = low = close. The
 * dataset forward-fills missing sessions and back-fills pre-listing history this way, so such bars
 * carry no information and must not be trained on or scored. `open` is optional because
 * Precomputed keeps no opens; for any valid bar high === low === close already forces
 * open === close, so the test is the same either way.
 */
export function isSyntheticBar(bar: { open?: number; high: number; low: number; close: number; volume: number }) {
  return bar.volume === 0 && bar.high === bar.close && bar.low === bar.close && (bar.open === undefined || bar.open === bar.close)
}

const syntheticCache = new WeakMap<Precomputed, Uint32Array>()
/** prefix[i] = number of synthetic bars at indices < i, computed once per stock. */
function syntheticPrefix(p: Precomputed): Uint32Array {
  let s = syntheticCache.get(p)
  if (!s) {
    s = new Uint32Array(p.closes.length + 1)
    for (let i = 0; i < p.closes.length; i++) s[i + 1] = s[i] + Number(isSyntheticBar({ high: p.highs[i], low: p.lows[i], close: p.closes[i], volume: p.vols[i] }))
    syntheticCache.set(p, s)
  }
  return s
}
const syntheticAt = (prefix: Uint32Array, i: number) => prefix[i + 1] - prefix[i] === 1
/** True when any bar in the inclusive index range [a, b] is synthetic. */
const syntheticIn = (prefix: Uint32Array, a: number, b: number) => prefix[b + 1] - prefix[Math.max(0, a)] > 0

/** Every session whose H-session outcome exists, computed once per stock and horizon. */
function allSamples(p: Precomputed, H: number): Sample[] {
  let byH = sampleCache.get(p)
  if (!byH) sampleCache.set(p, (byH = new Map()))
  let all = byH.get(H)
  if (!all) {
    all = []
    const syn = syntheticPrefix(p)
    for (let i = WARMUP; i + H < p.closes.length; i++) {
      // A synthetic bar at i or i+H makes the outcome fake; one anywhere in the 20-session feature
      // window [i-20, i] makes the features (returns, volatility, volume ratio) fake. Skip both.
      if (syntheticIn(syn, i - 20, i) || syntheticAt(syn, i + H)) continue
      const f = features(p, i)
      const x = KEYS.map((k) => f[k])
      if (x.some((v) => !Number.isFinite(v))) continue
      all.push({ i, x, y: p.closes[i + H] / p.closes[i] - 1 })
    }
    byH.set(H, all)
  }
  return all
}

/** Training set for a forecast at `upTo`: only sessions whose outcome was known by then. */
function samples(p: Precomputed, H: number, upTo: number): Sample[] {
  return allSamples(p, H).filter((s) => s.i + H <= upTo)
}

export function standardiser(rows: number[][]) {
  const k = rows[0]?.length ?? 0
  const mu = new Array(k).fill(0)
  const sd = new Array(k).fill(0)
  for (const r of rows) r.forEach((v, j) => (mu[j] += v / rows.length))
  for (const r of rows) r.forEach((v, j) => (sd[j] += (v - mu[j]) ** 2 / rows.length))
  for (let j = 0; j < k; j++) sd[j] = Math.sqrt(sd[j]) || 1
  return (x: number[]) => x.map((v, j) => (v - mu[j]) / sd[j])
}

function dist(ys: number[], model: ModelId, n = ys.length): Forecast {
  return { model, median: quantile(ys, 0.5), p10: quantile(ys, 0.1), p90: quantile(ys, 0.9), probUp: ys.filter((y) => y > 0).length / Math.max(1, ys.length), n }
}

/** Solve (A) x = b by Gaussian elimination with partial pivoting. */
function solve(A: number[][], b: number[]) {
  const n = b.length
  const M = A.map((r, i) => [...r, b[i]])
  for (let c = 0; c < n; c++) {
    let piv = c
    for (let r = c + 1; r < n; r++) if (Math.abs(M[r][c]) > Math.abs(M[piv][c])) piv = r
    ;[M[c], M[piv]] = [M[piv], M[c]]
    const d = M[c][c] || 1e-12
    for (let r = 0; r < n; r++) {
      if (r === c) continue
      const f = M[r][c] / d
      for (let k = c; k <= n; k++) M[r][k] -= f * M[c][k]
    }
  }
  return M.map((r, i) => r[n] / (r[i] || 1e-12))
}

export function fitRidge(X: number[][], y: number[], lambda: number) {
  const k = X[0].length + 1
  const A = Array.from({ length: k }, () => new Array(k).fill(0))
  const b = new Array(k).fill(0)
  for (let r = 0; r < X.length; r++) {
    const row = [1, ...X[r]]
    for (let i = 0; i < k; i++) {
      b[i] += row[i] * y[r]
      for (let j = 0; j < k; j++) A[i][j] += row[i] * row[j]
    }
  }
  for (let i = 1; i < k; i++) A[i][i] += lambda
  const w = solve(A, b)
  return (x: number[]) => w[0] + x.reduce((a, v, j) => a + v * w[j + 1], 0)
}

export function fitLogistic(X: number[][], y: number[], iters = 120, lr = 0.5, l2 = 0.01) {
  const k = X[0].length
  const w = new Array(k).fill(0)
  let b0 = 0
  const n = X.length
  for (let it = 0; it < iters; it++) {
    const g = new Array(k).fill(0)
    let gb = 0
    for (let r = 0; r < n; r++) {
      let z = b0
      for (let j = 0; j < k; j++) z += w[j] * X[r][j]
      const e = 1 / (1 + Math.exp(-z)) - y[r]
      gb += e
      for (let j = 0; j < k; j++) g[j] += e * X[r][j]
    }
    b0 -= (lr * gb) / n
    for (let j = 0; j < k; j++) w[j] -= lr * (g[j] / n + l2 * w[j])
  }
  return (x: number[]) => 1 / (1 + Math.exp(-(b0 + x.reduce((a, v, j) => a + v * w[j], 0))))
}

const regimeCache = new WeakMap<Precomputed, number[]>()
function sma200(p: Precomputed) {
  let s = regimeCache.get(p)
  if (!s) regimeCache.set(p, (s = sma(p.closes, 200)))
  return s
}

/** Forecast with `model` for the session at index `t`, using only data known at t. */
export function forecastAt(model: ModelId, p: Precomputed, t: number, H: number): Forecast | null {
  const train = samples(p, H, t)
  if (train.length < 60 || t < WARMUP) return null
  const ys = train.map((s) => s.y)
  const f = features(p, t)
  const x = KEYS.map((k) => f[k])
  if (x.some((v) => !Number.isFinite(v))) return null

  switch (model) {
    case 'base-rate':
      return dist(ys, model)
    case 'knn': {
      const z = standardiser(train.map((s) => s.x))
      const zx = z(x)
      const near = train
        .map((s) => ({ y: s.y, d: z(s.x).reduce((a, v, j) => a + (v - zx[j]) ** 2, 0) }))
        .sort((a, b) => a.d - b.d)
        .slice(0, 30)
      return dist(near.map((n) => n.y), model, train.length)
    }
    case 'ridge': {
      const z = standardiser(train.map((s) => s.x))
      const X = train.map((s) => z(s.x))
      const predict = fitRidge(X, ys, Math.max(1, train.length * 0.05))
      const resid = X.map((r, i) => ys[i] - predict(r))
      const m = predict(z(x))
      const sims = resid.map((e) => m + e)
      return { model, median: m, p10: m + quantile(resid, 0.1), p90: m + quantile(resid, 0.9), probUp: sims.filter((v) => v > 0).length / sims.length, n: train.length }
    }
    case 'logistic': {
      const z = standardiser(train.map((s) => s.x))
      const prob = fitLogistic(train.map((s) => z(s.x)), ys.map((y) => (y > 0 ? 1 : 0)))(z(x))
      const base = dist(ys, model)
      return { ...base, median: null, probUp: prob }
    }
    case 'regime': {
      const s200 = sma200(p)
      const vols = train.map((s) => s.x[KEYS.indexOf('vol20')])
      const lo = quantile(vols, 1 / 3)
      const hi = quantile(vols, 2 / 3)
      const reg = (i: number, vol: number) => `${p.closes[i] > s200[i] ? 'up' : 'down'}|${vol < lo ? 'L' : vol > hi ? 'H' : 'M'}`
      if (!Number.isFinite(s200[t])) return dist(ys, model)
      const mine = reg(t, x[KEYS.indexOf('vol20')])
      const same = train.filter((s) => Number.isFinite(s200[s.i]) && reg(s.i, s.x[KEYS.indexOf('vol20')]) === mine).map((s) => s.y)
      return same.length >= 30 ? dist(same, model, same.length) : dist(ys, model)
    }
    case 'monte-carlo': {
      const from = Math.max(1, t - 251)
      const rets: number[] = []
      for (let i = from; i <= t; i++) rets.push(p.closes[i] / p.closes[i - 1])
      const rng = mulberry32(t * 7919 + H)
      const out: number[] = []
      for (let s = 0; s < 2000; s++) {
        let v = 1
        let left = H
        while (left > 0) {
          const start = Math.floor(rng() * Math.max(1, rets.length - 5))
          for (let j = 0; j < 5 && left > 0; j++, left--) v *= rets[start + j] ?? 1
        }
        out.push(v - 1)
      }
      return dist(out, model, rets.length)
    }
    case 'ensemble': {
      const parts = (['knn', 'ridge', 'regime', 'monte-carlo'] as ModelId[]).map((m) => forecastAt(m, p, t, H)).filter((x): x is Forecast => !!x)
      if (!parts.length) return null
      const avg = (k: 'p10' | 'p90' | 'probUp') => parts.reduce((a, f) => a + f[k], 0) / parts.length
      const meds = parts.map((f) => f.median).filter((m): m is number => m !== null)
      return { model, median: meds.reduce((a, b) => a + b, 0) / meds.length, p10: avg('p10'), p90: avg('p90'), probUp: avg('probUp'), n: train.length }
    }
  }
}

export function forecast(model: ModelId, symbol: string, benchmark: string, t: number, H: number) {
  return forecastAt(model, precompute(symbol, benchmark), t, H)
}

export interface ConePoint {
  /** Sessions ahead of the anchor (0 = the anchor itself) */
  h: number
  /** Expected session date (YYYY-MM-DD); future dates skip weekends and loaded holidays */
  date: string
  mid: number
  lo: number
  hi: number
}

export interface ForecastCone {
  model: ModelId
  H: number
  anchorDate: string
  anchorPrice: number
  points: ConePoint[]
  final: Forecast
  evaluation: Evaluation | null
}

/** The next `n` trading days after `date`. */
function futureSessions(date: string, n: number) {
  const out: string[] = []
  let d = date
  for (let i = 0; i < n; i++) out.push((d = nextTradingDay(addDays(d, 1))))
  return out
}

/**
 * Forecast cone for the next H sessions from the latest session: the model's median path and its
 * 10–90% range at up to six points along the way, plus the model's walk-forward score at horizon H.
 * Uses only data known at the anchor, like every other forecast here.
 */
export function forecastCone(symbol: string, benchmark: string, H: number, model: ModelId = 'ensemble'): ForecastCone | null {
  const p = precompute(symbol, benchmark)
  const daily = getDaily(symbol)
  const t = p.closes.length - 1
  if (t < WARMUP || !daily.length) return null
  const anchorPrice = p.closes[t]
  const anchorDate = String(daily[t].time)
  const steps = H <= 6 ? Array.from({ length: H }, (_, i) => i + 1) : [...new Set(Array.from({ length: 6 }, (_, i) => Math.round((H * (i + 1)) / 6)))]
  const dates = futureSessions(anchorDate, H)
  const points: ConePoint[] = [{ h: 0, date: anchorDate, mid: anchorPrice, lo: anchorPrice, hi: anchorPrice }]
  let final: Forecast | null = null
  for (const h of steps) {
    const f = forecastAt(model, p, t, h)
    if (!f) continue
    const mid = f.median ?? quantile([f.p10, f.p90], 0.5)
    points.push({ h, date: dates[h - 1], mid: anchorPrice * (1 + mid), lo: anchorPrice * (1 + f.p10), hi: anchorPrice * (1 + f.p90) })
    if (h === H) final = f
  }
  if (!final) return null
  return { model, H, anchorDate, anchorPrice, points, final, evaluation: evaluate(model, symbol, benchmark, t, H) }
}

/**
 * Walk-forward test: at `tests` past dates (every `step` sessions, all with outcomes known
 * before `t`), re-train on data available then, predict H sessions ahead, and score.
 */
export function evaluate(model: ModelId, symbol: string, benchmark: string, t: number, H: number, tests = 40, step = 10): Evaluation | null {
  const p = precompute(symbol, benchmark)
  const syn = syntheticPrefix(p)
  let n = 0, hits = 0, baseHits = 0, ae = 0, baseAe = 0, cover = 0, brier = 0, baseBrier = 0
  let aeCount = 0
  for (let k = 0; k < tests; k++) {
    const at = t - H - k * step
    if (at < WARMUP + 120) break
    // No real session at the forecast date or at the outcome date: nothing to score, and not counted.
    if (syntheticAt(syn, at) || syntheticAt(syn, at + H)) continue
    const fc = forecastAt(model, p, at, H)
    const base = forecastAt('base-rate', p, at, H)
    if (!fc || !base) continue
    const actual = p.closes[at + H] / p.closes[at] - 1
    const up = actual > 0 ? 1 : 0
    n++
    const dir = fc.median !== null ? fc.median > 0 : fc.probUp > 0.5
    hits += Number(dir === (actual > 0))
    baseHits += Number((base.median ?? 0) > 0 === actual > 0)
    if (fc.median !== null) {
      ae += Math.abs(fc.median - actual)
      aeCount++
    }
    baseAe += Math.abs((base.median ?? 0) - actual)
    cover += Number(actual >= fc.p10 && actual <= fc.p90)
    brier += (fc.probUp - up) ** 2
    baseBrier += (base.probUp - up) ** 2
  }
  if (!n) return null
  return { tests: n, hitRate: hits / n, baseHitRate: baseHits / n, mae: aeCount ? ae / aeCount : null, baseMae: baseAe / n, coverage: cover / n, brier: brier / n, baseBrier: baseBrier / n }
}
