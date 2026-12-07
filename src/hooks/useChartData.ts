import { useEffect, useMemo, useState } from 'react'
import { getCandles, getIntraday1m, setIntraday1m } from '@/data/provider'
import { api } from '@/api/client'
import { useAppStore } from '@/store/useAppStore'
import type { ChartMarker } from '@/components/stock/StockChart'

/** Stocks whose 1-minute bars come from /market/minutes (not the app dataset); refreshed while open. */
const onDemand = new Set<string>()

interface MinutesPayload {
  symbol: string
  bars: [number, number, number, number, number, number][]
  live: boolean
}

/**
 * Loads 1-minute bars for a stock outside the app dataset when an intraday interval is shown.
 * Without them the 1D chart could only show one daily candle.
 */
function useOnDemandMinutes(symbol: string, wanted: boolean) {
  const [state, setState] = useState<{ status: 'idle' | 'loading' | 'ready' | 'error'; message?: string; v: number }>({ status: 'idle', v: 0 })
  useEffect(() => {
    if (!wanted || (getIntraday1m(symbol).length && !onDemand.has(symbol))) {
      setState((s) => ({ ...s, status: 'idle' }))
      return
    }
    let stop = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const load = async (first: boolean) => {
      if (first && !getIntraday1m(symbol).length) setState((s) => ({ ...s, status: 'loading' }))
      try {
        const p = await api<MinutesPayload>(`/market/minutes/${encodeURIComponent(symbol)}`)
        if (stop) return
        onDemand.add(symbol)
        setIntraday1m(symbol, p.bars)
        setState((s) => ({ status: p.bars.length ? 'ready' : 'error', message: p.bars.length ? undefined : `No 1-minute prices for ${symbol} in the last sessions.`, v: s.v + 1 }))
        if (p.live) timer = setTimeout(() => void load(false), 60_000)
      } catch (e) {
        if (!stop) setState((s) => ({ ...s, status: getIntraday1m(symbol).length ? 'ready' : 'error', message: (e as Error).message }))
      }
    }
    void load(true)
    return () => {
      stop = true
      if (timer) clearTimeout(timer)
    }
  }, [symbol, wanted])
  return state
}

/** Candles for the selected timeframe/interval plus markers for past simulated trades. */
export function useChartData(symbol: string) {
  const timeframe = useAppStore((s) => s.timeframe)
  const interval = useAppStore((s) => s.interval)
  const orders = useAppStore((s) => s.orders)
  const marketVersion = useAppStore((s) => s.marketVersion)
  const tickVersion = useAppStore((s) => s.tickVersion)
  const minutes = useOnDemandMinutes(symbol, interval !== '1d' && (timeframe === '1D' || timeframe === '5D'))
  const data = useMemo(() => getCandles(symbol, timeframe, interval), [symbol, timeframe, interval, marketVersion, tickVersion, minutes.v])
  const markers = useMemo<ChartMarker[]>(
    () =>
      orders
        .filter((o) => o.symbol === symbol && o.status === 'EXECUTED')
        .map((o) => ({ date: o.sessionDate, side: o.side, text: `${o.side === 'BUY' ? 'B' : 'S'} ${o.qty}` })),
    [orders, symbol],
  )
  return { ...data, markers, timeframe, minuteStatus: minutes.status, minuteMessage: minutes.message }
}
