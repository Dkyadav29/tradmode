// Historical analogue analysis ("AI Historical Analysis").
//
// Method: a transparent nearest-neighbour search. For the anchor session we build a
// feature vector from data available at that time only, compare it to every eligible
// earlier session in the lookback window, and report what happened after the closest
// non-overlapping matches. Candidate outcome windows must end on or before the anchor
// session, so no information from after the anchor date enters the result.

import { getDaily, sessionIndexOnOrBefore, tradingDayList } from '@/data/provider'
import { newsBetween } from '@/data/news'
import { getStock } from '@/data/stocks'
import { daysBetween } from '@/data/calendar'
import { macd, rollingVol, rsi, sma } from './indicators'
import { correlation, mean, median, quantile, stdev } from './utils'
import { mulberry32 } from './random'

export type Lookback = '1M' | '3M' | '6M' | '1Y' | '5Y' | 'MAX'
/** Sessions searched before the buy date; MAX = all loaded history */
export const LOOKBACK_SESSIONS: Record<Lookback, number> = { '1M': 21, '3M': 63, '6M': 126, '1Y': 252, '5Y': 1260, MAX: 1_000_000 }
export const FORWARD_HORIZONS = [1, 5, 10, 20, 60] as const

export interface ExitRule {
  mode: 'hold' | 'date' | 'target-stop'
  sellDate?: string
  targetPct?: number
  stopPct?: number
}

export interface AnalysisParams {
  symbol: string
  anchorDate: string
  /** HH:MM; when before the close, features use the previous completed session */
  anchorTime?: string
  entryPrice: number
  qty: number
  holding: number
  lookback: Lookback
  benchmark: string
  exit: ExitRule
  topN: number
  minSimilarity: number
}

export const FEATURE_DEFS = [
  { key: 'ret5', label: '5-session return', fmt: 'pct', w: 1 },
  { key: 'ret20', label: '20-session return', fmt: 'pct', w: 1.4 },
  { key: 'ret60', label: '60-session return', fmt: 'pct', w: 0.8 },
  { key: 'vol20', label: '20-session volatility (ann.)', fmt: 'pct', w: 1 },
  { key: 'volRatio', label: 'Volume 5d / 50d', fmt: 'x', w: 0.6 },
  { key: 'distSma50', label: 'Price vs SMA 50', fmt: 'pct', w: 1 },
  { key: 'sma20over50', label: 'SMA 20 vs SMA 50', fmt: 'pct', w: 0.8 },
  { key: 'rsi', label: 'RSI 14', fmt: 'num', w: 1 },
  { key: 'macdHist', label: 'MACD histogram / price', fmt: 'bp', w: 0.7 },
  { key: 'bench20', label: 'Benchmark 20-session return', fmt: 'pct', w: 0.9 },
] as const

export type FeatureKey = (typeof FEATURE_DEFS)[number]['key']
export type Features = Record<FeatureKey, number>

export const WARMUP = 60
const SHAPE_LEN = 20

export interface Precomputed {
  closes: number[]
  highs: number[]
  lows: number[]
  vols: number[]
  sma20: number[]
  sma50: number[]
  rsi14: number[]
  macdH: number[]
  bench: number[]
}

const pre = new Map<string, Precomputed>()
export function precompute(symbol: string, benchmark: string): Precomputed {
  const d = getDaily(symbol)
  // Keyed by the data itself so live updates and market switches never reuse stale arrays.
  const key = `${symbol}|${benchmark}|${d.length}|${d[d.length - 1]?.close}|${d[d.length - 1]?.time}`
  const hit = pre.get(key)
  if (hit) return hit
  if (pre.size > 200) pre.clear()
  const closes = d.map((c) => c.close)
  const p: Precomputed = {
    closes,
    highs: d.map((c) => c.high),
    lows: d.map((c) => c.low),
    vols: d.map((c) => c.volume),
    sma20: sma(closes, 20),
    sma50: sma(closes, 50),
    rsi14: rsi(closes, 14),
    macdH: macd(closes).hist,
    bench: getDaily(benchmark).map((c) => c.close),
  }
  pre.set(key, p)
  return p
}

