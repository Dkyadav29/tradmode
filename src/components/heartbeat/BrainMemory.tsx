// The self-learning memory as a human-like illustration: a rotating 3D brain inside a head profile, lit region by
// region from the memory's real readiness, next to what the memory has actually measured. Pure canvas, no library:
// points on two bumpy hemispheres are rotated and projected with perspective every frame. Lit points = progress
// toward a rule's threshold (readiness, which is not accuracy); a region fires red when its rule would act today.
// Click a region (or its row) to open the exact plans and stocks that feed that rule; "Take the memory" downloads
// every lesson the system holds. Every number comes from the verified PlanLesson rows; nothing is mocked.
import { useEffect, useRef, useState } from 'react'
import { Brain, Download, RefreshCw, X } from 'lucide-react'
import { heartbeatLearning, heartbeatMemoryExport, type BrainRegion, type LearningRule, type LearningState, type PlanRow } from '@/api/heartbeat'
import { Badge, Card, CardBody, CardHeader } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { Notice } from '@/components/common'
import { ApiError } from '@/api/client'
import { VoiceTalk } from './VoiceTalk'
import { cn, fmtDate } from '@/lib/utils'

interface Pt { x: number; y: number; z: number; region: BrainRegion; order: number }
interface Hit { sx: number; sy: number; region: BrainRegion }

const REGION_NAMES: Record<BrainRegion, string> = { frontal: 'Frontal', parietal: 'Parietal', temporal: 'Temporal', occipital: 'Occipital', cerebellum: 'Cerebellum' }
const REGION_HUE: Record<BrainRegion, number> = { frontal: 262, parietal: 200, temporal: 150, occipital: 35, cerebellum: 300 }
const N_POINTS = 1500

/** Deterministic pseudo-random so the brain looks the same on every visit. */
function rng(seed: number) {
  let a = seed >>> 0
  return () => { a = (a + 0x6d2b79f5) >>> 0; let t = a; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296 }
}

function regionOf(x: number, y: number): BrainRegion {
  if (x < -0.3 && y < -0.3) return 'cerebellum'
  if (x > 0.38) return 'frontal'
  if (x < -0.5) return 'occipital'
  if (y > 0.3) return 'parietal'
  return 'temporal'
}

function makeBrain(): Pt[] {
  const r = rng(7)
  const pts: Pt[] = []
  for (let i = 0; i < N_POINTS; i++) {
    const side = i % 2 === 0 ? 1 : -1
    const u = r() * 2 - 1
    const phi = r() * Math.PI * 2
    const s = Math.sqrt(1 - u * u)
    let x = s * Math.cos(phi)
    let y = u
    let z = s * Math.sin(phi)
    // gyri: a bumpy surface instead of a smooth egg
    const bump = 1 + 0.07 * Math.sin(7 * phi) * Math.sin(5 * Math.acos(u)) + 0.04 * Math.sin(13 * phi + 3 * u)
    x *= 1.0 * bump
    y *= 0.72 * bump
    z *= 0.5 * bump
    // cerebellum tuck: the lower back is smaller and lower
    if (x < -0.3 && y < -0.3) { x = x * 0.75 - 0.15; y = y * 0.8 - 0.2; z *= 0.7 }
    z = side * (Math.abs(z) + 0.06)  // the fissure between the hemispheres
    pts.push({ x, y, z, region: regionOf(x, y), order: r() })
  }
  // order within each region decides which points light first, so lit fractions are stable
  const byRegion = new Map<BrainRegion, Pt[]>()
  for (const p of pts) byRegion.set(p.region, [...(byRegion.get(p.region) ?? []), p])
  for (const list of byRegion.values()) {
    list.sort((a, b) => a.order - b.order)
    list.forEach((p, k) => { p.order = (k + 0.5) / list.length })
  }
  return pts
}

