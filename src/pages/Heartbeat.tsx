// Super Admin → System Heartbeat: the nightly pipeline (scripts/nightly/run_all.ps1) live. Which module is running,
// what every step reads and writes, how fresh each dataset is, the transcript as it is written, the schedule, and a
// button to run it now. Everything shown is read from what the script itself writes; nothing is inferred.
import { useCallback, useEffect, useRef, useState, type MutableRefObject } from 'react'
import { CalendarClock, CheckCircle2, Circle, Database, HeartPulse, Loader2, Lock, Play, RefreshCw, ScrollText, SkipForward, Workflow, XCircle } from 'lucide-react'
import { Badge, Card, CardBody, CardHeader, Input } from '@/components/ui/primitives'
import { Switch } from '@/components/ui/overlays'
import { Button } from '@/components/ui/button'
import { Table, TBody, TD, TH, THead, TR } from '@/components/ui/table'
import { EmptyState, LoadingState, Notice, PageHeader, Stat } from '@/components/common'
import { useAppStore } from '@/store/useAppStore'
import { cn, fmtDate, fmtDateTimeIST } from '@/lib/utils'
import { ApiError } from '@/api/client'
import { heartbeatLog, heartbeatStart, heartbeatStatus, type HeartbeatStatus, type HeartbeatStep, type RunOptions, type StepStatus } from '@/api/heartbeat'
import { FlowGraph } from '@/components/heartbeat/FlowGraph'
import { Pulse } from '@/components/heartbeat/Pulse'
import { BrainMemory } from '@/components/heartbeat/BrainMemory'

const errMsg = (e: unknown) => (e instanceof ApiError ? e.message : (e as Error)?.message ?? 'Request failed')

/** "4 s", "5 min 40 s", "1 h 12 min" */
function dur(s: number | null | undefined) {
  if (s === null || s === undefined || !Number.isFinite(s)) return '—'
  const v = Math.max(0, Math.round(s))
  if (v < 60) return `${v} s`
  if (v < 3600) return `${Math.floor(v / 60)} min${v % 60 ? ` ${v % 60} s` : ''}`
  return `${Math.floor(v / 3600)} h ${Math.round((v % 3600) / 60)} min`
}
const when = (v: string | null | undefined) => (!v ? '—' : v.length <= 10 ? fmtDate(v) : fmtDateTimeIST(v))

const STATE_BADGE: Record<HeartbeatStatus['state'], { tone: 'up' | 'down' | 'warn' | 'muted' | 'primary'; label: string }> = {
  RUNNING: { tone: 'primary', label: 'Running' },
  DONE: { tone: 'up', label: 'Last run OK' },
  FAILED: { tone: 'down', label: 'Last run had a failed step' },
  INTERRUPTED: { tone: 'warn', label: 'Interrupted (lock left behind)' },
  NEVER: { tone: 'muted', label: 'Never run' },
}

interface Change { text: string; datasets: string[] }
const bare = (name: string) => name.replace(/\s*\([^)]*\)\s*$/, '')

/** The real events between two polls: a step that finished, a step that started, a new last line, a table that grew,
 *  a dataset whose latest timestamp moved, new transcript lines. Each one is a beat. */
