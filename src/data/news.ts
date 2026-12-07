// News feed loaded from the backend (GET /api/v1/market/bootstrap, then incremental
// updates from /market/latest). Headlines are real, from Google News RSS; category and
// sentiment are assigned by transparent keyword rules on the server (tagger = 'rules').

import type { NewsCategory, NewsItem } from '@/types'

export const NEWS_FEED_CONNECTED = true
export const NEWS_FEED_NOTE =
  'Headlines come from Google News and link to the publisher. Category and sentiment are assigned automatically by keyword rules and can be wrong — read the article before acting.'

export const NEWS_CATEGORIES: NewsCategory[] = [
  'Quarterly earnings',
  'Revenue & profit',
  'Company announcement',
  'Market update',
  'Management change',
  'Mergers & acquisitions',
  'Product / business launch',
  'Regulatory',
  'Government policy',
  'Sector development',
  'Global markets',
  'Institutional investment',
]

let items: NewsItem[] = []
let maxId = 0

const numericId = (n: NewsItem) => Number(n.id.replace(/\D/g, '')) || 0

/** Replace (initial load) or merge (incremental) news items. */
export function setNews(list: NewsItem[], merge = false) {
  const byId = new Map<string, NewsItem>(merge ? items.map((n) => [n.id, n]) : [])
  for (const n of list) byId.set(n.id, n)
  items = [...byId.values()].sort((a, b) => (a.publishedAt < b.publishedAt ? 1 : -1))
  maxId = items.reduce((m, n) => Math.max(m, numericId(n)), 0)
}

export const latestNewsId = () => maxId

/** All news, newest first. */
export function allNews(): NewsItem[] {
  return items
}

/** Company items mentioning the stock and (optionally) market-wide items. */
export function newsForSymbol(symbol: string, includeMarket = true): NewsItem[] {
  return items.filter((n) => n.symbols.includes(symbol) || (includeMarket && n.symbols.length === 0))
}

/** News in [from, to] by session date. */
export function newsBetween(symbol: string, from: string, to: string) {
  return newsForSymbol(symbol).filter((n) => n.sessionDate >= from && n.sessionDate <= to)
}

export interface UpcomingEvent {
  symbol: string
  name: string
  date: string
  type: string
}

/** Scheduled corporate events need a licensed corporate-actions feed; none is connected. */
export function upcomingEvents(): UpcomingEvent[] {
  return []
}
