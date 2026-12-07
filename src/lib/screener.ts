import { STOCKS } from '@/data/stocks'
import { getDaily, getQuote, tradingDayList } from '@/data/provider'
import { rollingVol, rsi, sma } from './indicators'

export interface ScreenRow {
  symbol: string
  name: string
  sector: string
  last: number
  ret1d: number
  ret1m: number
  ret3m: number
  ret1y: number
  rsi: number
  distSma50: number
  volRatio: number
  vol20: number
  fromHigh52: number
  marketCapCr: number | null
}

let cache: { key: string; rows: ScreenRow[] } | null = null

/** Technical snapshot of the universe as of the last session. */
export function screenRows(): ScreenRow[] {
  const days = tradingDayList()
  const key = `${STOCKS.length}|${days[days.length - 1]}|${getQuote(STOCKS[0]?.symbol ?? '').last}`
  if (cache && cache.key === key) return cache.rows
  const rows = STOCKS.filter((s) => getDaily(s.symbol).length > 252).map((s) => {
    const d = getDaily(s.symbol)
    const c = d.map((x) => x.close)
    const i = c.length - 1
    const q = getQuote(s.symbol)
    const vAvg = (a: number, b: number) => d.slice(a, b).reduce((acc, x) => acc + x.volume, 0) / (b - a)
    return {
      symbol: s.symbol,
      name: s.name,
      sector: s.sector,
      last: q.last,
      ret1d: q.changePct,
      ret1m: c[i] / c[i - 21] - 1,
      ret3m: c[i] / c[i - 63] - 1,
      ret1y: c[i] / c[i - 252] - 1,
      rsi: rsi(c, 14)[i],
      distSma50: c[i] / sma(c, 50)[i] - 1,
      volRatio: vAvg(i - 4, i + 1) / vAvg(i - 49, i + 1),
      vol20: rollingVol(c, i, 20),
      fromHigh52: q.last / q.high52 - 1,
      marketCapCr: s.marketCapCr,
    }
  })
  cache = { key, rows }
  return rows
}