function detectChanges(prev: HeartbeatStatus | null, s: HeartbeatStatus, prevLog: number | null, logTotal: number | null): Change[] {
  if (!prev) return []
  const out: Change[] = []
  for (const n of s.steps) {
    const p = prev.steps.find((x) => x.name === n.name)
    if (p && p.status === 'RUNNING' && (n.status === 'OK' || n.status === 'FAILED' || n.status === 'SKIPPED')) out.push({ text: `${n.status === 'OK' ? 'done' : n.status.toLowerCase()}: ${bare(n.name)}`, datasets: [] })
  }
  if (s.current && s.current.name !== prev.current?.name) out.push({ text: `started: ${bare(s.current.name)}`, datasets: [] })
  else if (s.current?.lastLine && s.current.lastLine !== prev.current?.lastLine) out.push({ text: s.current.lastLine.slice(0, 90), datasets: [] })
  for (const f of s.freshness) {
    const p = prev.freshness.find((x) => x.dataset === f.dataset)
    if (!p) continue
    if (f.count !== null && p.count !== null && f.count !== p.count) out.push({ text: `${f.dataset} ${f.count > p.count ? '+' : ''}${(f.count - p.count).toLocaleString()} rows`, datasets: [f.dataset] })
    else if (f.latest !== p.latest) out.push({ text: `${f.dataset} updated`, datasets: [f.dataset] })
  }
  if (prevLog !== null && logTotal !== null && logTotal > prevLog) out.push({ text: `+${logTotal - prevLog} log line${logTotal - prevLog === 1 ? '' : 's'}`, datasets: [] })
  return out
}

/** A short blip per beat, only when the user switched sound on (browsers need that gesture anyway). */
function blip(ref: MutableRefObject<AudioContext | null>) {
  try {
    const ctx = ref.current ?? (ref.current = new AudioContext())
    const o = ctx.createOscillator()
    const g = ctx.createGain()
    o.type = 'sine'
    o.frequency.value = 740
    g.gain.value = 0.06
    o.connect(g)
    g.connect(ctx.destination)
    const t = ctx.currentTime
    o.start(t)
    g.gain.exponentialRampToValueAtTime(0.0001, t + 0.12)
    o.stop(t + 0.13)
  } catch {
    /* no audio device: stay silent */
  }
}

function StatusIcon({ status }: { status: StepStatus }) {
  if (status === 'OK') return <CheckCircle2 className="size-4 text-up" aria-label="OK" />
  if (status === 'FAILED') return <XCircle className="size-4 text-down" aria-label="Failed" />
  if (status === 'SKIPPED') return <SkipForward className="size-4 text-muted-foreground" aria-label="Skipped" />
  if (status === 'RUNNING') return <Loader2 className="size-4 animate-spin text-primary" aria-label="Running" />
  return <Circle className="size-4 text-muted-foreground/40" aria-label="Pending" />
}

const Chips = ({ items, tone }: { items: string[]; tone: 'muted' | 'outline' }) => (
  <span className="inline-flex flex-wrap gap-1">
    {items.map((x) => <Badge key={x} tone={tone} className="font-normal">{x}</Badge>)}
  </span>
)

/** Super Admin only. The server enforces this (403 for everyone else); the page also refuses to render. */
export default function Heartbeat() {
  const user = useAppStore((s) => s.user)
  if (!user?.isSuperAdmin) {
    return <EmptyState icon={<Lock />} title="Not available" description="The system heartbeat is restricted to the Super Admin." />
  }
  return <Monitor />
}

const DEFAULT_OPTS: RunOptions = { researchBudget: 60 }

