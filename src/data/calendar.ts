// Session calendar for the current market (NSE/BSE or NYSE/Nasdaq). Sessions come from
// the exchange data the backend serves; holidays from the backend's holiday table.

import { marketInfo } from '@/lib/market'

/** First and last session in the loaded dataset (set at sign-in). */
export let DATASET_START = ''
export let DATASET_END = ''

let sessions: string[] = []
let sessionSet = new Set<string>()
const holidays = new Map<string, string>()

export function setCalendar(days: string[], holidayList: { date: string; name: string }[]) {
  sessions = days
  sessionSet = new Set(days)
  DATASET_START = days[0] ?? ''
  DATASET_END = days[days.length - 1] ?? ''
  holidays.clear()
  for (const h of holidayList) holidays.set(h.date, h.name)
}

export function holidayName(date: string): string | null {
  return holidays.get(date) ?? null
}

export function isTradingDay(date: string) {
  if (sessionSet.has(date)) return true // includes special sessions (e.g. Muhurat trading)
  const dow = new Date(date + 'T00:00:00Z').getUTCDay()
  return dow !== 0 && dow !== 6 && !holidayName(date)
}

export function addDays(date: string, n: number) {
  const d = new Date(date + 'T00:00:00Z')
  d.setUTCDate(d.getUTCDate() + n)
  return d.toISOString().slice(0, 10)
}

export function daysBetween(a: string, b: string) {
  return Math.round((Date.parse(b + 'T00:00:00Z') - Date.parse(a + 'T00:00:00Z')) / 86400000)
}

/** Sessions contained in the loaded dataset. */
export function tradingDays(): string[] {
  return sessions
}

/** First trading day on or after `date` (may fall beyond the dataset). */
export function nextTradingDay(date: string) {
  let d = date
  for (let i = 0; i < 30 && !isTradingDay(d); i++) d = addDays(d, 1)
  return d
}

export interface MarketSession {
  state: 'OPEN' | 'PRE_OPEN' | 'CLOSED'
  label: string
  detail: string
}

const toMin = (hhmm: string) => Number(hhmm.slice(0, 2)) * 60 + Number(hhmm.slice(3, 5))

/** Regular-session state of the current market from the real clock in the exchange's timezone. */
export function marketSession(now = new Date()): MarketSession {
  const m = marketInfo()
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: m.timezone, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
  }).formatToParts(now)
  const get = (t: string) => parts.find((p) => p.type === t)?.value ?? '00'
  const date = `${get('year')}-${get('month')}-${get('day')}`
  const mins = (Number(get('hour')) % 24) * 60 + Number(get('minute'))
  const dow = new Date(date + 'T00:00:00Z').getUTCDay()
  const holiday = holidayName(date)
  if (dow === 0 || dow === 6 || holiday) {
    return { state: 'CLOSED', label: 'Market closed', detail: holiday ? `Holiday: ${holiday}` : 'Weekend' }
  }
  const hours = `${m.open}–${m.close} ${m.tzLabel}`
  if (mins >= toMin(m.preOpen) && mins < toMin(m.open)) return { state: 'PRE_OPEN', label: m.code === 'IN' ? 'Pre-open' : 'Pre-market', detail: `Opens ${m.open} ${m.tzLabel}` }
  if (mins >= toMin(m.open) && mins < toMin(m.close)) return { state: 'OPEN', label: 'Market open', detail: hours }
  return { state: 'CLOSED', label: 'Market closed', detail: `Regular session ${hours}` }
}
