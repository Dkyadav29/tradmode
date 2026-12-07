// Daily picks: run every TrdoMode system on every stock at the latest close, score each model's
// walk-forward accuracy on that stock, and write one JSON for the Excel builder.
// Uses the app's own code (src/lib), so the numbers match what the app shows.
// Usage (bundled with esbuild): node picks.mjs <dataset.json> <out.json>
//
// Honesty notes. Measured across the universe the models call direction right about as often as
// "always up" does, and that is expected: direction accuracy here is a diagnostic, not a product.
// The per-stock "accurate" flag therefore has to survive three corrections before it is shown:
// a shrunk hit rate (small samples), an overlap-adjusted p-value (test windows share sessions) and a
// Benjamini-Hochberg false-discovery control across the universe. The calibrated price ranges are
// the product; rangeQuality records how well each model's 80% range held up in walk-forward tests.
import { existsSync, readFileSync, writeFileSync } from 'node:fs'
import { setMarketDataset } from '../../src/data/provider'
import { setCalendar } from '../../src/data/calendar'
import { evaluate, forecastAt, isSyntheticBar, type ModelId } from '../../src/lib/models'
import { precompute, runAnalysis } from '../../src/lib/analysis'
import { tradeSetup } from '../../src/lib/tradeSetup'

type Row = [number, number, number, number, number]
interface Dataset {
  days: string[]; benchmark: string; app: string[]; research: string[]; daily: Record<string, Row[]>
  meta: Record<string, { name: string; sector: string; group: string }>
  /** Exchange holidays as ISO dates (newer exports); absent in older datasets. */
  holidays?: (string | { date: string; name: string })[]
  quant: unknown
}
type Bar = { time: string; open: number; high: number; low: number; close: number; volume: number }
const [, , inPath, outPath] = process.argv
const data = JSON.parse(readFileSync(inPath, 'utf8')) as Dataset
const bars: Record<string, Bar[]> = {}
for (const [s, rows] of Object.entries(data.daily)) bars[s] = rows.map((r, i) => ({ time: data.days[i], open: r[0], high: r[1], low: r[2], close: r[3], volume: r[4] }))
// setCalendar wants {date, name}; the dataset carries plain ISO dates.
const holidays = (data.holidays ?? []).map((h) => (typeof h === 'string' ? { date: h, name: 'Holiday' } : h))
setCalendar(data.days, holidays)
setMarketDataset({ days: data.days, daily: bars, intraday: {}, intradaySessions: [], benchmark: data.benchmark } as never, {})

const H = 20
const TRACKED = [5, 10, 20]
const MODELS: ModelId[] = ['ensemble', 'knn', 'ridge', 'logistic', 'regime', 'monte-carlo', 'base-rate']
/** Walk-forward design: TESTS past dates, STEP sessions apart. STEP < H means consecutive test windows overlap (here by half). */
const TESTS = 40
const STEP = 10
/** A model is "trusted" on a stock when its past direction calls there clear these bars... */
const MIN_TESTS = 30
const MIN_HIT = 0.6
const MIN_EDGE = 0.05
/** ...after the hit rate is shrunk towards the base rate as if SHRINK_K extra tests had come out at the base rate... */
const SHRINK_K = 40
/** ...and the stock's p-value survives Benjamini-Hochberg across the universe at this false-discovery rate. */
const FDR_Q = 0.10
const T = data.days.length - 1
const BENCH = data.benchmark

/** P(X >= k) for X ~ Binomial(n, p) */
function binomTail(n: number, k: number, p: number) {
  if (k <= 0) return 1
  if (k > n) return 0
  let logC = 0, sum = 0
  for (let i = 0; i <= n; i++) {
    if (i > 0) logC += Math.log((n - i + 1) / i)
    if (i >= k) sum += Math.exp(logC + i * Math.log(p) + (n - i) * Math.log(1 - p))
  }
  return Math.min(1, sum)
}

/** Simple moving average of the last n values ending at index t, or null when there are not enough bars. */
function smaAt(values: number[], t: number, n: number) {
  if (t + 1 < n) return null
  let s = 0
  for (let i = t - n + 1; i <= t; i++) s += values[i]
  return s / n
}

