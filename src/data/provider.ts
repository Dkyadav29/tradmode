// Market data access layer. UI code talks only to this module. Data is exchange
// history served by the TrdoMode backend (GET /api/v1/market/bootstrap) and held in
// memory; vendor keys stay on the server.

import type { Candle, DataSourceKind, Interval, Timeframe, TradingStatus } from '@/types'
import { getStock, INDICES, STOCKS } from './stocks'
import { marketInfo } from '@/lib/market'

export const DATA_SOURCE: { kind: DataSourceKind; label: string; asOf: string; note: string; provider: string } = {
  kind: 'cached',
  label: 'Exchange data',
  asOf: '',
  note: '',
  provider: '',
}

interface MarketDataset {
  days: string[]
  daily: Record<string, Candle[]>
  intraday: Record<string, Candle[]>
  intradaySessions: string[]
  benchmark: string | null
}

let dataset: MarketDataset = { days: [], daily: {}, intraday: {}, intradaySessions: [], benchmark: null }
const idxCache = new Map<string, number>()
const quoteCache = new Map<string, Quote>()

export function setMarketDataset(ds: MarketDataset, source: Partial<typeof DATA_SOURCE>) {
  dataset = ds
  Object.assign(DATA_SOURCE, source)
  if (Date.now() - lastTickAt < 15_000) DATA_SOURCE.kind = 'live' // ticks still arriving
  idxCache.clear()
  quoteCache.clear()
}

export interface MarketTail {
  /** Last sessions (usually 2) with each symbol's [o, h, l, c, v] for those sessions */
  days: string[]
  daily: Record<string, [number, number, number, number, number][]>
  intradaySessions: string[]
  /** 1-minute bars [t, o, h, l, c, v] of the latest intraday session */
  intraday: Record<string, [number, number, number, number, number, number][]>
}

/** Merge an incremental update (GET /market/latest) into the loaded dataset. Returns true if a new session started. */
export function applyMarketTail(tail: MarketTail, source: Partial<typeof DATA_SOURCE>): boolean {
  const days = dataset.days.slice()
  const daily: Record<string, Candle[]> = {}
  for (const [sym, bars] of Object.entries(dataset.daily)) daily[sym] = bars.slice()
  let newSession = false
  tail.days.forEach((d, k) => {
    let i = days.indexOf(d)
    if (i < 0) {
      if (days.length && d < days[days.length - 1]) return // older than our window end but unknown: ignore
      days.push(d)
      i = days.length - 1
      newSession = true
      // Every series must have a bar for every session; carry forward until the update provides one.
      for (const bars of Object.values(daily)) {
        const prev = bars[bars.length - 1]
        if (prev && bars.length < days.length) bars.push({ time: d, open: prev.close, high: prev.close, low: prev.close, close: prev.close, volume: 0 })
      }
    }
    for (const [sym, rows] of Object.entries(tail.daily)) {
      const r = rows[k]
      if (!r || !daily[sym]) continue
      daily[sym][i] = { time: d, open: r[0], high: r[1], low: r[2], close: r[3], volume: r[4] }
    }
  })

  const intraday: Record<string, Candle[]> = { ...dataset.intraday }
  const keep = new Set(tail.intradaySessions.map((s) => Math.floor(Date.parse(s + 'T00:00:00Z') / 86400000)))
  const latest = tail.intradaySessions[tail.intradaySessions.length - 1]
  const latestDay = latest ? Math.floor(Date.parse(latest + 'T00:00:00Z') / 86400000) : -1
  for (const [sym, rows] of Object.entries(tail.intraday)) {
    const old = (intraday[sym] ?? []).filter((b) => {
      const day = Math.floor((b.time as number) / 86400)
      return keep.has(day) && day !== latestDay
    })
    intraday[sym] = [...old, ...rows.map((r) => ({ time: r[0], open: r[1], high: r[2], low: r[3], close: r[4], volume: r[5] }))]
  }

  setMarketDataset({ days, daily, intraday, intradaySessions: tail.intradaySessions, benchmark: dataset.benchmark }, source)
  return newSession
}

