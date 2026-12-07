import type { IndexMeta, StockMeta } from '@/types'

// Instrument universe, loaded from the backend instrument master at sign-in
// (see ./bootstrap.ts). Arrays are filled in place so existing imports stay valid.
export const STOCKS: StockMeta[] = []
export const INDICES: IndexMeta[] = []
export const SECTORS: string[] = []

const bySymbol = new Map<string, StockMeta>()
const indexBySymbol = new Map<string, IndexMeta>()

export function setInstruments(stocks: StockMeta[], indices: IndexMeta[]) {
  STOCKS.splice(0, STOCKS.length, ...stocks)
  INDICES.splice(0, INDICES.length, ...indices)
  SECTORS.splice(0, SECTORS.length, ...Array.from(new Set(stocks.map((s) => s.sector))))
  bySymbol.clear()
  indexBySymbol.clear()
  for (const s of stocks) bySymbol.set(s.symbol, s)
  for (const s of indices) indexBySymbol.set(s.symbol, s)
}

/** Add (or replace) one stock loaded on demand from search, outside the bootstrap universe. */
export function addInstrument(meta: StockMeta) {
  const i = STOCKS.findIndex((s) => s.symbol === meta.symbol)
  if (i >= 0) STOCKS[i] = meta
  else STOCKS.push(meta)
  if (!SECTORS.includes(meta.sector)) SECTORS.push(meta.sector)
  bySymbol.set(meta.symbol, meta)
}

export const getStock =(symbol: string) => bySymbol.get(symbol)
export const getIndex = (symbol: string) => indexBySymbol.get(symbol)
export const instrumentName = (symbol: string) => bySymbol.get(symbol)?.name ?? indexBySymbol.get(symbol)?.name ?? symbol