interface ModelRec {
  dir: 'UP' | 'DOWN'; probUp: number; median: number | null; p10: number; p90: number; n: number
  tests: number; hitRate: number | null; baseHitRate: number | null; coverage: number | null; brier: number | null; baseBrier: number | null
  /** (hits + SHRINK_K x baseHitRate) / (tests + SHRINK_K): the measured hit rate pulled towards the base rate. */
  hitRateShrunk: number | null
  /** tests x STEP / H: the number of non-overlapping test windows the tests are worth. */
  nEff: number
  /** Binomial tail at nEff trials (overlap-adjusted). Lower = less likely to be luck. */
  pValue: number
  /** Binomial tail at the raw test count, as if the tests were independent. Too small; kept for comparison. */
  pValueRaw: number
  /** Chance a no-skill model clears the old per-stock rule on this stock by luck (the per-stock term of luck.expected). */
  luckP: number | null
  /** Old rule: tests >= MIN_TESTS, raw hit rate >= MIN_HIT and >= MIN_EDGE above base. */
  trustedRaw: boolean
  /** BH-significant at FDR_Q across the universe. */
  fdrSignificant: boolean
  /** New rule: fdrSignificant and the SHRUNK hit rate clears MIN_HIT and MIN_EDGE. Set after every stock is processed. */
  trusted: boolean
  rangeQuality: { bandWidth: number; coverage: number | null; covOk: number }
  horizons: Record<number, { dir: string; probUp: number; median: number | null; p10: number; p90: number }>
}

const symbols = [...data.app, ...data.research]
const rows: unknown[] = []
const luck: Record<string, { expected: number; found: number; foundRaw: number; up: number; down: number }> =
  Object.fromEntries(MODELS.map((m) => [m, { expected: 0, found: 0, foundRaw: 0, up: 0, down: 0 }]))
/** Per model, every stock with enough tests: its record and overlap-adjusted p-value, for the FDR pass. */
const fdrPool: Record<string, { rec: ModelRec; p: number }[]> = Object.fromEntries(MODELS.map((m) => [m, []]))
const t0 = Date.now()

// Walk-forward accuracy (the slow part: 40 re-trainings per model) hardly moves within a session, so
// intraday re-runs reuse it from the previous run of the same session. PICKS_FULL=1 recomputes everything.
type Ev = { tests: number; hitRate: number; baseHitRate: number; coverage: number; brier: number; baseBrier: number }
const evCache = new Map<string, Ev>()
if (!process.env.PICKS_FULL && existsSync(outPath)) {
  try {
    const prev = JSON.parse(readFileSync(outPath, 'utf8')) as { asOf: string; rows: { symbol: string; models: Record<string, Ev & { hitRate: number | null }> }[] }
    if (prev.asOf === data.days[T]) {
      for (const r of prev.rows) for (const [m, x] of Object.entries(r.models)) if (x.hitRate !== null && x.tests) evCache.set(`${r.symbol}|${m}`, x)
    }
  } catch { /* no usable cache */ }
}
process.stderr.write(evCache.size ? `reusing ${evCache.size} accuracy results from the previous run of ${data.days[T]}\n` : 'computing accuracy from scratch\n')
const evalFor = (m: ModelId, sym: string): Ev | null => evCache.get(`${sym}|${m}`) ?? evaluate(m, sym, BENCH, T, H, TESTS, STEP)