/** Side view of a human head, unit box, face to the right. */
function headPath(ctx: CanvasRenderingContext2D, w: number, h: number) {
  const P = (x: number, y: number): [number, number] => [x * w, y * h]
  ctx.beginPath()
  ctx.moveTo(...P(0.36, 1.0))
  ctx.lineTo(...P(0.36, 0.84))
  ctx.quadraticCurveTo(...P(0.14, 0.72), ...P(0.17, 0.42))
  ctx.quadraticCurveTo(...P(0.2, 0.08), ...P(0.52, 0.04))
  ctx.quadraticCurveTo(...P(0.8, 0.02), ...P(0.86, 0.26))
  ctx.quadraticCurveTo(...P(0.9, 0.36), ...P(0.85, 0.42))
  ctx.quadraticCurveTo(...P(0.97, 0.5), ...P(0.86, 0.56))
  ctx.quadraticCurveTo(...P(0.9, 0.62), ...P(0.84, 0.66))
  ctx.quadraticCurveTo(...P(0.88, 0.74), ...P(0.78, 0.78))
  ctx.quadraticCurveTo(...P(0.7, 0.86), ...P(0.6, 0.86))
  ctx.lineTo(...P(0.62, 1.0))
}

const pct = (v: number | null | undefined, d = 0) => (v === null || v === undefined || !Number.isFinite(v) ? '—' : `${(v * 100).toFixed(d)}%`)
const spct = (v: number | null | undefined, d = 2) => (v === null || v === undefined || !Number.isFinite(v) ? '—' : `${v >= 0 ? '+' : ''}${(v * 100).toFixed(d)}%`)
const num = (v: number | null | undefined) => (v === null || v === undefined ? '—' : v.toLocaleString('en-IN', { maximumFractionDigits: 2 }))

/** Which plan rows feed a rule, in the order that rule looks at them. */
function rowsForRule(rule: LearningRule, plans: PlanRow[]): PlanRow[] {
  const filled = plans.filter((p) => p.filled)
  switch (rule.key) {
    case 'trim_target': return [...filled].sort((a, b) => (a.bestOfReward ?? 9) - (b.bestOfReward ?? 9))
    case 'widen_stop': return [...filled].sort((a, b) => Number(b.status === 'STOP') - Number(a.status === 'STOP') || (b.worstOfRisk ?? 0) - (a.worstOfRisk ?? 0))
    case 'tighten_stop': return [...filled].sort((a, b) => (b.worstOfRisk ?? 0) - (a.worstOfRisk ?? 0))
    case 'raise_entry': return [...plans].sort((a, b) => Number(!b.filled) - Number(!a.filled) || (b.openGap ?? 0) - (a.openGap ?? 0))
    default: return plans
  }
}

