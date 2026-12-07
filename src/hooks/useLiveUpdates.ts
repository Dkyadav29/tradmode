import { useEffect } from 'react'
import { refreshMarketData } from '@/data/bootstrap'
import { marketSession } from '@/data/calendar'
import { useAppStore } from '@/store/useAppStore'

const OPEN_MS = 60_000
const CLOSED_MS = 5 * 60_000

/**
 * Keeps prices, news and orders current while the app is open: polls the backend
 * every minute during market hours (every 5 minutes otherwise, for news and fills),
 * and immediately when the tab becomes visible again.
 */
export function useLiveUpdates() {
  const bumpMarket = useAppStore((s) => s.bumpMarket)
  const refreshOrders = useAppStore((s) => s.refreshOrders)

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined
    let stopped = false
    let running = false

    const tick = async () => {
      if (running || stopped) return
      running = true
      try {
        const r = await refreshMarketData()
        const hasOpen = useAppStore.getState().orders.some((o) => o.status === 'OPEN' || o.product === 'MIS')
        if (r.prices || hasOpen) await refreshOrders()
        if (r.prices || r.news) bumpMarket()
      } catch {
        /* transient: try again next tick */
      } finally {
        running = false
        if (!stopped) {
          clearTimeout(timer)
          timer = setTimeout(tick, marketSession().state === 'CLOSED' ? CLOSED_MS : OPEN_MS)
        }
      }
    }

    timer = setTimeout(tick, marketSession().state === 'CLOSED' ? CLOSED_MS : OPEN_MS)
    const onVisible = () => {
      if (document.visibilityState === 'visible') void tick()
    }
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      stopped = true
      clearTimeout(timer)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [bumpMarket, refreshOrders])
}

/** Subscribe a component to market-data refreshes (returns the version; use it in memo deps). */
export const useMarketVersion = () => useAppStore((s) => s.marketVersion)