for (const [k, sym] of symbols.entries()) {
  const b = bars[sym]
  const last = b[T], prev = b[T - 1]
  if (!last || !(last.close > 0)) continue
  const p = precompute(sym, BENCH)
  const models: Record<string, ModelRec> = {}
  for (const m of MODELS) {
    const f = forecastAt(m, p, T, H)
    const e = evalFor(m, sym)
    if (!f) continue
    const dir = (f.median !== null ? f.median > 0 : f.probUp > 0.5) ? 'UP' : 'DOWN'
    const hits = e ? Math.round(e.hitRate * e.tests) : 0
    const nullP = e ? Math.min(0.95, Math.max(0.5, e.baseHitRate)) : 0.5
    // pValueRaw treats the TESTS walk-forward tests as independent. They are not: with STEP=10 and H=20
    // each test window shares half its sessions with the next, so successes come in runs and the raw
    // tail is too small. nEff = tests x STEP / H (= tests / 2 here) is the number of non-overlapping
    // windows the tests are worth; pValue is the same binomial tail at that size with the hit rate kept.
    const pValueRaw = e ? binomTail(e.tests, hits, nullP) : 1
    const nEff = e ? (e.tests * STEP) / H : 0
    const pValue = e ? binomTail(Math.round(nEff), Math.round(e.hitRate * nEff), nullP) : 1
    // Shrunk hit rate: the measured rate pulled towards the stock's base rate as if SHRINK_K extra
    // tests had come out at the base rate. With 40 tests and K=40 a measured 65% on a 51% base
    // becomes 58%, which is the honest price of estimating a rate from a small, noisy sample.
    const hitRateShrunk = e ? (hits + SHRINK_K * e.baseHitRate) / (e.tests + SHRINK_K) : null
    const trustedRaw = !!e && e.tests >= MIN_TESTS && e.hitRate >= MIN_HIT && e.hitRate - e.baseHitRate >= MIN_EDGE
    // Range quality at H: how wide the 80% band is and how often the actual outcome fell inside it in
    // the walk-forward tests (target 80%). covOk: 1 within 5 points of 80%, 0.5 when at least 70%, else 0.
    const coverage = typeof e?.coverage === 'number' ? e.coverage : null
    const covOk = coverage === null ? 0 : Math.abs(coverage - 0.8) <= 0.05 ? 1 : coverage >= 0.7 ? 0.5 : 0
    const rangeQuality = { bandWidth: f.p90 - f.p10, coverage, covOk }
    luck[m][dir === 'UP' ? 'up' : 'down']++
    let luckP: number | null = null
    if (e && e.tests >= MIN_TESTS) {
      // chance that a model with no real skill (hit rate = baseline) clears the old bars on this stock by luck
      const need = Math.ceil(Math.max(MIN_HIT, e.baseHitRate + MIN_EDGE) * e.tests - 1e-9)
      luckP = binomTail(e.tests, need, nullP)
      luck[m].expected += luckP
      luck[m].foundRaw += Number(trustedRaw)
    }
    // Forecasts for every tracked horizon (5/10/20 sessions), recorded by the Super Admin AI monitor.
    const horizons: ModelRec['horizons'] = {}
    for (const h of TRACKED) {
      const fh = h === H ? f : forecastAt(m, p, T, h)
      if (fh) horizons[h] = { dir: (fh.median !== null ? fh.median > 0 : fh.probUp > 0.5) ? 'UP' : 'DOWN', probUp: fh.probUp, median: fh.median, p10: fh.p10, p90: fh.p90 }
    }
    const rec: ModelRec = {
      dir, probUp: f.probUp, median: f.median, p10: f.p10, p90: f.p90, n: f.n,
      tests: e?.tests ?? 0, hitRate: e?.hitRate ?? null, baseHitRate: e?.baseHitRate ?? null, coverage,
      brier: e?.brier ?? null, baseBrier: e?.baseBrier ?? null,
      hitRateShrunk, nEff, pValue, pValueRaw, luckP, trustedRaw, fdrSignificant: false, trusted: false, rangeQuality, horizons,
    }
    models[m] = rec
    if (e && e.tests >= MIN_TESTS) fdrPool[m].push({ rec, p: pValue })
  }
  const setup = tradeSetup(b, { equity: 1_000_000, cash: 1_000_000, held: 0 })
  const sim = runAnalysis({ symbol: sym, anchorDate: data.days[T], entryPrice: last.close, qty: 1, holding: H, lookback: 'MAX', benchmark: BENCH, exit: { mode: 'hold' }, topN: 30, minSimilarity: 35 } as never)
  const tv = b.slice(-20).reduce((a, x) => a + x.close * x.volume, 0) / 20
  rows.push({
    symbol: sym, ...(data.meta[sym] ?? { name: sym, sector: '', group: '' }),
    date: last.time, close: last.close, change: prev ? last.close / prev.close - 1 : null, avgTradedValue: tv,
    stale: last.volume === 0,
    models,
    setup: setup && {
      action: setup.action, trend: setup.trend, headline: setup.headline, entry: setup.entry, stopLoss: setup.stopLoss, target: setup.target,
      qty: setup.qty, rsi: setup.rsi, atr: setup.atr, record: setup.record && { trades: setup.record.trades, winRate: setup.record.winRate, avgReturn: setup.record.avgReturn, baseWinRate: setup.record.baseWinRate, baseAvgReturn: setup.record.baseAvgReturn },
    },
    sim: sim.status === 'ok' && sim.stats
      ? { n: sim.stats.n, positiveFreq: sim.stats.positiveFreq, median: sim.stats.median, worst: sim.stats.worst, best: sim.stats.best, beatBench: sim.stats.beatBenchmarkFreq, excessMedian: sim.stats.excessMedian }
      : null,
  })
  if (k % 50 === 0) process.stderr.write(`${k}/${symbols.length} (${((Date.now() - t0) / 1000).toFixed(0)}s)\n`)
}

