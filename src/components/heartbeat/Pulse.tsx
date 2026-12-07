// The heartbeat itself: an ECG-style strip and a beating heart driven only by real events the page observed
// (a new log line, a step finishing, a table growing, a dataset's timestamp changing). Between events the trace is a
// near-flat baseline; when the run is not alive it is a flat line. Nothing here is a canned animation of "activity".
import { useEffect, useRef, useState } from 'react'
import { HeartPulse } from 'lucide-react'
import { cn } from '@/lib/utils'

const SPIKE = [0.12, -0.08, 1, -0.42, 0.22, 0.12, 0.02, 0]
const N = 180
const HZ = 20

export function Pulse({ alive, beat, bpm, lastEvent, className }: { alive: boolean; beat: number; bpm: number; lastEvent: string; className?: string }) {
  const [samples, setSamples] = useState<number[]>(() => Array<number>(N).fill(0))
  const queue = useRef<number[]>([])
  const seen = useRef(beat)
  const tick = useRef(0)

  useEffect(() => {
    if (beat !== seen.current) {
      const n = Math.max(1, Math.min(3, beat - seen.current))
      seen.current = beat
      for (let k = 0; k < n; k++) queue.current.push(...SPIKE, 0, 0, 0)
    }
  }, [beat])

  useEffect(() => {
    const t = setInterval(() => {
      tick.current += 1
      setSamples((s) => {
        // a slow, tiny baseline wander shows the monitor is on; the spikes are the real events
        const base = alive ? Math.sin(tick.current / 9) * 0.03 : 0
        const v = queue.current.length ? (queue.current.shift() as number) : base
        const next = s.slice(1)
        next.push(alive ? v : 0)
        return next
      })
    }, 1000 / HZ)
    return () => clearInterval(t)
  }, [alive])

  const W = 720
  const H = 64
  const mid = H * 0.6
  const pts = samples.map((v, i) => `${((i / (N - 1)) * W).toFixed(1)},${(mid - v * H * 0.5).toFixed(1)}`).join(' ')

  return (
    <div className={cn('flex items-center gap-3', className)}>
      <style>{`@keyframes hb-beat{0%{transform:scale(1)}18%{transform:scale(1.28)}36%{transform:scale(1)}52%{transform:scale(1.16)}70%{transform:scale(1)}}.hb-beat{animation:hb-beat .7s ease-out 1;transform-origin:center}`}</style>
      <div className="flex w-16 shrink-0 flex-col items-center">
        <HeartPulse key={beat} className={cn('size-8', alive ? 'hb-beat text-down' : 'text-muted-foreground/50')} aria-hidden />
        <span className="num text-[11px] font-semibold">{alive ? `${bpm} bpm` : 'flat'}</span>
        <span className="text-[9.5px] text-muted-foreground">events / min</span>
      </div>
      <div className="min-w-0 flex-1">
        <svg viewBox={`0 0 ${W} ${H}`} className="h-16 w-full" preserveAspectRatio="none" role="img" aria-label="Activity trace">
          {[0.25, 0.5, 0.75].map((f) => <line key={f} x1={0} x2={W} y1={H * f} y2={H * f} className="stroke-border" strokeWidth={0.5} strokeDasharray="2 4" />)}
          <polyline points={pts} fill="none" strokeWidth={1.8} strokeLinejoin="round" className={cn(alive ? 'stroke-down' : 'stroke-muted-foreground/60')} />
        </svg>
        <div className="flex items-center justify-between gap-2 text-[11px] text-muted-foreground">
          <span className="truncate">{alive ? (lastEvent ? `last beat: ${lastEvent}` : 'waiting for the first event…') : 'no run alive: the line is flat'}</span>
          <span className="shrink-0">spikes = real events (log line, step done, rows written)</span>
        </div>
      </div>
    </div>
  )
}
