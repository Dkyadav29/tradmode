// Loads the market dataset from the backend, hydrates the synchronous data modules
// (stocks, calendar, provider, news) the rest of the app reads from, and keeps them
// current by polling GET /api/v1/market/latest.

import { api } from '@/api/client'
import type { BootstrapPayload, SourceInfo } from '@/api/types'
import type { Candle, NewsItem, StockMeta } from '@/types'
import { setCalendar, tradingDays } from './calendar'
import { addDailySeries, applyMarketTail, DATA_SOURCE, getDaily, setMarketDataset, type MarketTail } from './provider'
import { latestNewsId, setNews } from './news'
import { addInstrument, getStock, setInstruments, STOCKS } from './stocks'
import { currentMarket, marketInfo, setCurrentMarket, type MarketCode } from '@/lib/market'
import { useAppStore } from '@/store/useAppStore'

export let SOURCE_INFO: SourceInfo | null = null
let datasetVersion = 0
let holidays: { date: string; name: string }[] = []

export class EmptyDatasetError extends Error {}

const sourceFields = (source: SourceInfo, lastDay: string) => ({
  kind: source.kind,
  label: source.label,
  asOf: source.asOf ?? `${lastDay}T15:30:00+05:30`,
  note: source.note,
  provider: source.provider,
})

export async function loadMarketData(market: MarketCode = currentMarket()): Promise<SourceInfo> {
  const payload = await api<BootstrapPayload & { news: NewsItem[] }>(`/market/bootstrap?market=${market}`)
  const { source, dataset } = payload
  if (!dataset.days.length || !dataset.instruments.length) {
    throw new EmptyDatasetError('The server has no market data yet. An administrator needs to run `python manage.py setup_trdomode` on the backend.')
  }
  const days = dataset.days
  const daily: Record<string, Candle[]> = {}
  for (const [sym, rows] of Object.entries(dataset.daily)) {
    daily[sym] = rows.map((r, i) => ({ time: days[i], open: r[0], high: r[1], low: r[2], close: r[3], volume: r[4] }))
  }
  const intraday: Record<string, Candle[]> = {}
  for (const [sym, rows] of Object.entries(dataset.intraday)) {
    intraday[sym] = rows.map((r) => ({ time: r[0], open: r[1], high: r[2], low: r[3], close: r[4], volume: r[5] }))
  }
  holidays = payload.holidays
  setInstruments(dataset.instruments, dataset.indices)
  setCalendar(days, holidays)
  setMarketDataset({ days, daily, intraday, intradaySessions: dataset.intradaySessions, benchmark: dataset.benchmark }, sourceFields(source, days[days.length - 1]))
  setNews(payload.news ?? [])
  datasetVersion = dataset.version
  SOURCE_INFO = source
  setCurrentMarket(market)
  await ensureSymbolInMarket()
  return source
}

/** A stock from the instrument master search (GET /instruments?q=). */
export interface InstrumentHit {
  symbol: string
  name: string
  exchange: string
  sector: string
  status: string
  /** In the app dataset with live prices; otherwise history loads on demand */
  loaded: boolean
}

export const searchInstruments = (q: string, signal?: AbortSignal) =>
  api<InstrumentHit[]>(`/instruments?market=${currentMarket()}&q=${encodeURIComponent(q)}&limit=20`, { signal })

interface SeriesPayload {
  meta: StockMeta
  days: string[]
  daily: [number, number, number, number, number][]
  historyStart: string
}

const pending = new Map<string, Promise<void>>()

/** Make any listed stock usable app-wide: fetch its daily history once and add it to the dataset. */
export function loadStock(symbol: string): Promise<void> {
  if (getStock(symbol) && getDaily(symbol).length) return Promise.resolve()
  let p = pending.get(symbol)
  if (!p) {
    p = api<SeriesPayload>(`/market/series/${encodeURIComponent(symbol)}?market=${currentMarket()}`)
      .then((s) => {
        addDailySeries(s.meta.symbol, s.days, s.daily)
        addInstrument(s.meta)
      })
      .finally(() => pending.delete(symbol))
    pending.set(symbol, p)
  }
  return p
}

/** Keep the selected stock inside the current market's universe after a switch. */
async function ensureSymbolInMarket() {
  const st = useAppStore.getState()
  if (getStock(st.selectedSymbol)) return
  // A stock opened from search earlier (outside the bootstrap universe): load it again.
  if (st.selectedSymbol) {
    try {
      await loadStock(st.selectedSymbol)
      return
    } catch {
      /* not in this market or unavailable: fall back below */
    }
  }
  const fromWatch = st.watchlist.find((s) => getStock(s))
  const next = fromWatch ?? (getStock(marketInfo().defaultSymbol) ? marketInfo().defaultSymbol : STOCKS[0]?.symbol)
  if (next) st.selectSymbol(next)
}

interface LatestPayload {
  version: number
  source: SourceInfo
  tail?: MarketTail
  news: NewsItem[]
}

/** Fetch and merge the latest prices and news. Returns what changed. */
export async function refreshMarketData(): Promise<{ prices: boolean; news: boolean; source: SourceInfo }> {
  const market = currentMarket()
  const p = await api<LatestPayload>(`/market/latest?market=${market}&version=${datasetVersion}&newsSince=${latestNewsId()}`)
  if (market !== currentMarket()) return { prices: false, news: false, source: p.source } // switched meanwhile
  let prices = false
  if (p.tail && p.version !== datasetVersion) {
    const newSession = applyMarketTail(p.tail, sourceFields(p.source, p.tail.days[p.tail.days.length - 1]))
    if (newSession) {
      const days = tradingDays().slice()
      for (const d of p.tail.days) if (!days.includes(d)) days.push(d)
      setCalendar(days, holidays)
    }
    datasetVersion = p.version
    prices = true
  } else {
    const days = tradingDays()
    Object.assign(DATA_SOURCE, sourceFields(p.source, days[days.length - 1]))
  }
  if (p.news.length) setNews(p.news, true)
  SOURCE_INFO = p.source
  return { prices, news: p.news.length > 0, source: p.source }
}