export function BrainMemory({ refreshKey = 0 }: { refreshKey?: number }) {
  const [st, setSt] = useState<LearningState | null>(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const [exporting, setExporting] = useState<'xlsx' | 'json' | null>(null)
  const [selected, setSelected] = useState<BrainRegion | null>(null)
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const stRef = useRef<LearningState | null>(null)
  const selRef = useRef<BrainRegion | null>(null)
  const hitsRef = useRef<Hit[]>([])
  const pts = useRef<Pt[] | null>(null)
  const pulseRef = useRef(0)  // a spoken word of the brain's answer
  const talkRegionRef = useRef<BrainRegion | null>(null)
  selRef.current = selected

  const load = async () => {
    setBusy(true)
    try {
      const s = await heartbeatLearning()
      setSt(s)
      stRef.current = s
      setErr('')
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : (e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  useEffect(() => { void load() }, [refreshKey])
  useEffect(() => {
    const t = setInterval(() => void load(), 30000)
    return () => clearInterval(t)
  }, [])

  const take = async (format: 'xlsx' | 'json') => {
    setExporting(format)
    try {
      await heartbeatMemoryExport(format)
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : (e as Error).message)
    } finally {
      setExporting(null)
    }
  }

  // click on the brain: the nearest projected point decides the region; empty space clears the selection
  const onCanvasClick = (e: React.MouseEvent<HTMLCanvasElement>) => {
    const rect = e.currentTarget.getBoundingClientRect()
    const x = e.clientX - rect.left
    const y = e.clientY - rect.top
    let best: Hit | null = null
    let bestD = 14 * 14
    for (const h of hitsRef.current) {
      const d = (h.sx - x) ** 2 + (h.sy - y) ** 2
      if (d < bestD) { bestD = d; best = h }
    }
    setSelected((cur) => (best ? (cur === best.region ? null : best.region) : null))
  }

  // the 3D render loop
  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const ctx = canvas.getContext('2d')
    if (!ctx) return
    if (!pts.current) pts.current = makeBrain()
    let raf = 0
    let theta = 0
    const dark = () => document.documentElement.classList.contains('dark')
    const draw = () => {
      const dpr = window.devicePixelRatio || 1
      const w = canvas.clientWidth
      const h = canvas.clientHeight
      if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
        canvas.width = Math.round(w * dpr)
        canvas.height = Math.round(h * dpr)
      }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
      ctx.clearRect(0, 0, w, h)
      const isDark = dark()
      const s = stRef.current
      const sel = selRef.current
      const readiness = new Map<BrainRegion, { r: number; fire: boolean }>()
      for (const rule of s?.rules ?? []) readiness.set(rule.region, { r: rule.readiness, fire: rule.ready && rule.wouldAct > 0 })
      const overall = s?.readiness.overall ?? 0
      const pulse = pulseRef.current
      pulseRef.current *= 0.9
      const talk = talkRegionRef.current

      // head profile
      ctx.save()
      headPath(ctx, w, h)
      ctx.lineWidth = 1.2
      ctx.strokeStyle = isDark ? 'rgba(200,200,215,0.45)' : 'rgba(60,60,80,0.4)'
      ctx.fillStyle = isDark ? 'rgba(255,255,255,0.025)' : 'rgba(0,0,0,0.025)'
      ctx.fill()
      ctx.stroke()
      ctx.restore()

      // the brain sits in the cranium
      const cx = w * 0.5
      const cy = h * 0.33
      const R = Math.min(w, h) * 0.3 * (1 + 0.035 * pulse)
      // memory core glow: how full the memory is toward its thresholds
      const glow = ctx.createRadialGradient(cx, cy, 0, cx, cy, R * 1.05)
      glow.addColorStop(0, `hsla(262, 90%, 65%, ${Math.min(0.9, 0.08 + 0.3 * overall + 0.45 * pulse)})`)
      glow.addColorStop(1, 'hsla(262, 90%, 65%, 0)')
      ctx.fillStyle = glow
      ctx.fillRect(cx - R * 1.2, cy - R * 1.2, R * 2.4, R * 2.4)

      theta += sel ? 0.002 : 0.006  // slow down while a region is being inspected
      const tilt = 0.22
      const t = performance.now() / 1000
      const cosT = Math.cos(theta), sinT = Math.sin(theta)
      const cosX = Math.cos(tilt), sinX = Math.sin(tilt)
      const proj = (pts.current ?? []).map((p) => {
        const x1 = p.x * cosT - p.z * sinT
        const z1 = p.x * sinT + p.z * cosT
        const y1 = p.y * cosX - z1 * sinX
        const z2 = p.y * sinX + z1 * cosX
        const scale = 2.3 / (2.3 + z2)
        return { p, sx: cx + x1 * scale * R, sy: cy - y1 * scale * R, scale, depth: z2 }
      })
      proj.sort((a, b) => b.depth - a.depth)  // back to front
      const hits: Hit[] = []
      for (const q of proj) {
        const reg = readiness.get(q.p.region)
        const speakingHere = talk === q.p.region && pulse > 0.05
        const lit = (reg ? q.p.order <= reg.r : false) || (speakingHere && q.p.order < pulse)
        const fire = reg?.fire ?? false
        const dimmed = sel !== null && q.p.region !== sel
        const depthA = (0.35 + 0.65 * (q.scale - 0.7) / 0.6) * (dimmed ? 0.3 : 1)
        let color: string
        if (lit && fire) color = `hsla(0, 90%, 60%, ${Math.min(1, depthA * (0.7 + 0.3 * Math.sin(t * 6 + q.p.order * 9)))})`
        else if (lit) color = `hsla(${REGION_HUE[q.p.region]}, 85%, ${isDark ? 68 : 52}%, ${Math.min(1, depthA * (0.85 + 0.15 * Math.sin(t * 2 + q.p.order * 7)))})`
        else color = isDark ? `rgba(170,170,190,${0.22 * depthA})` : `rgba(80,80,100,${0.22 * depthA})`
        ctx.fillStyle = color
        const size = (lit ? 1.5 : 1.1) * (0.8 + q.scale * 1.1) * (sel === q.p.region ? 1.25 : 1) * (speakingHere ? 1 + 0.7 * pulse : 1)
        ctx.beginPath()
        ctx.arc(q.sx, q.sy, size, 0, Math.PI * 2)
        ctx.fill()
        if (q.depth < 0.35) hits.push({ sx: q.sx, sy: q.sy, region: q.p.region })  // only the visible front half is clickable
      }
      hitsRef.current = hits
      // readiness number in the centre of the skull
      ctx.fillStyle = isDark ? 'rgba(255,255,255,0.9)' : 'rgba(20,20,40,0.9)'
      ctx.font = `600 ${Math.round(R * 0.42)}px ui-sans-serif, system-ui, sans-serif`
      ctx.textAlign = 'center'
      ctx.textBaseline = 'middle'
      ctx.fillText(sel ? REGION_NAMES[sel] : `${Math.round(overall * 100)}%`, cx, cy)
      ctx.font = `${Math.round(R * 0.13)}px ui-sans-serif, system-ui, sans-serif`
      ctx.fillStyle = isDark ? 'rgba(255,255,255,0.65)' : 'rgba(20,20,40,0.65)'
      ctx.fillText(sel ? (s?.rules.find((r) => r.region === sel)?.label ?? '') : 'memory ready', cx, cy + R * 0.3)
      raf = requestAnimationFrame(draw)
    }
    raf = requestAnimationFrame(draw)
    return () => cancelAnimationFrame(raf)
  }, [])

  const m = st?.memory
  const rd = st?.readiness
  const selRule = st && selected ? st.rules.find((r) => r.region === selected) ?? null : null
  const selRows = st && selRule ? rowsForRule(selRule, st.plans) : []

  return (
    <Card>
      <CardHeader
        icon={<Brain />}
        title="Self-learning memory: what it has really learned"
        subtitle="Lit points are progress toward each rule's threshold (readiness, not accuracy). A region fires red when its rule would act on today's numbers. Click a region to open the plans behind it. Every number is measured on verified plans."
        actions={<>
          {rd && <Badge tone={rd.rulesActive ? 'up' : 'warn'}>{rd.rulesActive ? 'Rules active' : `Rules waiting: ${rd.binding}`}</Badge>}
          <Button size="xs" variant="outline" onClick={() => void take('xlsx')} disabled={!!exporting} title="Every verified plan with outcome, reasons and the rules' ratios, the per-stock and per-tier records, the rules and what was learned">
            <Download className={cn(exporting === 'xlsx' && 'animate-bounce')} /> Take the memory (Excel)
          </Button>
          <Button size="xs" variant="ghost" onClick={() => void take('json')} disabled={!!exporting} title="The same memory as JSON">JSON</Button>
          <Button size="xs" variant="ghost" onClick={() => void load()} disabled={busy}><RefreshCw className={cn(busy && 'animate-spin')} /></Button>
        </>}
      />
      <CardBody>
        {err && <Notice tone="warn">{err}</Notice>}
        <div className="mb-3">
          <VoiceTalk onWord={() => { pulseRef.current = 1 }} onRegion={(r) => { talkRegionRef.current = r }} onSpeaking={(on) => { if (!on) talkRegionRef.current = null }} />
        </div>
        <div className="grid gap-4 lg:grid-cols-[minmax(280px,380px)_minmax(0,1fr)]">
          <div>
            <canvas ref={canvasRef} onClick={onCanvasClick} className="aspect-[4/5] w-full cursor-pointer rounded-md border bg-gradient-to-b from-transparent to-muted/30" aria-label="Rotating 3D brain lit by the memory's readiness; click a region to inspect it" role="img" />
            {st && (
              <div className="mt-2 space-y-1">
                {st.rules.map((r) => (
                  <button key={r.key} type="button" onClick={() => setSelected((cur) => (cur === r.region ? null : r.region))}
                    className={cn('flex w-full items-center gap-2 rounded px-1 py-0.5 text-left text-[11px] hover:bg-accent/60', selected === r.region && 'bg-accent')} title={`${r.trigger}\n${r.evidence}`}>
                    <span className="inline-block size-2.5 shrink-0 rounded-full" style={{ background: r.ready && r.wouldAct > 0 ? 'hsl(0 90% 60%)' : `hsl(${REGION_HUE[r.region]} 85% 55%)` }} />
                    <span className="w-[86px] shrink-0 text-muted-foreground">{REGION_NAMES[r.region]}</span>
                    <span className="min-w-0 flex-1 truncate">{r.label}</span>
                    <span className="relative h-1.5 w-20 shrink-0 overflow-hidden rounded bg-muted"><span className="absolute inset-y-0 left-0 rounded" style={{ width: `${Math.round(r.readiness * 100)}%`, background: `hsl(${REGION_HUE[r.region]} 85% 55%)` }} /></span>
                    <span className="num w-9 shrink-0 text-right">{Math.round(r.readiness * 100)}%</span>
                  </button>
                ))}
                <p className="pt-1 text-[10.5px] text-muted-foreground">Click a region of the brain, or a row above, to see the plans and stocks that feed that rule.</p>
              </div>
            )}
          </div>

          <div className="min-w-0 space-y-3 text-[12px]">
            {!st && !err && <p className="text-muted-foreground">Reading the memory…</p>}
            {st && m && rd && (
              <>
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                  <Stat label="Memory ready" value={pct(rd.overall)} sub={`needs ${st.thresholds.minGlobalN} filled plans over ${st.thresholds.minSessions} sessions`} />
                  <Stat label="Filled plans" value={`${m.filled} / ${st.thresholds.minGlobalN}`} sub={`${m.verified} verified of ${m.stored} stored`} />
                  <Stat label="Sessions" value={`${m.sessions} / ${st.thresholds.minSessions}`} sub={rd.binding === 'sessions' ? 'this is what it is waiting for' : 'enough sessions'} />
                  <Stat label="Win rate so far" value={pct(m.winRate)} sub={m.winCI[0] !== null ? `95% interval ${pct(m.winCI[0])} to ${pct(m.winCI[1])} · avg net ${spct(m.avgNet)}` : 'no filled plan yet'} />
                </div>

                {selRule ? (
                  <div className="rounded-md border p-2.5" style={{ borderColor: `hsl(${REGION_HUE[selRule.region]} 85% 55% / 0.6)` }}>
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <div className="font-medium"><span className="mr-1.5 inline-block size-2.5 rounded-full align-middle" style={{ background: `hsl(${REGION_HUE[selRule.region]} 85% 55%)` }} />{REGION_NAMES[selRule.region]} → {selRule.label}</div>
                        <p className="mt-0.5 text-muted-foreground">Fires when {selRule.trigger}. Readiness {Math.round(selRule.readiness * 100)}%: {selRule.evidence}.</p>
                        <p className="mt-0.5">{selRule.ready ? (selRule.wouldAct > 0 ? <Badge tone="down">would act on today's numbers</Badge> : <Badge tone="up">ready, nothing to change</Badge>) : <Badge tone="muted">{selRule.wouldAct > 0 ? 'would act once the memory is ready' : 'not yet ready, and nothing to change on today\'s numbers'}</Badge>}</p>
                      </div>
                      <Button size="xs" variant="ghost" onClick={() => setSelected(null)} aria-label="Close"><X /></Button>
                    </div>
                    <div className="mt-2 max-h-[320px] overflow-auto">
                      {selRule.key === 'demote' ? (
                        <table className="w-full text-[11.5px]">
                          <thead><tr className="text-left text-[10.5px] uppercase tracking-wide text-muted-foreground"><th className="py-1 pr-2">Stock</th><th className="py-1 pr-2 text-right">Filled</th><th className="py-1 pr-2 text-right">Wins</th><th className="py-1 pr-2 text-right">Win CI top</th><th className="py-1 pr-2 text-right">Avg net</th><th className="py-1 pr-2 text-right">Target / stop first</th><th className="py-1">Rule</th></tr></thead>
                          <tbody>
                            {st.byStock.length === 0 && <tr><td colSpan={7} className="py-2 text-muted-foreground">No stock has a verified plan yet.</td></tr>}
                            {st.byStock.map((r) => (
                              <tr key={r.symbol} className="border-t border-border/60">
                                <td className="py-1 pr-2 font-medium">{r.symbol}</td><td className="num py-1 pr-2 text-right">{r.filled} / {st.thresholds.minStockN}</td><td className="num py-1 pr-2 text-right">{r.wins}</td>
                                <td className="num py-1 pr-2 text-right">{pct(r.winCI[1])}</td><td className={cn('num py-1 pr-2 text-right', (r.avgNet ?? 0) > 0 ? 'text-up' : (r.avgNet ?? 0) < 0 ? 'text-down' : '')}>{spct(r.avgNet)}</td>
                                <td className="num py-1 pr-2 text-right">{r.targetFirst} / {r.stopFirst}</td>
                                <td className="py-1">{r.wouldDemote ? <Badge tone="down">demote</Badge> : r.filled >= st.thresholds.minStockN ? <Badge tone="up">keeps BUY</Badge> : <span className="text-muted-foreground">needs {st.thresholds.minStockN - r.filled} more</span>}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      ) : (
                        <table className="w-full text-[11.5px]">
                          <thead><tr className="text-left text-[10.5px] uppercase tracking-wide text-muted-foreground"><th className="py-1 pr-2">Session</th><th className="py-1 pr-2">Stock</th><th className="py-1 pr-2">Outcome</th><th className="py-1 pr-2 text-right">Fill</th><th className="py-1 pr-2 text-right">Net</th><th className="py-1 pr-2 text-right">Best / reward</th><th className="py-1 pr-2 text-right">Worst / risk</th><th className="py-1 pr-2 text-right">Open gap</th><th className="py-1">Levels</th></tr></thead>
                          <tbody>
                            {selRows.length === 0 && <tr><td colSpan={9} className="py-2 text-muted-foreground">No verified plan yet.</td></tr>}
                            {selRows.slice(0, 80).map((p) => (
                              <tr key={`${p.session}-${p.symbol}`} className="border-t border-border/60">
                                <td className="num py-1 pr-2">{fmtDate(p.session)}</td><td className="py-1 pr-2 font-medium">{p.symbol}</td>
                                <td className="py-1 pr-2"><Badge tone={p.status === 'TARGET' ? 'up' : p.status === 'STOP' ? 'down' : p.status === 'NOT_FILLED' ? 'warn' : 'muted'}>{p.status.replace('_', ' ').toLowerCase()}</Badge></td>
                                <td className="num py-1 pr-2 text-right">{num(p.fill)}</td>
                                <td className={cn('num py-1 pr-2 text-right', (p.net ?? 0) > 0 ? 'text-up' : (p.net ?? 0) < 0 ? 'text-down' : '')}>{spct(p.net)}</td>
                                <td className={cn('num py-1 pr-2 text-right', selRule.key === 'trim_target' && 'font-medium')}>{pct(p.bestOfReward)}</td>
                                <td className={cn('num py-1 pr-2 text-right', (selRule.key === 'widen_stop' || selRule.key === 'tighten_stop') && 'font-medium')}>{pct(p.worstOfRisk)}</td>
                                <td className={cn('num py-1 pr-2 text-right', selRule.key === 'raise_entry' && 'font-medium')}>{spct(p.openGap)}</td>
                                <td className="num py-1 text-[10.5px] text-muted-foreground">{num(p.entry)} / {num(p.stop)} / {num(p.target)}{p.adjusted ? ' · adjusted' : ''}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      )}
                    </div>
                    {selRows.length > 80 && <p className="mt-1 text-[10.5px] text-muted-foreground">Showing 80 of {selRows.length}; "Take the memory" has every plan.</p>}
                  </div>
                ) : (
                  <>
                    <div>
                      <div className="mb-1 font-medium">What it has actually learned</div>
                      <ul className="list-disc space-y-0.5 pl-4 text-muted-foreground">
                        {st.lessons.map((l) => <li key={l}>{l}</li>)}
                      </ul>
                    </div>

                    <div>
                      <div className="mb-1 font-medium">Rules: how close each one is to acting</div>
                      <div className="overflow-x-auto">
                        <table className="w-full text-[11.5px]">
                          <thead><tr className="text-left text-[10.5px] uppercase tracking-wide text-muted-foreground"><th className="py-1 pr-2">Region</th><th className="py-1 pr-2">Rule</th><th className="py-1 pr-2">Fires when</th><th className="py-1 pr-2 text-right">Ready</th><th className="py-1 pr-2">Would act today</th><th className="py-1">Evidence</th></tr></thead>
                          <tbody>
                            {st.rules.map((r) => (
                              <tr key={r.key} className="cursor-pointer border-t border-border/60 align-top hover:bg-accent/40" onClick={() => setSelected(r.region)}>
                                <td className="py-1 pr-2 whitespace-nowrap"><span className="mr-1 inline-block size-2 rounded-full align-middle" style={{ background: `hsl(${REGION_HUE[r.region]} 85% 55%)` }} />{REGION_NAMES[r.region]}</td>
                                <td className="py-1 pr-2 whitespace-nowrap font-medium">{r.label}</td>
                                <td className="py-1 pr-2 text-muted-foreground">{r.trigger}</td>
                                <td className="num py-1 pr-2 text-right">{Math.round(r.readiness * 100)}%</td>
                                <td className="py-1 pr-2 whitespace-nowrap">{r.ready ? (r.wouldAct > 0 ? <Badge tone="down">yes{r.key === 'demote' ? ` (${r.wouldAct})` : ''}</Badge> : <Badge tone="up">no</Badge>) : <Badge tone="muted">{r.wouldAct > 0 ? 'would, once ready' : 'not yet ready'}</Badge>}</td>
                                <td className="py-1 text-muted-foreground">{r.evidence}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    </div>
                  </>
                )}

                <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-muted-foreground">
                  <span><span className="text-foreground">Latest plan</span> {st.latestPlan.session ? fmtDate(st.latestPlan.session) : '—'}: {st.latestPlan.buy} BUY of {st.latestPlan.plans} plans, <span className={cn(st.latestPlan.changed ? 'text-foreground' : '')}>{st.latestPlan.changed} changed by the memory</span></span>
                  <span><span className="text-foreground">Stocks</span> {m.stocks} with any record, {m.stocksWithRecord} with a full record of {st.thresholds.minStockN}+ filled plans</span>
                  <span><span className="text-foreground">Lessons held</span> {m.verified} verified plans, all kept forever</span>
                </div>

                {st.sessions.length > 0 && (
                  <div className="overflow-x-auto">
                    <table className="w-full text-[11.5px]">
                      <thead><tr className="text-left text-[10.5px] uppercase tracking-wide text-muted-foreground"><th className="py-1 pr-2">Session</th><th className="py-1 pr-2 text-right">Plans</th><th className="py-1 pr-2 text-right">Verified</th><th className="py-1 pr-2 text-right">Target</th><th className="py-1 pr-2 text-right">Stop</th><th className="py-1 pr-2 text-right">Closed</th><th className="py-1 text-right">Not filled</th></tr></thead>
                      <tbody>
                        {st.sessions.map((s) => (
                          <tr key={s.session} className="border-t border-border/60">
                            <td className="num py-1 pr-2">{fmtDate(s.session)}</td><td className="num py-1 pr-2 text-right">{s.plans}</td><td className="num py-1 pr-2 text-right">{s.verified}</td>
                            <td className="num py-1 pr-2 text-right text-up">{s.target}</td><td className="num py-1 pr-2 text-right text-down">{s.stop}</td><td className="num py-1 pr-2 text-right">{s.closed}</td><td className="num py-1 text-right">{s.notFilled}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
                <p className="text-[11px] text-muted-foreground">Readiness measures how much verified history the memory holds against its own thresholds. It says nothing about whether the plans are profitable: that is the win rate and its interval above. The download carries every plan, outcome and reason the memory holds.</p>
              </>
            )}
          </div>
        </div>
      </CardBody>
    </Card>
  )
}

function Stat({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="rounded-md border p-2">
      <div className="text-[10.5px] uppercase tracking-wide text-muted-foreground">{label}</div>
      <div className="num text-lg font-semibold">{value}</div>
      {sub && <div className="text-[10.5px] text-muted-foreground">{sub}</div>}
    </div>
  )
}