/** A live trade tick from GET /api/v1/stream: symbol, price, epoch ms, change, change %, day volume. */
export interface LiveTick {
  s: string
  p: number
  t: number
  c: number | null
  cp: number | null
  v: number | null
}

const wallFmt = new Map<string, Intl.DateTimeFormat>()
/** Exchange wall-clock seconds encoded as UTC (the intraday bar time format) and the session date. */
function wallClock(ms: number) {
  const tz = marketInfo().timezone
  let f = wallFmt.get(tz)
  if (!f) wallFmt.set(tz, (f = new Intl.DateTimeFormat('en-CA', { timeZone: tz, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false })))
  const p = Object.fromEntries(f.formatToParts(new Date(ms)).map((x) => [x.type, x.value]))
  const date = `${p.year}-${p.month}-${p.day}`
  const secs = Date.UTC(Number(p.year), Number(p.month) - 1, Number(p.day), Number(p.hour) % 24, Number(p.minute), Number(p.second)) / 1000
  return { date, secs, minutes: (Number(p.hour) % 24) * 60 + Number(p.minute) }
}

const lastDayVolume = new Map<string, number>()
let lastTickAt = 0
const toMin = (hhmm: string) => Number(hhmm.slice(0, 2)) * 60 + Number(hhmm.slice(3, 5))

/**
 * Apply live ticks to the loaded data: the current session's daily bar and the current
 * 1-minute bar move with every trade. Returns how many ticks changed something.
 */
export function applyTicks(ticks: LiveTick[]): number {
  const m = marketInfo()
  let applied = 0
  let newest = 0
  for (const k of ticks) {
    const daily = dataset.daily[k.s]
    if (!daily?.length || !Number.isFinite(k.p) || k.p <= 0) continue
    const w = wallClock(k.t)
    if (w.minutes < toMin(m.open) || w.minutes >= toMin(m.close)) continue // regular session only
    const last = daily[daily.length - 1]
    if (last.time === w.date) {
      daily[daily.length - 1] = { ...last, close: k.p, high: Math.max(last.high, k.p), low: Math.min(last.low, k.p), volume: k.v ?? last.volume }
    }
    const prevVol = lastDayVolume.get(k.s)
    const dv = k.v !== null && prevVol !== undefined && k.v >= prevVol ? k.v - prevVol : 0
    if (k.v !== null) lastDayVolume.set(k.s, k.v)
    const bars = (dataset.intraday[k.s] ??= [])
    const minute = w.secs - (w.secs % 60)
    const lb = bars[bars.length - 1]
    if (lb && lb.time === minute) bars[bars.length - 1] = { ...lb, close: k.p, high: Math.max(lb.high, k.p), low: Math.min(lb.low, k.p), volume: lb.volume + dv }
    else if (!lb || (lb.time as number) < minute) bars.push({ time: minute, open: k.p, high: k.p, low: k.p, close: k.p, volume: dv })
    newest = Math.max(newest, k.t)
    applied++
  }
  if (applied) {
    lastTickAt = Date.now()
    quoteCache.clear()
    DATA_SOURCE.kind = 'live'
    DATA_SOURCE.asOf = new Date(newest).toISOString()
  }
  return applied
}

export interface Quote {
  symbol: string
  last: number
  prevClose: number
  change: number
  changePct: number
  open: number
  high: number
  low: number
  volume: number
  asOf: string
  sourceKind: DataSourceKind
  status: TradingStatus
  high52: number
  low52: number
}

/**
 * Add one stock's daily bars (loaded on demand) to the dataset. The server aligned them to its
 * session calendar; re-align to ours by date so every series keeps one bar per session.
 */