// Benjamini-Hochberg false-discovery control, per model, over every stock with enough tests. Sort the
// overlap-adjusted p-values ascending; the largest rank k with p_(k) <= (k / n) x FDR_Q, and every
// smaller p-value, is significant. This caps the expected share of false "accurate" flags at FDR_Q,
// where the old per-stock rule flagged about 86 of 408 stocks per model by luck alone. A model with
// no real skill anywhere should end up with few or no flags; that is the honest outcome.
for (const m of MODELS) {
  const pool = fdrPool[m].slice().sort((a, b) => a.p - b.p)
  let kMax = -1
  pool.forEach((x, i) => { if (x.p <= ((i + 1) / pool.length) * FDR_Q) kMax = i })
  pool.forEach((x, i) => {
    x.rec.fdrSignificant = i <= kMax
    x.rec.trusted = x.rec.fdrSignificant && x.rec.hitRateShrunk !== null && x.rec.baseHitRate !== null
      && x.rec.hitRateShrunk >= MIN_HIT && x.rec.hitRateShrunk - x.rec.baseHitRate >= MIN_EDGE
    luck[m].found += Number(x.rec.trusted)
  })
  process.stderr.write(`${m}: accurate flags ${luck[m].foundRaw} (old rule) -> ${luck[m].found} (FDR q=${FDR_Q}), ${luck[m].expected.toFixed(1)} expected by luck under the old rule\n`)
}

// Market gate, from the dataset at T. The Trade Setup rule looks at one stock at a time, so BUY ideas
// are only allowed when the index is above its 200-session average and at least 40% of the universe
// is above its own 50-session average. Stocks with a synthetic bar at T or fewer than 50 real bars
// are left out of the breadth count.
const benchBars = bars[BENCH] ?? []
const benchClose = benchBars[T]?.close ?? null
const benchSma200 = smaAt(benchBars.map((x) => x.close), T, 200)
const benchAboveSma200 = benchClose !== null && benchSma200 !== null && benchClose > benchSma200
let above = 0, counted = 0
for (const sym of symbols) {
  const b = bars[sym]
  const at = b?.[T]
  if (!at || isSyntheticBar(at)) continue
  let real = 0
  for (let i = 0; i <= T; i++) if (!isSyntheticBar(b[i])) real++
  if (real < 50) continue
  const s50 = smaAt(b.map((x) => x.close), T, 50)
  if (s50 === null) continue
  counted++
  if (at.close > s50) above++
}
const breadth = counted ? above / counted : null
const gateOpen = benchAboveSma200 && breadth !== null && breadth >= 0.4
const market = { benchAboveSma200, benchSma200, benchClose, breadth, breadthStocks: counted, gateOpen, rule: 'no BUY when NIFTY < SMA200 or breadth < 40%' }
process.stderr.write(`market gate ${gateOpen ? 'OPEN' : 'CLOSED'}: ${BENCH} ${benchClose} vs SMA200 ${benchSma200?.toFixed(2)}, breadth ${breadth === null ? 'n/a' : (breadth * 100).toFixed(0) + '%'} of ${counted}\n`)

writeFileSync(outPath, JSON.stringify({
  generated: new Date().toISOString(), asOf: data.days[T], window: [data.days[0], data.days[T]], horizon: H,
  rules: { MIN_TESTS, MIN_HIT, MIN_EDGE, FDR_Q, SHRINK_K, TESTS, STEP }, market, luck, quant: data.quant, rows, seconds: (Date.now() - t0) / 1000,
}))
process.stderr.write(`done: ${rows.length} stocks in ${((Date.now() - t0) / 1000).toFixed(0)}s\n`)
