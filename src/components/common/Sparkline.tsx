import { useMemo } from 'react'
import { getDaily } from '@/data/provider'

/** Tiny inline price trend for the last `n` sessions. Colour follows direction. */
export function Sparkline({ symbol, n = 30, width = 72, height = 22 }: { symbol: string; n?: number; width?: number; height?: number }) {
  const { d, up } = useMemo(() => {
    const closes = getDaily(symbol).slice(-n).map((c) => c.close)
    const lo = Math.min(...closes)
    const hi = Math.max(...closes)
    const pts = closes.map((c, i) => `${((i / (closes.length - 1)) * width).toFixed(1)},${(height - 2 - ((c - lo) / (hi - lo || 1)) * (height - 4)).toFixed(1)}`)
    return { d: `M${pts.join('L')}`, up: closes[closes.length - 1] >= closes[0] }
  }, [symbol, n, width, height])
  return (
    <svg width={width} height={height} aria-label={`${symbol} ${n}-session trend`} role="img">
      <path d={d} fill="none" stroke={up ? 'hsl(var(--up))' : 'hsl(var(--down))'} strokeWidth="1.5" strokeLinejoin="round" />
    </svg>
  )
}