export function features(p: Precomputed, i: number): Features {
  const avg = (xs: number[], a: number, b: number) => mean(xs.slice(a, b + 1))
  return {
    ret5: p.closes[i] / p.closes[i - 5] - 1,
    ret20: p.closes[i] / p.closes[i - 20] - 1,
    ret60: p.closes[i] / p.closes[i - 60] - 1,
    vol20: rollingVol(p.closes, i, 20),
    volRatio: avg(p.vols, i - 4, i) / avg(p.vols, i - 49, i),
    distSma50: p.closes[i] / p.sma50[i] - 1,
    sma20over50: p.sma20[i] / p.sma50[i] - 1,
    rsi: p.rsi14[i],
    macdHist: p.macdH[i] / p.closes[i],
    bench20: p.bench[i] / p.bench[i - 20] - 1,
  }
}

const shape = (p: Precomputed, i: number) => p.closes.slice(i - SHAPE_LEN + 1, i + 1)

export interface PathPoint {
  offset: number
  [series: string]: number
}

export interface HistoricalMatch {
  rank: number
  entryIdx: number
  entryDate: string
  windowStart: string
  windowEnd: string
  entryPrice: number
  similarity: number
  shapeCorr: number
  features: Features
  forward: Record<number, number | null>
  holdReturn: number
  exitReason: string
  exitDate: string
  mfe: number
  mae: number
  maxDrawdown: number
  benchReturn: number
  excess: number
  newsIds: string[]
  quality: { score: number; notes: string[] }
  path: number[]
}

export interface OutcomeStats {
  n: number
  median: number
  mean: number
  std: number
  positiveFreq: number
  negativeFreq: number
  best: number
  worst: number
  medianDrawdown: number
  worstDrawdown: number
  medianMfe: number
  medianMae: number
  benchMedian: number
  excessMedian: number
  beatBenchmarkFreq: number
  ciLow: number
  ciHigh: number
  histogram: { bucket: string; from: number; count: number }[]
}

export interface AnalysisResult {
  status: 'ok' | 'insufficient'
  reason?: string
  params: AnalysisParams
  featureIdx: number
  featureDate: string
  holding: number
  anchorFeatures: Features | null
  anchorPath: number[]
  candidates: number
  searchFrom: string
  searchTo: string
  matches: HistoricalMatch[]
  stats: OutcomeStats | null
  /** Observed outcome after the anchor, when the anchor is far enough in the past */
  realized: { ret: number; bench: number; date: string } | null
  warnings: string[]
  overlay: PathPoint[]
}

function holdingSessions(params: AnalysisParams) {
  if (params.exit.mode === 'date' && params.exit.sellDate && params.exit.sellDate > params.anchorDate) {
    // Approximate sessions from calendar days (~252 sessions per 365 days) so dates past the dataset work.
    return Math.max(1, Math.round((daysBetween(params.anchorDate, params.exit.sellDate) * 252) / 365))
  }
  return params.holding
}

function simulateExit(p: Precomputed, c: number, H: number, exit: ExitRule) {
  const entry = p.closes[c]
  if (exit.mode === 'target-stop' && (exit.targetPct || exit.stopPct)) {
    const tgt = exit.targetPct ? entry * (1 + exit.targetPct / 100) : Infinity
    const stp = exit.stopPct ? entry * (1 - exit.stopPct / 100) : -Infinity
    for (let j = c + 1; j <= c + H; j++) {
      // Same-bar touch of both levels: assume the stop filled first (conservative).
      if (p.lows[j] <= stp) return { ret: stp / entry - 1, idx: j, reason: 'Stop-loss' }
      if (p.highs[j] >= tgt) return { ret: tgt / entry - 1, idx: j, reason: 'Target' }
    }
  }
  return { ret: p.closes[c + H] / entry - 1, idx: c + H, reason: `Held ${H} sessions` }
}

