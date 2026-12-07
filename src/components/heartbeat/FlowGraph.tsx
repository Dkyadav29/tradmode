// Live data-flow graph for the System Heartbeat page. Built only from what the status endpoint returns: every step's
// catalogue entry (module, reads, writes) and the freshness of each dataset. Inputs on the left, modules in run order
// in the middle, outputs on the right. The running module pulses with every real beat, particles travel along its
// connections (faster while events are arriving), a dataset flashes the moment the page sees it grow, and each
// dataset's latest timestamp updates as the run writes it. Hover or click a module to see its own connections.
import { useMemo, useState } from 'react'
import type { FreshnessRow, HeartbeatStep } from '@/api/heartbeat'
import { Segmented } from '@/components/ui/primitives'
import { cn, fmtDate } from '@/lib/utils'

type Cat = 'table' | 'file' | 'network' | 'other'
interface DataNode { key: string; label: string; full: string; cat: Cat; y: number; steps: Set<number> }
interface StepRow { i: number; step: HeartbeatStep; y: number }
interface Header { label: string; y: number }

const W = 1240
const IN_X = 20, IN_W = 230, STEP_X = 420, STEP_W = 400, OUT_X = 990, OUT_W = 230
const STEP_H = 28, STEP_GAP = 8, HEAD_H = 22, NODE_H = 20, PAD = 12

