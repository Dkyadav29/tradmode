import { useEffect } from 'react'
import { openStream } from '@/api/client'
import { applyTicks, type LiveTick } from '@/data/provider'
import { marketSession } from '@/data/calendar'
import { useAppStore } from '@/store/useAppStore'

/**
 * Live ticks: keeps a Server-Sent Events connection to /api/v1/stream for the current market
 * while its session is open, applies each tick to the loaded prices, and re-renders the
 * price widgets at most once a second. Reconnects automatically.
 */
export function useLiveTicks() {
  const market = useAppStore((s) => s.market)
  const switching = useAppStore((s) => s.switchingMarket)
  const bumpTick = useAppStore((s) => s.bumpTick)

  useEffect(() => {
    if (switching) return
    const ctl = new AbortController()
    let pending = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const flush = () => {
      pending = false
      bumpTick()
    }
    const onData = (d: unknown) => {
      const ticks = (d as { ticks?: LiveTick[] }).ticks
      if (!ticks?.length || !applyTicks(ticks)) return
      if (!pending) {
        pending = true
        timer = setTimeout(flush, 1000) // throttle re-renders to 1/second
      }
    }

    void (async () => {
      let backoff = 2000
      while (!ctl.signal.aborted) {
        if (marketSession().state !== 'OPEN') {
          // Nothing trades outside the session; check again in a minute.
          await new Promise((r) => setTimeout(r, 60_000))
          continue
        }
        try {
          await openStream(`/stream?market=${market}`, onData, ctl.signal)
          backoff = 2000 // server ended the stream normally; reconnect right away
        } catch {
          if (ctl.signal.aborted) return
          await new Promise((r) => setTimeout(r, backoff))
          backoff = Math.min(backoff * 2, 30_000)
        }
      }
    })()

    return () => {
      ctl.abort()
      clearTimeout(timer)
    }
  }, [market, switching, bumpTick])
}

/** Subscribe a price widget to live ticks (re-renders at most once a second). */
export const useTickVersion = () => useAppStore((s) => s.tickVersion)
