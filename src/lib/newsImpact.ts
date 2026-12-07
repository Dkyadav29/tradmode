// Measures price behaviour around a news item. This reports co-occurrence only:
// a large move on the same session is evidence of timing, not of cause.

import type { NewsItem } from '@/types'
import { benchmarkSymbol, getDaily, sessionIndex } from '@/data/provider'
import { stdev } from './utils'
import { logReturns } from './indicators'

export interface MeasuredMove {
  symbol: string
  sessionDate: string
  dayReturn: number
  next3Return: number | null
  /** Session move divided by the stock's trailing 60-session daily std dev */
  zScore: number
  label: 'Unusual move' | 'Elevated move' | 'Ordinary move'
}

export function measuredMove(item: NewsItem, symbol?: string): MeasuredMove | null {
  const sym = symbol ?? item.symbols[0] ?? benchmarkSymbol()
  const i = sessionIndex(item.sessionDate)
  const d = getDaily(sym)
  if (i < 61 || !d.length) return null
  const dayReturn = d[i].close / d[i - 1].close - 1
  const next3Return = i + 3 < d.length ? d[i + 3].close / d[i].close - 1 : null
  const sd = stdev(logReturns(d.slice(i - 61, i).map((c) => c.close)))
  const zScore = sd ? dayReturn / sd : 0
  const a = Math.abs(zScore)
  return { symbol: sym, sessionDate: item.sessionDate, dayReturn, next3Return, zScore, label: a >= 2.5 ? 'Unusual move' : a >= 1.5 ? 'Elevated move' : 'Ordinary move' }
}