/** "DailyBar (benchmark, last session)" and "DailyBar (via the API)" are the same dataset. */
const nodeKey = (label: string) => label.replace(/\s*\((network|append-only|scored later|outcome fields|BUY\/SELL|via the API|events|fills, stop\/target|text study|benchmark, last session|active|defaults|universe \+ benchmark|trials to date|rule-tagged sentiment|validated candidates|nothing deleted)\)\s*$/i, '').trim()
const category = (label: string): Cat => {
  if (/\(network\)/i.test(label)) return 'network'
  if (/^reports\/|\.(json|xlsx|md|csv)|report only|run\.lock/i.test(label)) return 'file'
  if (/^[A-Z][A-Za-z0-9]+$/.test(nodeKey(label))) return 'table'
  return 'other'
}
const shortLabel = (key: string, cat: Cat) => {
  if (cat !== 'file') return key
  const parts = key.replace(/^reports\//, '').split('/')
  return parts.length > 1 ? `${parts[0]}/…/${parts[parts.length - 1]}` : parts[0]
}
const IST = new Intl.DateTimeFormat('en-IN', { timeZone: 'Asia/Kolkata', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false })
const shortWhen = (v: string | null) => (!v ? '' : v.length <= 10 ? fmtDate(v).slice(0, 6) : IST.format(new Date(v)).replace(',', ''))

const STATUS_STROKE: Record<HeartbeatStep['status'], string> = {
  OK: 'stroke-up', FAILED: 'stroke-down', SKIPPED: 'stroke-muted-foreground/60', RUNNING: 'stroke-primary', PENDING: 'stroke-border',
}

const CSS = `
@keyframes hb-flow{from{stroke-dashoffset:28}to{stroke-dashoffset:0}}
.hb-flow{stroke-dasharray:9 5;animation:hb-flow .7s linear infinite;stroke-width:2.2}
.hb-flow.hot{animation-duration:.35s}
@keyframes hb-ring{from{stroke-width:2;opacity:.9}to{stroke-width:18;opacity:0}}
.hb-ring{animation:hb-ring .8s ease-out 1;fill:none;pointer-events:none}
@keyframes hb-flash{from{opacity:.6}to{opacity:0}}
.hb-flash{animation:hb-flash 1.4s ease-out 1;pointer-events:none}
`

export function FlowGraph({ steps, freshness, stages, beat = 0, hot = false, flash = [] }: {
  steps: HeartbeatStep[]; freshness: FreshnessRow[]; stages: { key: string; label: string }[]; beat?: number; hot?: boolean; flash?: string[]
}) {
  const [mode, setMode] = useState<'focus' | 'all'>('focus')
  const [hover, setHover] = useState<number | null>(null)
  const [pinned, setPinned] = useState<number | null>(null)

  const g = useMemo(() => {
    const rows: StepRow[] = []
    const headers: Header[] = []
    let y = PAD
    let stage = ''
    steps.forEach((s, i) => {
      if (s.stage !== stage) {
        stage = s.stage
        headers.push({ label: stages.find((x) => x.key === stage)?.label ?? stage, y })
        y += HEAD_H
      }
      rows.push({ i, step: s, y })
      y += STEP_H + STEP_GAP
    })
    const height = Math.max(y + PAD, 200)
    const build = (side: 'reads' | 'writes') => {
      const map = new Map<string, DataNode>()
      steps.forEach((s, i) => {
        for (const label of s[side]) {
          const key = nodeKey(label)
          const cat = category(label)
          const n = map.get(key) ?? { key, label: shortLabel(key, cat), full: label, cat, y: 0, steps: new Set<number>() }
          n.steps.add(i)
          map.set(key, n)
        }
      })
      const list = [...map.values()]
      const gap = Math.max(NODE_H + 4, (height - 2 * PAD) / Math.max(1, list.length))
      list.forEach((n, k) => { n.y = PAD + k * gap + Math.max(0, (gap - NODE_H) / 2) })
      return list
    }
    return { rows, headers, height, inputs: build('reads'), outputs: build('writes') }
  }, [steps, stages])

  const runningIdx = steps.findIndex((s) => s.status === 'RUNNING')
  const focus = hover ?? pinned ?? (runningIdx >= 0 ? runningIdx : null)
  const focusStep = focus !== null ? steps[focus] : null
  const fresh = (key: string) => freshness.find((f) => f.dataset === key)
  const edgeClass = (i: number) => {
    const s = steps[i]
    if (i === runningIdx) return cn('hb-flow stroke-primary', hot && 'hot')
    if (i === focus) return 'stroke-primary'
    if (mode === 'focus') return 'hidden'
    return cn(STATUS_STROKE[s.status], s.status === 'PENDING' ? 'opacity-40' : 'opacity-30')
  }
  const touched = (n: DataNode) => focus !== null && n.steps.has(focus)
  const path = (x1: number, y1: number, x2: number, y2: number) => `M${x1},${y1} C${x1 + 90},${y1} ${x2 - 90},${y2} ${x2},${y2}`
  const particleDur = hot ? '0.9s' : '2s'
  const particles = (d: string, key: string) => [0, 0.5].map((off) => (
    <circle key={`${key}-${off}`} r={3.2} className="fill-primary" style={{ filter: 'drop-shadow(0 0 2px currentColor)' }}>
      <animateMotion dur={particleDur} begin={`${off * (hot ? 0.9 : 2)}s`} repeatCount="indefinite" path={d} />
    </circle>
  ))

  return (
    <div className="space-y-2">
      <style>{CSS}</style>
      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted-foreground">
        <div className="flex flex-wrap items-center gap-3">
          <span><span className="mr-1 inline-block size-2 rounded-sm bg-primary align-middle" /> running</span>
          <span><span className="mr-1 inline-block size-2 rounded-sm bg-up align-middle" /> done</span>
          <span><span className="mr-1 inline-block size-2 rounded-sm bg-down align-middle" /> failed</span>
          <span><span className="mr-1 inline-block size-2 rounded-sm border border-border align-middle" /> pending</span>
          <span className="ml-2">◆ network feed · ▪ database table · ▫ file · dots = data moving along the live module's connections</span>
        </div>
        <Segmented size="xs" value={mode} onChange={setMode} options={[{ value: 'focus', label: 'Active module only' }, { value: 'all', label: 'All connections' }]} />
      </div>
      <div className="overflow-x-auto">
        <svg viewBox={`0 0 ${W} ${g.height}`} className="h-auto w-full min-w-[900px] select-none text-[11px]" role="img" aria-label="Pipeline data flow: inputs, modules, outputs">
          {/* column titles */}
          <text x={IN_X + IN_W} y={PAD - 2} textAnchor="end" className="fill-muted-foreground text-[10px] font-semibold uppercase tracking-wide">Reads from</text>
          <text x={STEP_X} y={PAD - 2} className="fill-muted-foreground text-[10px] font-semibold uppercase tracking-wide">Modules, in run order</text>
          <text x={OUT_X} y={PAD - 2} className="fill-muted-foreground text-[10px] font-semibold uppercase tracking-wide">Writes to</text>

          {/* edges: inputs → step */}
          {g.inputs.map((n) => [...n.steps].map((i) => {
            const r = g.rows.find((x) => x.i === i)
            if (!r) return null
            const d = path(IN_X + IN_W, n.y + NODE_H / 2, STEP_X, r.y + STEP_H / 2)
            return (
              <g key={`${n.key}-${i}`}>
                <path d={d} fill="none" strokeWidth={1.4} className={cn('transition-opacity', edgeClass(i))} />
                {i === runningIdx && particles(d, `in-${n.key}`)}
              </g>
            )
          }))}
          {/* edges: step → outputs */}
          {g.outputs.map((n) => [...n.steps].map((i) => {
            const r = g.rows.find((x) => x.i === i)
            if (!r) return null
            const d = path(STEP_X + STEP_W, r.y + STEP_H / 2, OUT_X, n.y + NODE_H / 2)
            return (
              <g key={`${n.key}-${i}`}>
                <path d={d} fill="none" strokeWidth={1.4} className={cn('transition-opacity', edgeClass(i))} />
                {i === runningIdx && particles(d, `out-${n.key}`)}
              </g>
            )
          }))}

          {/* data nodes */}
          {[{ list: g.inputs, x: IN_X, w: IN_W }, { list: g.outputs, x: OUT_X, w: OUT_W }].map(({ list, x, w }) => list.map((n) => {
            const f = fresh(n.key)
            const on = touched(n)
            const glyph = n.cat === 'network' ? '◆' : n.cat === 'table' ? '▪' : '▫'
            const flashing = flash.includes(n.key)
            return (
              <g key={`${x}-${n.key}`}>
                <title>{n.full}{f ? ` · latest ${f.latest ?? '—'} · ${f.detail}` : ''}</title>
                <rect x={x} y={n.y} width={w} height={NODE_H} rx={4} className={cn('transition-colors', on ? 'fill-primary/10 stroke-primary' : 'fill-card stroke-border')} strokeWidth={on ? 1.5 : 1} />
                {flashing && <rect key={`flash-${beat}`} x={x} y={n.y} width={w} height={NODE_H} rx={4} className="hb-flash fill-up" />}
                <text x={x + 7} y={n.y + 14} className={cn('fill-foreground', n.cat === 'network' && 'fill-ai')}>{glyph}</text>
                <text x={x + 20} y={n.y + 14} className={cn(on ? 'fill-foreground font-medium' : 'fill-foreground/80')}>
                  {n.label.length > (f?.latest ? 22 : 30) ? n.label.slice(0, f?.latest ? 21 : 29) + '…' : n.label}
                </text>
                {f?.latest && <text x={x + w - 6} y={n.y + 14} textAnchor="end" className="num fill-muted-foreground text-[10px]">{shortWhen(f.latest)}</text>}
              </g>
            )
          }))}

          {/* stage headers + step boxes */}
          {g.headers.map((h) => (
            <text key={`${h.label}-${h.y}`} x={STEP_X} y={h.y + 14} className="fill-muted-foreground text-[10px] font-semibold uppercase tracking-wide">{h.label}</text>
          ))}
          {g.rows.map(({ i, step: s, y }) => {
            const isRun = s.status === 'RUNNING'
            const isFocus = i === focus
            const secs = s.status === 'RUNNING' ? s.elapsed : s.seconds
            const name = s.name.replace(/\s*\([^)]*\)\s*$/, '')
            return (
              <g key={`${s.name}-${i}`} className="cursor-pointer" onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)} onClick={() => setPinned((p) => (p === i ? null : i))}>
                <title>{s.name}{s.module ? `\n${s.module}` : ''}{s.what ? `\n${s.what}` : ''}{s.note ? `\n${s.note}` : ''}</title>
                <rect x={STEP_X} y={y} width={STEP_W} height={STEP_H} rx={6} strokeWidth={isRun || isFocus ? 2 : 1}
                  className={cn('transition-colors', isRun ? 'fill-primary/10' : s.status === 'OK' ? 'fill-up-soft' : s.status === 'FAILED' ? 'fill-down-soft' : 'fill-card', isFocus && !isRun ? 'stroke-primary' : STATUS_STROKE[s.status], s.status === 'PENDING' && 'opacity-60')} />
                {isRun && <rect key={`ring-${beat}`} x={STEP_X} y={y} width={STEP_W} height={STEP_H} rx={6} className="hb-ring stroke-primary" />}
                <circle cx={STEP_X + 12} cy={y + STEP_H / 2} r={4} className={cn(isRun ? 'fill-primary animate-pulse' : s.status === 'OK' ? 'fill-up' : s.status === 'FAILED' ? 'fill-down' : s.status === 'SKIPPED' ? 'fill-muted-foreground' : 'fill-border')} />
                <text x={STEP_X + 22} y={y + 12} className={cn('fill-foreground', (isRun || isFocus) && 'font-medium')}>{name.length > 52 ? name.slice(0, 51) + '…' : name}</text>
                <text x={STEP_X + 22} y={y + 23} className="fill-muted-foreground text-[9.5px]">
                  {isRun && s.lastLine ? (s.lastLine.length > 70 ? s.lastLine.slice(0, 69) + '…' : s.lastLine) : s.module.length > 70 ? s.module.slice(0, 69) + '…' : s.module}
                </text>
                <text x={STEP_X + STEP_W - 8} y={y + 12} textAnchor="end" className="num fill-muted-foreground text-[10px]">
                  {s.status === 'PENDING' ? (s.typicalSeconds !== null ? `~${Math.round(s.typicalSeconds)} s` : '') : secs !== null && secs !== undefined ? `${Math.round(secs)} s${isRun && s.typicalSeconds !== null ? ` / ~${Math.round(s.typicalSeconds)}` : ''}` : ''}
                </text>
                <text x={STEP_X + STEP_W - 8} y={y + 23} textAnchor="end" className={cn('text-[9.5px]', s.status === 'FAILED' ? 'fill-down' : 'fill-muted-foreground')}>{s.status === 'RUNNING' ? 'running' : s.status.toLowerCase()}</text>
              </g>
            )
          })}
        </svg>
      </div>
      {focusStep && (
        <div className="rounded-md border bg-muted/30 p-2.5 text-[11.5px]">
          <div className="font-medium">{focusStep.status === 'RUNNING' ? 'Now: ' : ''}{focusStep.name}{pinned !== null && hover === null ? <span className="ml-2 text-[10.5px] font-normal text-muted-foreground">(pinned · click again to release)</span> : null}</div>
          {focusStep.what && <p className="mt-0.5 text-muted-foreground">{focusStep.what}</p>}
          <p className="mt-1 text-muted-foreground"><span className="text-foreground/80">Reads</span> {focusStep.reads.join(' · ') || '—'}</p>
          <p className="text-muted-foreground"><span className="text-foreground/80">Writes</span> {focusStep.writes.join(' · ') || '—'}</p>
          {focusStep.status === 'RUNNING' && focusStep.lastLine && <p className="mt-1 truncate font-mono text-[11px] text-muted-foreground" title={focusStep.lastLine}>› {focusStep.lastLine}</p>}
          {focusStep.note && <p className={cn('mt-1', focusStep.status === 'FAILED' ? 'text-down' : 'text-muted-foreground')}>{focusStep.note}</p>}
        </div>
      )}
    </div>
  )
}