export function addDailySeries(symbol: string, serverDays: string[], rows: [number, number, number, number, number][]) {
  const byDate = new Map<string, [number, number, number, number, number]>()
  serverDays.forEach((d, i) => rows[i] && byDate.set(d, rows[i]))
  const out: Candle[] = []
  let prev: Candle | null = null
  const first = rows[0]
  for (const d of dataset.days) {
    const r = byDate.get(d)
    const bar: Candle = r
      ? { time: d, open: r[0], high: r[1], low: r[2], close: r[3], volume: r[4] }
      : prev
        ? { time: d, open: prev.close, high: prev.close, low: prev.close, close: prev.close, volume: 0 }
        : { time: d, open: first[0], high: first[1], low: first[2], close: first[3], volume: 0 }
    out.push(bar)
    prev = bar
  }
  dataset.daily[symbol] = out
  quoteCache.delete(symbol)
}

/** Replace one stock's 1-minute bars (loaded on demand for stocks outside the app dataset). Rows: [t, o, h, l, c, v]. */
export function setIntraday1m(symbol: string, rows: [number, number, number, number, number, number][]) {
  dataset.intraday[symbol] = rows.map(([t, o, h, l, c, v]) => ({ time: t, open: o, high: h, low: l, close: c, volume: v }))
  quoteCache.delete(symbol)
}

export const getDaily =(symbol: string): Candle[] => dataset.daily[symbol] ?? []
export const getIntraday1m = (symbol: string): Candle[] => dataset.intraday[symbol] ?? []
export const tradingDayList = () => dataset.days
export const benchmarkSymbol = () => dataset.benchmark ?? marketInfo().benchmark

/** Index of `date` in the shared session calendar, or -1 when not a session. */
export function sessionIndex(date: string) {
  if (!idxCache.size) dataset.days.forEach((d, i) => idxCache.set(d, i))
  return idxCache.get(date) ?? -1
}

/** Index of the last session on or before `date`. */
export function sessionIndexOnOrBefore(date: string) {
  const days = dataset.days
  let lo = 0
  let hi = days.length - 1
  let ans = -1
  while (lo <= hi) {
    const mid = (lo + hi) >> 1
    if (days[mid] <= date) {
      ans = mid
      lo = mid + 1
    } else hi = mid - 1
  }
  return ans
}

export function closeOn(symbol: string, date: string) {
  const i = sessionIndexOnOrBefore(date)
  return i >= 0 ? getDaily(symbol)[i]?.close ?? NaN : NaN
}

const EMPTY_QUOTE = (symbol: string): Quote => ({
  symbol, last: NaN, prevClose: NaN, change: 0, changePct: 0, open: NaN, high: NaN, low: NaN, volume: 0,
  asOf: DATA_SOURCE.asOf, sourceKind: DATA_SOURCE.kind, status: 'SUSPENDED', high52: NaN, low52: NaN,
})

export function getQuote(symbol: string): Quote {
  const hit = quoteCache.get(symbol)
  if (hit) return hit
  const d = getDaily(symbol)
  if (d.length < 2) return EMPTY_QUOTE(symbol)
  const last = d[d.length - 1]
  const prev = d[d.length - 2]
  const year = d.slice(-252)
  const q: Quote = {
    symbol,
    last: last.close,
    prevClose: prev.close,
    change: last.close - prev.close,
    changePct: last.close / prev.close - 1,
    open: last.open,
    high: last.high,
    low: last.low,
    volume: last.volume,
    asOf: DATA_SOURCE.asOf,
    sourceKind: DATA_SOURCE.kind,
    status: getStock(symbol)?.status ?? 'ACTIVE',
    high52: Math.max(...year.map((c) => c.high)),
    low52: Math.min(...year.map((c) => c.low)),
  }
  quoteCache.set(symbol, q)
  return q
}

export const allQuotes = () => STOCKS.filter((s) => getDaily(s.symbol).length >= 2).map((s) => getQuote(s.symbol))
export const indexQuotes = () => INDICES.filter((s) => getDaily(s.symbol).length >= 2).map((s) => getQuote(s.symbol))

