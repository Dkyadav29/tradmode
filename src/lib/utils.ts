import { clsx, type ClassValue } from 'clsx'
import { twMerge } from 'tailwind-merge'
import { marketInfo } from './market'

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

// Formatters follow the current market (₹ with Indian digit grouping, or $ with US grouping).
const fmtCache = new Map<string, Intl.NumberFormat>()
function nf(kind: 'money' | 'money0' | 'num2' | 'int') {
  const m = marketInfo()
  const key = `${m.code}:${kind}`
  let f = fmtCache.get(key)
  if (!f) {
    f =
      kind === 'money' ? new Intl.NumberFormat(m.locale, { style: 'currency', currency: m.currency, maximumFractionDigits: 2, minimumFractionDigits: 2 })
      : kind === 'money0' ? new Intl.NumberFormat(m.locale, { style: 'currency', currency: m.currency, maximumFractionDigits: 0 })
      : kind === 'num2' ? new Intl.NumberFormat(m.locale, { maximumFractionDigits: 2, minimumFractionDigits: 2 })
      : new Intl.NumberFormat(m.locale, { maximumFractionDigits: 0 })
    fmtCache.set(key, f)
  }
  return f
}

/** Money in the current market's currency (name kept for compatibility). */
export const fmtINR = (v: number, whole = false) => (Number.isFinite(v) ? nf(whole ? 'money0' : 'money').format(v) : '—')
export const fmtMoney = fmtINR
export const fmtNum = (v: number) => (Number.isFinite(v) ? nf('num2').format(v) : '—')
export const fmtInt = (v: number) => (Number.isFinite(v) ? nf('int').format(v) : '—')

export function fmtPct(v: number | null | undefined, digits = 2, signed = true) {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—'
  const s = (v * 100).toFixed(digits)
  return `${signed && v > 0 ? '+' : ''}${s}%`
}

export function fmtSigned(v: number) {
  if (!Number.isFinite(v)) return '—'
  return `${v > 0 ? '+' : ''}${nf('num2').format(v)}`
}

/** Compact notation: Indian (K / L / Cr / L Cr) or US (K / M / B / T), by current market. */
export function fmtCompact(v: number) {
  const a = Math.abs(v)
  if (marketInfo().code === 'US') {
    if (a >= 1e12) return `${(v / 1e12).toFixed(2)}T`
    if (a >= 1e9) return `${(v / 1e9).toFixed(2)}B`
    if (a >= 1e6) return `${(v / 1e6).toFixed(2)}M`
    if (a >= 1e3) return `${(v / 1e3).toFixed(1)}K`
    return v.toFixed(0)
  }
  if (a >= 1e12) return `${(v / 1e12).toFixed(2)} L Cr`
  if (a >= 1e7) return `${(v / 1e7).toFixed(2)} Cr`
  if (a >= 1e5) return `${(v / 1e5).toFixed(2)} L`
  if (a >= 1e3) return `${(v / 1e3).toFixed(1)} K`
  return v.toFixed(0)
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

/** Formats `YYYY-MM-DD` without going through the local timezone. */
export function fmtDate(d: string) {
  const [y, m, day] = d.slice(0, 10).split('-').map(Number)
  return `${String(day).padStart(2, '0')} ${MONTHS[m - 1]} ${y}`
}

/** Formats an ISO timestamp in the current market's exchange timezone (IST or ET) regardless of the viewer's timezone. */
export function fmtDateTimeIST(iso: string) {
  const m = marketInfo()
  return (
    new Intl.DateTimeFormat('en-IN', {
      timeZone: m.timezone, day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false,
    }).format(new Date(iso)) + ` ${m.tzLabel}`
  )
}
export const fmtDateTimeMarket = fmtDateTimeIST

export const toneClass = (v: number) => (v > 0 ? 'text-up' : v < 0 ? 'text-down' : 'text-muted-foreground')

export const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v))

export function uid(prefix = 'id') {
  return `${prefix}_${Date.now().toString(36)}${Math.random().toString(36).slice(2, 7)}`
}

export function median(xs: number[]) {
  if (!xs.length) return NaN
  const s = [...xs].sort((a, b) => a - b)
  const m = Math.floor(s.length / 2)
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2
}

export const mean = (xs: number[]) => (xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : NaN)

export function stdev(xs: number[]) {
  if (xs.length < 2) return NaN
  const m = mean(xs)
  return Math.sqrt(xs.reduce((a, b) => a + (b - m) ** 2, 0) / (xs.length - 1))
}

export function quantile(xs: number[], q: number) {
  if (!xs.length) return NaN
  const s = [...xs].sort((a, b) => a - b)
  const pos = (s.length - 1) * q
  const lo = Math.floor(pos)
  const hi = Math.ceil(pos)
  return s[lo] + (s[hi] - s[lo]) * (pos - lo)
}

export function correlation(a: number[], b: number[]) {
  const n = Math.min(a.length, b.length)
  if (n < 3) return NaN
  const ma = mean(a.slice(0, n))
  const mb = mean(b.slice(0, n))
  let num = 0
  let da = 0
  let db = 0
  for (let i = 0; i < n; i++) {
    num += (a[i] - ma) * (b[i] - mb)
    da += (a[i] - ma) ** 2
    db += (b[i] - mb) ** 2
  }
  return da && db ? num / Math.sqrt(da * db) : NaN
}