export function runAnalysis(params: AnalysisParams): AnalysisResult {
  const days = tradingDayList()
  const p = precompute(params.symbol, params.benchmark)
  const H = holdingSessions(params)
  const warnings: string[] = []

  let anchorIdx = sessionIndexOnOrBefore(params.anchorDate)
  const intraSession = days[anchorIdx] === params.anchorDate && params.anchorTime && params.anchorTime < '15:30'
  if (intraSession) {
    anchorIdx -= 1
    warnings.push(`Entry time ${params.anchorTime} IST is before the close, so features use the last completed session (${days[anchorIdx]}) to avoid look-ahead.`)
  }
  if (days[anchorIdx] !== params.anchorDate && !intraSession) {
    warnings.push(`${params.anchorDate} is not a session in the dataset; using the previous session ${days[anchorIdx]}.`)
  }

  const lb = LOOKBACK_SESSIONS[params.lookback]
  const from = Math.max(WARMUP, anchorIdx - lb)
  const to = anchorIdx - H
  const base: AnalysisResult = {
    status: 'insufficient', params, featureIdx: anchorIdx, featureDate: days[anchorIdx] ?? '', holding: H,
    anchorFeatures: null, anchorPath: [], candidates: 0, searchFrom: days[from] ?? '', searchTo: days[Math.max(from, to)] ?? '',
    matches: [], stats: null, realized: null, warnings, overlay: [],
  }

  if (anchorIdx < WARMUP) return { ...base, reason: `The anchor date needs at least ${WARMUP} prior sessions of history to compute features.` }

  const anchorF = features(p, anchorIdx)
  const anchorShape = shape(p, anchorIdx)
  base.anchorFeatures = anchorF
  base.anchorPath = p.closes.slice(anchorIdx - SHAPE_LEN, anchorIdx + 1).map((c) => (c / p.closes[anchorIdx]) * 100)
  if (anchorIdx + H < days.length) {
    base.realized = { ret: p.closes[anchorIdx + H] / p.closes[anchorIdx] - 1, bench: p.bench[anchorIdx + H] / p.bench[anchorIdx] - 1, date: days[anchorIdx + H] }
  }

  if (to < from) {
    return { ...base, reason: `A ${params.lookback === 'MAX' ? 'full-history' : params.lookback} lookback with a ${H}-session holding period leaves no earlier sessions whose full outcome is known before ${days[anchorIdx]}. Lengthen the comparison period or shorten the holding period.` }
  }

  const cands: { i: number; f: Features; corr: number }[] = []
  for (let i = from; i <= to; i++) cands.push({ i, f: features(p, i), corr: correlation(shape(p, i), anchorShape) })
  base.candidates = cands.length

  const scale: Partial<Record<FeatureKey, number>> = {}
  for (const d of FEATURE_DEFS) {
    const s = stdev(cands.map((c) => c.f[d.key]).filter(Number.isFinite))
    scale[d.key] = Number.isFinite(s) && s > 0 ? s : 1
  }
  const wsum = FEATURE_DEFS.reduce((a, d) => a + d.w, 0)
  const scored = cands
    .map((c) => {
      let d2 = 0
      for (const d of FEATURE_DEFS) d2 += d.w * ((c.f[d.key] - anchorF[d.key]) / scale[d.key]!) ** 2
      const featureDist = Math.sqrt(d2 / wsum)
      const shapeDist = Number.isFinite(c.corr) ? (1 - c.corr) / 2 : 1
      const dist = 0.75 * featureDist + 0.9 * shapeDist
      return { ...c, similarity: 100 * Math.exp(-dist) }
    })
    .sort((a, b) => b.similarity - a.similarity)

  // Greedy non-overlapping selection so one episode can't appear several times.
  const gap = Math.max(5, Math.min(H, 20))
  const chosen: typeof scored = []
  for (const c of scored) {
    if (c.similarity < params.minSimilarity) break
    if (chosen.every((x) => Math.abs(x.i - c.i) >= gap)) chosen.push(c)
    if (chosen.length >= params.topN) break
  }

  const MIN_SAMPLE = 5
  if (chosen.length < MIN_SAMPLE) {
    return {
      ...base,
      reason: `Only ${chosen.length} non-overlapping historical session(s) reached the ${params.minSimilarity}% similarity threshold out of ${cands.length} candidates. At least ${MIN_SAMPLE} are required before outcomes are summarised.`,
    }
  }

  const stock = getStock(params.symbol)
  const matches: HistoricalMatch[] = chosen.map((c, k) => {
    const entry = p.closes[c.i]
    const ex = simulateExit(p, c.i, H, params.exit)
    const forward: Record<number, number | null> = {}
    for (const h of FORWARD_HORIZONS) forward[h] = c.i + h <= anchorIdx ? p.closes[c.i + h] / entry - 1 : null
    let peak = entry
    let mdd = 0
    let hi = -Infinity
    let lo = Infinity
    for (let j = c.i + 1; j <= ex.idx; j++) {
      hi = Math.max(hi, p.highs[j])
      lo = Math.min(lo, p.lows[j])
      peak = Math.max(peak, p.closes[j])
      mdd = Math.min(mdd, p.closes[j] / peak - 1)
    }
    const bench = p.bench[ex.idx] / p.bench[c.i] - 1
    const windowStart = days[c.i - SHAPE_LEN]
    const windowEnd = days[c.i + H]
    const notes: string[] = []
    let score = 100
    const ca = stock?.corporateActions?.filter((a) => a.date >= windowStart && a.date <= windowEnd) ?? []
    for (const a of ca) {
      notes.push(`${a.type} on ${a.date}: ${a.detail}`)
      if (a.type === 'DIVIDEND') score -= 10
    }
    const calGaps = days.slice(c.i - SHAPE_LEN, c.i + H).filter((d, j, arr) => j > 0 && daysBetween(arr[j - 1], d) > 4).length
    if (calGaps) {
      notes.push(`${calGaps} extended market closure(s) in window`)
      score -= 5 * calGaps
    }
    return {
      rank: k + 1,
      entryIdx: c.i,
      entryDate: days[c.i],
      windowStart,
      windowEnd,
      entryPrice: entry,
      similarity: c.similarity,
      shapeCorr: c.corr,
      features: c.f,
      forward,
      holdReturn: ex.ret,
      exitReason: ex.reason,
      exitDate: days[ex.idx],
      mfe: hi / entry - 1,
      mae: lo / entry - 1,
      maxDrawdown: mdd,
      benchReturn: bench,
      excess: ex.ret - bench,
      newsIds: newsBetween(params.symbol, windowStart, windowEnd).map((n) => n.id),
      quality: { score: Math.max(0, score), notes },
      path: p.closes.slice(c.i - SHAPE_LEN, c.i + H + 1).map((v) => (v / entry) * 100),
    }
  })

  const rets = matches.map((m) => m.holdReturn)
  const rng = mulberry32(42)
  const boots: number[] = []
  for (let b = 0; b < 600; b++) boots.push(median(rets.map(() => rets[Math.floor(rng() * rets.length)])))
  const lo = Math.min(...rets)
  const hi = Math.max(...rets)
  const nb = 8
  const width = (hi - lo) / nb || 0.01
  const histogram = Array.from({ length: nb }, (_, b) => ({ bucket: `${((lo + b * width) * 100).toFixed(1)}%`, from: lo + b * width, count: 0 }))
  for (const r of rets) histogram[Math.min(nb - 1, Math.floor((r - lo) / width))].count++

  const stats: OutcomeStats = {
    n: rets.length,
    median: median(rets),
    mean: mean(rets),
    std: stdev(rets),
    positiveFreq: rets.filter((r) => r > 0).length / rets.length,
    negativeFreq: rets.filter((r) => r < 0).length / rets.length,
    best: hi,
    worst: lo,
    medianDrawdown: median(matches.map((m) => m.maxDrawdown)),
    worstDrawdown: Math.min(...matches.map((m) => m.maxDrawdown)),
    medianMfe: median(matches.map((m) => m.mfe)),
    medianMae: median(matches.map((m) => m.mae)),
    benchMedian: median(matches.map((m) => m.benchReturn)),
    excessMedian: median(matches.map((m) => m.excess)),
    beatBenchmarkFreq: matches.filter((m) => m.excess > 0).length / matches.length,
    ciLow: quantile(boots, 0.05),
    ciHigh: quantile(boots, 0.95),
    histogram,
  }

  if (stats.n < 10) warnings.push(`Small sample (n = ${stats.n}). A single episode moves the median materially; treat frequencies as rough.`)
  if (params.lookback === '5Y' || params.lookback === 'MAX') warnings.push('Long lookbacks mix different market regimes; matches from years ago may reflect conditions that no longer apply.')

  const overlay: PathPoint[] = []
  for (let o = -SHAPE_LEN; o <= H; o++) {
    const pt: PathPoint = { offset: o }
    matches.forEach((m) => (pt[`m${m.rank}`] = m.path[o + SHAPE_LEN]))
    if (o >= 0) pt.median = median(matches.map((m) => m.path[o + SHAPE_LEN]))
    if (o <= 0) pt.current = base.anchorPath[o + SHAPE_LEN]
    overlay.push(pt)
  }

  return { ...base, status: 'ok', matches, stats, overlay }
}