export const TIMEFRAMES: Timeframe[] =['1D', '5D', '1M', '3M', '6M', '1Y', '5Y', 'MAX']
export const INTERVALS: Interval[] = ['1m', '5m', '15m', '1h', '1d']

const TF_SESSIONS: Record<Timeframe, number> = { '1D': 1, '5D': 5, '1M': 21, '3M': 63, '6M': 126, '1Y': 252, '5Y': 1260, MAX: Infinity }

/** 1-minute bars are kept for the most recent sessions only. */
export function supportedIntervals(tf: Timeframe): Interval[] {
  if (tf === '1D') return ['1m', '5m', '15m', '1h']
  if (tf === '5D') return ['1m', '5m', '15m', '1h', '1d']
  return ['1d']
}

export function defaultInterval(tf: Timeframe): Interval {
  return tf === '1D' ? '5m' : tf === '5D' ? '15m' : '1d'
}

const MINUTES: Record<Exclude<Interval, '1d'>, number> = { '1m': 1, '5m': 5, '15m': 15, '1h': 60 }

function aggregate(bars: Candle[], minutes: number): Candle[] {
  if (minutes === 1) return bars
  const out: Candle[] = []
  for (const b of bars) {
    const t = b.time as number
    const dayStart = t - (t % 86400) + (9 * 60 + 15) * 60
    const bucket = dayStart + Math.floor((t - dayStart) / (minutes * 60)) * minutes * 60
    const last = out[out.length - 1]
    if (last && last.time === bucket) {
      last.high = Math.max(last.high, b.high)
      last.low = Math.min(last.low, b.low)
      last.close = b.close
      last.volume += b.volume
    } else out.push({ time: bucket, open: b.open, high: b.high, low: b.low, close: b.close, volume: b.volume })
  }
  return out
}

export interface CandleResult {
  candles: Candle[]
  interval: Interval
  intraday: boolean
  /** Daily bars preceding the visible range, used to warm up indicators without look-ahead */
  warmup: number
}

export function getCandles(symbol: string, tf: Timeframe, interval: Interval): CandleResult {
  const valid = supportedIntervals(tf).includes(interval) ? interval : defaultInterval(tf)
  const all = getIntraday1m(symbol)
  if (valid !== '1d' && all.length) {
    const lastDay = Math.floor((all[all.length - 1].time as number) / 86400)
    const bars = tf === '1D' ? all.filter((b) => Math.floor((b.time as number) / 86400) === lastDay) : all
    return { candles: aggregate(bars, MINUTES[valid]), interval: valid, intraday: true, warmup: 0 }
  }
  const daily = getDaily(symbol)
  const n = Math.min(daily.length, TF_SESSIONS[tf])
  const warmup = Math.min(60, daily.length - n)
  return { candles: daily.slice(daily.length - n - warmup), interval: '1d', intraday: false, warmup }
}

/** Price at a given IST date/time; uses intraday bars when available, otherwise that session's close. */
export function priceAt(symbol: string, date: string, time?: string): { price: number; basis: string } {
  if (time) {
    const bars = getIntraday1m(symbol)
    const [y, m, d] = date.split('-').map(Number)
    const [hh, mm] = time.split(':').map(Number)
    const t = Date.UTC(y, m - 1, d, hh, mm) / 1000
    const bar = bars.find((b) => b.time === t)
    if (bar) return { price: bar.close, basis: `1-minute bar close at ${time} IST` }
  }
  const i = sessionIndexOnOrBefore(date)
  if (i < 0) return { price: NaN, basis: 'No data' }
  return { price: getDaily(symbol)[i].close, basis: `Session close on ${dataset.days[i]}` }
}

/** Sessions with 1-minute coverage, for UI hints. */
export function intradaySessions() {
  return dataset.intradaySessions
}