function Monitor() {
  const [st, setSt] = useState<HeartbeatStatus | null>(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const [log, setLog] = useState<string[]>([])
  const [logOpen, setLogOpen] = useState(true)
  const [opts, setOpts] = useState<RunOptions>(DEFAULT_OPTS)
  const [starting, setStarting] = useState(false)
  const [startMsg, setStartMsg] = useState('')
  const logRef = useRef<HTMLPreElement | null>(null)
  const [beat, setBeat] = useState(0)
  const [bpm, setBpm] = useState(0)
  const [lastEvent, setLastEvent] = useState('')
  const [flash, setFlash] = useState<string[]>([])
  const [sound, setSound] = useState(false)
  const soundRef = useRef(false)
  const audio = useRef<AudioContext | null>(null)
  const prevRef = useRef<HeartbeatStatus | null>(null)
  const prevLogTotal = useRef<number | null>(null)
  const baseline = useRef<Map<string, number> | null>(null)
  const eventTimes = useRef<number[]>([])
  const running = st?.state === 'RUNNING'

  const load = useCallback(async () => {
    setBusy(true)
    try {
      const s = await heartbeatStatus()
      const tail = logOpen || s.state === 'RUNNING' ? await heartbeatLog(400) : null
      const changes = detectChanges(prevRef.current, s, prevLogTotal.current, tail?.total ?? null)
      prevRef.current = s
      if (tail) {
        setLog(tail.lines)
        prevLogTotal.current = tail.total ?? tail.lines.length
      }
      if (!baseline.current) baseline.current = new Map(s.freshness.filter((f) => f.count !== null).map((f) => [f.dataset, f.count as number]))
      setSt(s)
      setErr('')
      if (s.state === 'RUNNING' && changes.length) {
        const now = Date.now()
        eventTimes.current = [...eventTimes.current.filter((t) => now - t < 60_000), ...changes.map(() => now)]
        setBpm(eventTimes.current.length)
        setBeat((b) => b + Math.min(3, changes.length))
        setLastEvent(changes.map((c) => c.text).join(' · '))
        setFlash(changes.flatMap((c) => c.datasets))
        if (soundRef.current) blip(audio)
      } else if (s.state !== 'RUNNING') {
        setBpm(0)
      } else {
        const now = Date.now()
        eventTimes.current = eventTimes.current.filter((t) => now - t < 60_000)
        setBpm(eventTimes.current.length)
      }
    } catch (e) {
      setErr(errMsg(e))
    } finally {
      setBusy(false)
    }
  }, [logOpen])
  useEffect(() => { void load() }, [load])
  useEffect(() => {
    const t = setInterval(() => void load(), running ? 2000 : 20000)
    return () => clearInterval(t)
  }, [running, load])
  useEffect(() => {
    if (running && logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight
  }, [log, running])

  const start = async () => {
    if (!window.confirm('Start the nightly run now? It runs every module on every stock (20–60 minutes) and uses the same lock as the scheduled task.')) return
    setStarting(true)
    setStartMsg('')
    try {
      const r = await heartbeatStart(opts)
      setStartMsg(r.lockSeen ? `Started (process ${r.pid}). The steps appear below as the script logs them.` : `Started process ${r.pid}; waiting for its first log line.`)
      setTimeout(() => void load(), 1500)
    } catch (e) {
      setStartMsg(errMsg(e))
    } finally {
      setStarting(false)
    }
  }
  const flag = (k: keyof RunOptions) => ({ checked: !opts[k], onCheckedChange: (v: boolean) => setOpts((o) => ({ ...o, [k]: !v })) })

  const badge = st ? STATE_BADGE[st.state] : null
  const run = st?.run ?? null
  const stageLabel = (key: string) => st?.stages.find((s) => s.key === key)?.label ?? 'Other'
  const groups: { key: string; steps: HeartbeatStep[] }[] = []
  for (const s of st?.steps ?? []) {
    const g = groups[groups.length - 1]
    if (g && g.key === s.stage) g.steps.push(s)
    else groups.push({ key: s.stage, steps: [s] })
  }
  const nightly = st?.tasks.find((t) => t.name === 'TrdoMode nightly')
  const written = (st?.freshness ?? []).flatMap((f) => {
    const b = baseline.current?.get(f.dataset)
    return f.count !== null && b !== undefined && f.count > b ? [{ dataset: f.dataset, delta: f.count - b }] : []
  })
  const hot = running && eventTimes.current.length > 0 && Date.now() - eventTimes.current[eventTimes.current.length - 1] < 6000

  return (
    <div className="space-y-3">
      <PageHeader
        title="System Heartbeat"
        description="The nightly pipeline live: which module is running, what each step reads and writes, how fresh every dataset is, and the log as it is written. Read from the script's own lock, transcript and summary."
        badges={<>
          <Badge tone="down"><Lock /> Super Admin only</Badge>
          {badge && <Badge tone={badge.tone}>{running ? <Loader2 className="animate-spin" /> : <HeartPulse />} {badge.label}</Badge>}
        </>}
        actions={<>
          <label className="flex items-center gap-1.5 text-[11.5px] text-muted-foreground" title="A short blip on every beat">
            <Switch checked={sound} onCheckedChange={(v) => { setSound(v); soundRef.current = v; if (v) blip(audio) }} /> Sound
          </label>
          <Button size="sm" variant="ghost" onClick={() => void load()} disabled={busy}><RefreshCw className={cn(busy && 'animate-spin')} /> Refresh</Button>
        </>}
      />
      {err && <Notice tone="warn">{err}</Notice>}
      {!st && !err && <Card><LoadingState label="Reading the run" rows={6} /></Card>}

      {st && (
        <>
          {/* ------------------------------------------------------------ now */}
          <div className="grid gap-3 xl:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
            <Card>
              <CardHeader
                icon={<HeartPulse />}
                title={running ? `Running: ${st.current?.name ?? 'starting…'}` : run ? `Last run ${fmtDate(run.date)}` : 'No run recorded yet'}
                subtitle={run ? `${run.startedAt ? `started ${fmtDateTimeIST(run.startedAt)}` : ''}${run.finishedAt ? ` · finished ${fmtDateTimeIST(run.finishedAt)}` : ''}${run.seconds !== null ? ` · ${dur(run.seconds)}` : ''}${run.args ? ` · switches: ${run.args}` : ' · default switches'}` : 'Press "Run now" or register the 20:00 task.'}
                actions={run?.pid ? <Badge tone="outline">pid {run.pid}</Badge> : undefined}
              />
              <CardBody className="space-y-3">
                {running && (
                  <div role="progressbar" aria-valuemin={0} aria-valuemax={st.progress.total} aria-valuenow={st.progress.done} aria-label="Pipeline progress">
                    <div className="flex items-center justify-between text-[11.5px] text-muted-foreground">
                      <span>Step {Math.min(st.progress.done + 1, st.progress.total)} of {st.progress.total} · running for {dur(st.current?.elapsed)}</span>
                      <span className="num">{Math.round((st.progress.done / Math.max(1, st.progress.total)) * 100)}%{st.progress.etaSeconds !== null ? ` · about ${dur(st.progress.etaSeconds)} left` : ''}</span>
                    </div>
                    <div className="mt-1 h-2 overflow-hidden rounded bg-muted">
                      <div className="h-2 rounded bg-primary transition-all duration-500" style={{ width: `${Math.max(1, (st.progress.done / Math.max(1, st.progress.total)) * 100)}%` }} />
                    </div>
                    {st.current?.lastLine && <p className="mt-1.5 truncate font-mono text-[11px] text-muted-foreground" title={st.current.lastLine}>› {st.current.lastLine}</p>}
                  </div>
                )}
                <Pulse alive={running} beat={beat} bpm={bpm} lastEvent={lastEvent} className="rounded-md border bg-muted/20 px-3 py-2" />
                {written.length > 0 && (
                  <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                    <span className="text-muted-foreground">Rows written since you opened this page:</span>
                    {written.map((w) => <Badge key={`${w.dataset}-${w.delta}`} tone="up" className="num font-normal">{w.dataset} +{w.delta.toLocaleString()}</Badge>)}
                  </div>
                )}
                {st.state === 'INTERRUPTED' && st.lock && (
                  <Notice tone="warn" title="The last run did not finish">
                    Process {st.lock.pid} started {when(st.lock.startedAt)} is no longer running but left its lock behind. The script takes over a lock older than 12 hours by itself; "Run now" also starts when the process is gone.
                  </Notice>
                )}
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                  <Stat label="Steps OK" value={run?.ok ?? 0} />
                  <Stat label="Failed" value={run?.failed ?? 0} tone={run?.failed ? -1 : 0} />
                  <Stat label="Skipped" value={run?.skipped ?? 0} />
                  <Stat label="Steps in this run" value={st.progress.total} sub={running ? `${st.progress.done} done` : undefined} />
                </div>
                {run?.failed ? (
                  <div className="space-y-1">
                    {st.steps.filter((s) => s.status === 'FAILED').map((s) => (
                      <Notice key={s.name} tone="warn" title={s.name}>{s.note || 'failed without a note'}</Notice>
                    ))}
                  </div>
                ) : null}
              </CardBody>
            </Card>

            <Card>
              <CardHeader icon={<CalendarClock />} title="Schedule" subtitle="Windows Task Scheduler jobs on this PC" />
              <CardBody className="space-y-2 text-[12px]">
                {st.tasks.map((t) => (
                  <div key={t.name} className="rounded-md border p-2">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-medium">{t.name}</span>
                      <Badge tone={t.registered ? 'up' : 'warn'}>{t.registered ? t.status || 'Registered' : 'Not registered'}</Badge>
                    </div>
                    {t.registered ? (
                      <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-[11.5px] text-muted-foreground">
                        <dt>Next run</dt><dd className="num">{t.nextRun || '—'}</dd>
                        <dt>Last run</dt><dd className="num">{t.lastRun || '—'}</dd>
                        <dt>Last result</dt><dd>{t.lastResultText || '—'}</dd>
                        {t.command && <><dt>Runs</dt><dd className="truncate font-mono" title={t.command}>{t.command}</dd></>}
                      </dl>
                    ) : (
                      <p className="mt-1 text-[11.5px] text-muted-foreground">{t.note ?? (t.name === 'TrdoMode nightly' ? 'Register it from a PowerShell prompt in the repository folder:' : 'Not found in Task Scheduler.')}</p>
                    )}
                    {!t.registered && t.name === 'TrdoMode nightly' && (
                      <pre className="mt-1 overflow-x-auto rounded bg-muted p-1.5 font-mono text-[10.5px]">powershell -ExecutionPolicy Bypass -File scripts\nightly\register_task.ps1</pre>
                    )}
                  </div>
                ))}
                {!nightly?.registered && <p className="text-[11px] text-muted-foreground">Until the nightly task is registered, the models are refitted only when someone runs the pipeline by hand or from this page.</p>}
              </CardBody>
            </Card>
          </div>

          {/* ------------------------------------------------------------ live data flow */}
          <Card>
            <CardHeader icon={<Workflow />} title="Live data flow" subtitle={running ? 'What is happening inside right now: the running module pulses, its connections move, and the datasets it touches light up. Hover or click a module to see its own connections.' : 'Inputs on the left, modules in run order in the middle, outputs on the right. Hover or click a module to see what it reads and writes.'} />
            <CardBody><FlowGraph steps={st.steps} freshness={st.freshness} stages={st.stages} beat={beat} hot={hot} flash={flash} /></CardBody>
          </Card>

          {/* ------------------------------------------------------------ self-learning memory */}
          <BrainMemory refreshKey={st.steps.filter((s) => s.status === 'OK').length} />

          {/* ------------------------------------------------------------ run now */}
          <Card>
            <CardHeader icon={<Play />} title="Run now" subtitle="Starts scripts/nightly/run_all.ps1 detached from the web server, with these blocks. Nothing here places orders." />
            <CardBody className="flex flex-wrap items-end gap-x-5 gap-y-3 text-[12px]">
              {([
                ['noIngest', 'Market data (ingest)'], ['noPicks', 'Daily picks (7 AI models)'], ['noForecast', 'Forecast + self-learning memory'], ['noScan', 'Decision-engine scan'],
                ['noResearch', 'Research cycle'], ['noStudies', 'ML lab studies'], ['noMonitoring', 'Monitoring'],
              ] as [keyof RunOptions, string][]).map(([k, label]) => (
                <label key={k} className="flex items-center gap-2"><Switch {...flag(k)} disabled={running || starting} /> {label}</label>
              ))}
              <label className="flex items-center gap-2">Research budget
                <Input type="number" min={0} max={500} className="h-7 w-20 text-[12px]" value={opts.researchBudget ?? 60} disabled={running || starting || !!opts.noResearch}
                  onChange={(e) => setOpts((o) => ({ ...o, researchBudget: Math.max(0, Math.min(500, Number(e.target.value) || 0)) }))} />
              </label>
              <label className="flex items-center gap-2"><Switch checked={!!opts.allStudies} onCheckedChange={(v) => setOpts((o) => ({ ...o, allStudies: v }))} disabled={running || starting || !!opts.noStudies} /> All 11 studies (adds deep, synthetic, rl)</label>
              <label className="flex items-center gap-2"><Switch checked={!!opts.force} onCheckedChange={(v) => setOpts((o) => ({ ...o, force: v }))} disabled={running || starting} /> Force on a non-trading day</label>
              <Button size="sm" onClick={() => void start()} disabled={running || starting} title={running ? 'A run is already going' : 'Start the nightly run with these switches'}>
                {starting ? <Loader2 className="animate-spin" /> : <Play />} {running ? 'Running…' : 'Run now'}
              </Button>
              {startMsg && <span className="basis-full text-[11.5px] text-muted-foreground">{startMsg}</span>}
            </CardBody>
          </Card>

          {/* ------------------------------------------------------------ pipeline */}
          <Card>
            <CardHeader icon={<Workflow />} title="Pipeline: modules and data flow" subtitle="Every step in the order the script runs it. Reads → writes is the data flow; the time column compares this run with the median of past runs." />
            <div className="overflow-x-auto">
              <Table>
                <THead>
                  <TR><TH className="w-8" /><TH>Step</TH><TH>Module</TH><TH>Reads</TH><TH>Writes</TH><TH className="text-right">Time</TH><TH>Note</TH></TR>
                </THead>
                <TBody>
                  {groups.length === 0 && <TR><TD colSpan={7} className="py-6 text-center text-muted-foreground">No steps recorded yet.</TD></TR>}
                  {groups.map((g, gi) => (
                    <StageRows key={`${g.key}-${gi}`} label={stageLabel(g.key)} steps={g.steps} />
                  ))}
                </TBody>
              </Table>
            </div>
          </Card>

          {/* ------------------------------------------------------------ freshness */}
          <Card>
            <CardHeader icon={<Database />} title="Data the system holds" subtitle="Latest row of every dataset the pipeline reads or writes, and which steps write and read it." />
            <div className="overflow-x-auto">
              <Table>
                <THead><TR><TH>Dataset</TH><TH>Latest</TH><TH>Detail</TH><TH>Written by</TH><TH>Read by</TH></TR></THead>
                <TBody>
                  {st.freshness.map((f) => (
                    <TR key={f.dataset}>
                      <TD className="font-medium">{f.dataset}</TD>
                      <TD className="num">{when(f.latest)}</TD>
                      <TD className="whitespace-normal text-[11.5px] text-muted-foreground">{f.detail}</TD>
                      <TD><Badge tone="outline" className="font-normal">{f.writtenBy || '—'}</Badge></TD>
                      <TD className="whitespace-normal"><Chips items={f.readBy} tone="muted" /></TD>
                    </TR>
                  ))}
                </TBody>
              </Table>
            </div>
          </Card>

          {/* ------------------------------------------------------------ log + history */}
          <div className="grid gap-3 xl:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
            <Card>
              <CardHeader icon={<ScrollText />} title="Log" subtitle={run?.logPath ? `${run.logPath} · latest run only${running ? ' · refreshing every 3 s' : ''}` : 'No transcript yet'}
                actions={<Button size="xs" variant="outline" onClick={() => setLogOpen((v) => !v)}>{logOpen ? 'Hide' : 'Show'}</Button>} />
              {logOpen && (
                <pre ref={logRef} className="max-h-[420px] overflow-auto whitespace-pre-wrap break-words p-3 font-mono text-[11px] leading-snug text-muted-foreground">
                  {log.length ? log.join('\n') : 'Nothing logged yet.'}
                </pre>
              )}
            </Card>
            <Card>
              <CardHeader title="Past nights" subtitle="From each night's summary.json" />
              <div className="overflow-x-auto">
                <Table>
                  <THead><TR><TH>Date</TH><TH>Result</TH><TH className="text-right">Minutes</TH><TH className="text-right">OK / failed / skipped</TH><TH>Last session</TH></TR></THead>
                  <TBody>
                    {st.history.length === 0 && <TR><TD colSpan={5} className="py-4 text-center text-muted-foreground">No finished run yet.</TD></TR>}
                    {st.history.map((h) => (
                      <TR key={`${h.date}-${h.startedAt}`} title={h.failedSteps.length ? `Failed: ${h.failedSteps.join('; ')}` : undefined}>
                        <TD className="num">{fmtDate(h.date)}{h.startedAt ? <span className="ml-1 text-[10.5px] text-muted-foreground">{h.startedAt.slice(11, 16)}</span> : null}</TD>
                        <TD><Badge tone={h.status === 'DONE' ? 'up' : 'down'}>{h.status === 'DONE' ? 'OK' : `${h.failed} failed`}</Badge></TD>
                        <TD className="num text-right">{h.seconds !== null ? Math.round(h.seconds / 60) : '—'}</TD>
                        <TD className="num text-right">{h.ok ?? '—'} / {h.failed ?? '—'} / {h.skipped ?? '—'}</TD>
                        <TD className="num">{h.lastSession ? fmtDate(h.lastSession) : '—'}</TD>
                      </TR>
                    ))}
                  </TBody>
                </Table>
              </div>
            </Card>
          </div>
        </>
      )}
    </div>
  )
}

function StageRows({ label, steps }: { label: string; steps: HeartbeatStep[] }) {
  return (
    <>
      <TR className="bg-muted/40 hover:bg-muted/40">
        <TD colSpan={7} className="py-1 text-[10.5px] font-semibold uppercase tracking-wide text-muted-foreground">{label}</TD>
      </TR>
      {steps.map((s, i) => {
        const over = s.status === 'RUNNING' && s.typicalSeconds !== null && (s.elapsed ?? 0) > s.typicalSeconds * 1.5
        return (
          <TR key={`${s.name}-${i}`} className={cn(s.status === 'RUNNING' && 'bg-primary/5', s.status === 'PENDING' && 'opacity-60')}>
            <TD><StatusIcon status={s.status} /></TD>
            <TD className="whitespace-normal">
              <div className="font-medium">{s.name}</div>
              {s.what && <div className="max-w-[420px] text-[11px] text-muted-foreground">{s.what}</div>}
            </TD>
            <TD className="font-mono text-[11px]">{s.module || '—'}</TD>
            <TD className="max-w-[260px] whitespace-normal"><Chips items={s.reads} tone="muted" /></TD>
            <TD className="max-w-[260px] whitespace-normal"><Chips items={s.writes} tone="outline" /></TD>
            <TD className={cn('num text-right text-[11.5px]', over && 'text-warn')} title={s.typicalSeconds !== null ? `Median of past runs: ${dur(s.typicalSeconds)}` : undefined}>
              {s.status === 'RUNNING' ? `${dur(s.elapsed)}${s.typicalSeconds !== null ? ` / ~${dur(s.typicalSeconds)}` : ''}` : s.status === 'PENDING' ? (s.typicalSeconds !== null ? `~${dur(s.typicalSeconds)}` : '—') : dur(s.seconds)}
            </TD>
            <TD className={cn('max-w-[260px] truncate text-[11px]', s.status === 'FAILED' ? 'text-down' : 'text-muted-foreground')} title={s.note || s.lastLine}>
              {s.status === 'RUNNING' ? s.lastLine : s.note}
            </TD>
          </TR>
        )
      })}
    </>
  )
}
