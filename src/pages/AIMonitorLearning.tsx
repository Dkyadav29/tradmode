// AI Model Monitoring -> Tomorrow plan (Super Admin only; the server enforces it).
// The self-learning loop of apps/quant/learning: tomorrow's entry / stop-loss / take-profit per stock, the plan's self-verification
// after its session (achieved or not, how far above the target or how much lost, and why from the tape), and the memory the next
// plan learns from. An edited plan Excel can be uploaded back: it is stored, verified after the session and learned from like any other.
import { useCallback, useEffect, useRef, useState } from 'react'
import { Download, Play, RefreshCw, Upload } from 'lucide-react'
import { Badge, Card, CardBody, CardHeader, Field, Select } from '@/components/ui/primitives'
import { EmptyState, LoadingState, Notice, Stat } from '@/components/common'
import { Button } from '@/components/ui/button'
import { cn, fmtNum, fmtPct } from '@/lib/utils'
import { learningExport, learningRun, learningState, learningUpload, type LearningRow, type LearningState, type LearningUploadResult } from '@/api/aimonitor'

const STATUS: Record<string, { label: string; tone: 'up' | 'down' | 'warn' | 'muted' }> = {
  TARGET: { label: 'Target hit', tone: 'up' },
  STOP: { label: 'Stop hit', tone: 'down' },
  OPEN: { label: 'Closed, neither', tone: 'warn' },
  NOT_FILLED: { label: 'Not filled', tone: 'muted' },
  NO_TRADES: { label: 'No trades', tone: 'muted' },
  NO_QUOTE: { label: 'No quote', tone: 'muted' },
}
const spct = (x: number | null | undefined, d = 2) => (x === null || x === undefined ? '—' : fmtPct(x, d))
const upct = (x: number | null | undefined, d = 0) => (x === null || x === undefined ? '—' : fmtPct(x, d, false))
const num = (x: number | null | undefined) => (x === null || x === undefined ? '—' : fmtNum(x))
const signed = (x: number | null | undefined) => cn('num whitespace-nowrap px-2 py-1 text-right', x !== null && x !== undefined && (x > 0 ? 'text-up' : x < 0 ? 'text-down' : ''))

export function TomorrowPlan() {
  const [session, setSession] = useState<string>('')
  const [state, setState] = useState<LearningState | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [forecast, setForecast] = useState(false)
  const [upload, setUpload] = useState<LearningUploadResult | null>(null)
  const [uploading, setUploading] = useState(false)
  const fileRef = useRef<HTMLInputElement | null>(null)
  const timer = useRef<number | null>(null)

  const load = useCallback(async (s?: string) => {
    try {
      const st = await learningState(s || undefined)
      setState(st)
      setSession(st.session)
      setError(null)
      return st
    } catch (e) {
      setError((e as Error).message)
      return null
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  // Poll while the loop runs; when it finishes, show the session it worked on.
  const jobStatus = state?.job.status
  useEffect(() => {
    if (jobStatus !== 'RUNNING') {
      if (timer.current) window.clearInterval(timer.current)
      timer.current = null
      return
    }
    timer.current = window.setInterval(() => {
      void (async () => {
        const st = await load(session)
        if (st && st.job.status !== 'RUNNING' && st.job.session && st.job.session !== st.session) await load(st.job.session)
      })()
    }, 3000)
    return () => {
      if (timer.current) window.clearInterval(timer.current)
    }
  }, [jobStatus, session, load])

  const run = async (verifyOnly = false) => {
    setBusy(true)
    setError(null)
    setUpload(null)
    try {
      await learningRun({ forecast, verifyOnly })
      await load(session)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  const doExport = async () => {
    setExporting(true)
    try {
      await learningExport(session)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setExporting(false)
    }
  }
  const onFile = async (f: File | null) => {
    if (!f) return
    setUploading(true)
    setError(null)
    try {
      const r = await learningUpload(f, session || undefined)
      setUpload(r)
      await load(r.session)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setUploading(false)
      if (fileRef.current) fileRef.current.value = ''
    }
  }

  const job = state?.job
  const running = job?.status === 'RUNNING'
  const plan = state?.plan ?? null
  const mem = state?.memory
  const options: { session: string; label: string }[] = state
    ? [
        ...(state.sessions.some((s) => s.session === state.nextSession) ? [] : [{ session: state.nextSession, label: `${state.nextSession} · next session, no plan yet` }]),
        ...state.sessions.map((s) => ({
          session: s.session,
          label: `${s.session} · ${s.plans} plans${s.verified ? ` · verified: ${s.target} target, ${s.stop} stop, ${s.closed} closed, ${s.notFilled} not filled` : ' · not verified yet'}${s.uploaded ? ` · ${s.uploaded} uploaded` : ''}`,
        })),
      ]
    : []
  if (state && !options.some((o) => o.session === state.session)) options.unshift({ session: state.session, label: `${state.session} · no plan stored` })

  return (
    <div className="space-y-3 p-3">
      <form
        className="flex flex-wrap items-end gap-2"
        onSubmit={(e) => {
          e.preventDefault()
          void load(session)
        }}
      >
        <Field label="Plan for session" className="w-[26rem] max-w-full">
          <Select
            value={session}
            onChange={(e) => {
              setSession(e.target.value)
              void load(e.target.value)
            }}
          >
            {options.map((o) => (
              <option key={o.session} value={o.session}>{o.label}</option>
            ))}
          </Select>
        </Field>
        <Button type="submit" size="sm" variant="outline" disabled={busy}><RefreshCw className={cn(running && 'animate-spin')} /> Refresh</Button>
        <Button type="button" size="sm" onClick={() => void run(false)} disabled={busy || running}><Play /> {running ? 'Running…' : 'Run: verify, learn, plan tomorrow'}</Button>
        <Button type="button" size="sm" variant="outline" onClick={() => void run(true)} disabled={busy || running}>Verify only</Button>
        <label className="flex h-8 items-center gap-1.5 text-[12px] text-muted-foreground">
          <input type="checkbox" className="accent-primary" checked={forecast} onChange={(e) => setForecast(e.target.checked)} /> make the forecast first if tomorrow has none
        </label>
        <Button type="button" size="sm" variant="outline" onClick={() => void doExport()} disabled={exporting || !state?.hasExcel}><Download /> Excel</Button>
        <Button type="button" size="sm" variant="outline" onClick={() => fileRef.current?.click()} disabled={uploading || running}><Upload /> {uploading ? 'Uploading…' : 'Upload plan Excel'}</Button>
        <input ref={fileRef} type="file" accept=".xlsx,.csv" className="hidden" onChange={(e) => void onFile(e.target.files?.[0] ?? null)} />
        {job?.status === 'FAILED' && <Badge tone="down" title={job.error ?? ''}>Last run failed</Badge>}
      </form>

      {error && <Notice tone="warn">{error}</Notice>}
      {running && (
        <Notice tone="info" title={job?.mode === 'verify' ? 'Verifying the stored plans' : 'Verifying, learning, planning'}>
          <div className="space-y-0.5 text-[11.5px]">
            {(job?.log ?? []).length ? (job?.log ?? []).map((l, i) => <p key={i}>{l}</p>) : <p>Fetching the sessions' 1-minute bars for every stored plan (about half a minute per session)…</p>}
          </div>
        </Notice>
      )}
      {!running && job?.status === 'DONE' && (job.log?.length ?? 0) > 0 && (
        <Notice tone="ai" title={`Last run (${job.startedBy ?? 'system'}, ${job.finishedAt ? new Date(job.finishedAt).toLocaleString() : ''})`}>
          <div className="space-y-0.5 text-[11.5px]">{job.log.map((l, i) => <p key={i}>{l}</p>)}</div>
        </Notice>
      )}
      {job?.status === 'FAILED' && job.error && <Notice tone="warn" title="The last run failed">{job.error}</Notice>}
      {upload && (
        <Notice tone={upload.errors.length ? 'warn' : 'ai'} title={`Upload ${upload.filename}: session ${upload.session}`}>
          <p className="text-[12px]">
            {upload.rows} rows read · {upload.added} added · {upload.updated} changed · {upload.unchanged} unchanged · {upload.skipped} skipped.
            {upload.job ? ' The loop is verifying and rewriting the Excel.' : ''}
          </p>
          {upload.errors.length > 0 && <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[11.5px]">{upload.errors.map((e, i) => <li key={i}>{e}</li>)}</ul>}
        </Notice>
      )}

      {!state && !error && <LoadingState label="Loading" rows={3} />}

      {state && mem && (
        <Card>
          <CardHeader
            title={`Memory before ${state.session}`}
            subtitle={`${mem.plans} past BUY plans (${mem.lessons} verified lessons + ${mem.inherited} scored forecasts from before the memory) over ${mem.sessions} session${mem.sessions === 1 ? '' : 's'}. Nothing is ever deleted.`}
          />
          <CardBody className="grid gap-3 text-[12px] sm:grid-cols-3 lg:grid-cols-6">
            <Stat label="Filled plans" value={mem.filled} sub={`${mem.notFilled} never filled`} />
            <Stat label="Win rate" value={upct(mem.winRate)} sub={mem.winCI[0] === null ? undefined : `95% CI ${upct(mem.winCI[0])}–${upct(mem.winCI[1])}`} tone={mem.winRate === null ? undefined : mem.winRate > 0.5 ? 1 : -1} />
            <Stat label="Net per filled plan" value={spct(mem.avgNet)} sub={mem.netSum === null ? undefined : `sum ${spct(mem.netSum)}`} tone={mem.avgNet === null ? undefined : mem.avgNet > 0 ? 1 : -1} />
            <Stat label="Target first" value={mem.targetFirst} tone={mem.targetFirst ? 1 : undefined} />
            <Stat label="Stop first" value={mem.stopFirst} tone={mem.stopFirst ? -1 : undefined} />
            <Stat label="Best point vs planned reward" value={upct(mem.mfeRatioMedian)} sub="median" />
          </CardBody>
          <CardBody className="space-y-1 border-t pt-2 text-[11.5px] leading-snug text-muted-foreground">
            <p>
              {mem.rulesActive ? (
                <Badge tone="ai">Rules active</Badge>
              ) : (
                <Badge tone="muted">Rules waiting: need {mem.rules.minGlobalN} filled plans over {mem.rules.minSessions} sessions (have {mem.filled} over {mem.sessions})</Badge>
              )}{' '}
              {mem.stocksWithRecord > 0 && <Badge tone="outline">{mem.stocksWithRecord} stock{mem.stocksWithRecord === 1 ? '' : 's'} with an own record</Badge>}
            </p>
            {state.rules.map((r, i) => <p key={i}>{r}</p>)}
          </CardBody>
        </Card>
      )}

      {state && !plan && !running && (
        <EmptyState
          title={`No plan stored for ${state.session}`}
          description={
            state.session === state.nextSession
              ? 'Press "Run" to make tomorrow\'s plan from the stored forecast (tick "make the forecast first" when the nightly forecast has not run yet), or upload a plan Excel.'
              : 'Pick another session, or upload a plan Excel for this one.'
          }
        />
      )}

      {plan && (
        <Card>
          <CardHeader
            title={`Plan for ${plan.session} (from the ${plan.asOf} close)`}
            subtitle={
              plan.verified
                ? `${plan.verified} of ${plan.rows.length} plans verified against the session's 1-minute bars. Status follows the bars in order; "Closed, neither" = filled, neither stop nor target traded, out at the close.`
                : `${plan.rows.length} plans; verified automatically after the session closes (nightly run, or "Run" / "Verify only" here). Download the Excel, edit Entry / Stop loss / Take profit / Call, upload it back; set Call to WAIT to drop a stock.`
            }
          />
          <PlanTable rows={plan.rows} />
        </Card>
      )}

      {state && state.sessions.length > 0 && (
        <Card>
          <CardHeader title="Sessions in the memory" subtitle="Every plan published so far and how it ended." />
          <div className="overflow-x-auto">
            <table className="w-full text-[12px]">
              <thead>
                <tr className="border-b text-left text-[11px] text-muted-foreground">
                  {['Session', 'Plans', 'BUY', 'Verified', 'Target hit', 'Stop hit', 'Closed, neither', 'Not filled', 'Uploaded', 'Excel'].map((h) => <th key={h} className="whitespace-nowrap px-2 py-2">{h}</th>)}
                </tr>
              </thead>
              <tbody>
                {state.sessions.map((s) => (
                  <tr key={s.session} className={cn('border-b last:border-0', s.session === state.session && 'bg-muted/40')}>
                    <td className="px-2 py-1"><button type="button" className="font-medium underline-offset-2 hover:underline" onClick={() => { setSession(s.session); void load(s.session) }}>{s.session}</button></td>
                    <td className="num px-2 py-1 text-right">{s.plans}</td>
                    <td className="num px-2 py-1 text-right">{s.buy}</td>
                    <td className="num px-2 py-1 text-right">{s.verified}</td>
                    <td className={cn('num px-2 py-1 text-right', s.target && 'text-up')}>{s.target}</td>
                    <td className={cn('num px-2 py-1 text-right', s.stop && 'text-down')}>{s.stop}</td>
                    <td className="num px-2 py-1 text-right">{s.closed}</td>
                    <td className="num px-2 py-1 text-right">{s.notFilled}</td>
                    <td className="num px-2 py-1 text-right">{s.uploaded}</td>
                    <td className="px-2 py-1">{s.hasExcel ? 'yes' : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}
    </div>
  )
}

function StatusBadge({ s }: { s: string }) {
  const m = STATUS[s] ?? { label: s, tone: 'muted' as const }
  return <Badge tone={m.tone}>{m.label}</Badge>
}

function PlanTable({ rows }: { rows: LearningRow[] }) {
  if (!rows.length) return <EmptyState title="No BUY plan for this session" description="The forecaster said WAIT or AVOID on every stock." />
  const verified = rows.some((r) => r.outcome)
  const heads = ['Stock', 'Call', 'Prev close', 'Entry', 'Stop loss', 'Take profit', 'Risk', 'Reward', 'Model levels', 'Stock record', 'What the memory changed']
  if (verified) heads.push('Status', 'Fill', 'Exit', 'Net', 'Above target', 'Worst', 'Close vs fill', 'Why (data only)')
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-[12px]">
        <thead>
          <tr className="border-b text-left text-[11px] text-muted-foreground">
            {heads.map((h) => <th key={h} className="whitespace-nowrap px-2 py-2">{h}</th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => {
            const o = r.outcome
            const changed = r.modelEntry !== r.entry || r.modelStop !== r.stop || r.modelTarget !== r.target
            return (
              <tr key={r.symbol} className="border-b align-top last:border-0">
                <td className="whitespace-nowrap px-2 py-1 font-medium" title={r.name}>
                  {r.symbol}
                  <div className="text-[10px] font-normal text-muted-foreground">{r.tier || '—'} · P(up) {upct(r.probUp)}</div>
                </td>
                <td className="whitespace-nowrap px-2 py-1">
                  <Badge tone={r.call === 'BUY' ? 'up' : 'muted'}>{r.call}</Badge>
                  {r.source === 'upload' && <div className="mt-0.5"><Badge tone="outline">uploaded</Badge></div>}
                  {r.call !== r.modelCall && r.modelCall !== 'NONE' && <div className="text-[10px] text-muted-foreground">model: {r.modelCall}</div>}
                </td>
                <td className="num px-2 py-1 text-right">{num(r.prevClose)}</td>
                <td className="num px-2 py-1 text-right font-medium">{num(r.entry)}</td>
                <td className="num px-2 py-1 text-right text-down">{num(r.stop)}</td>
                <td className="num px-2 py-1 text-right text-up">{num(r.target)}</td>
                <td className="num px-2 py-1 text-right">{upct(r.riskPct, 1)}</td>
                <td className="num px-2 py-1 text-right">{upct(r.rewardPct, 1)}</td>
                <td className={cn('num whitespace-nowrap px-2 py-1 text-right text-[11px]', changed ? 'text-muted-foreground line-through decoration-muted-foreground/60' : 'text-muted-foreground')} title="Entry / stop / target as the model gave them">
                  {num(r.modelEntry)} / {num(r.modelStop)} / {num(r.modelTarget)}
                </td>
                <td className="whitespace-nowrap px-2 py-1 text-[11px] text-muted-foreground">
                  {r.stockRecord && r.stockRecord.filled ? <>{r.stockRecord.filled} filled · win {upct(r.stockRecord.winRate)} · net {spct(r.stockRecord.avgNet)}</> : 'no past plan'}
                </td>
                <td className="min-w-[20rem] px-2 py-1 text-[11.5px] leading-snug">{r.notes.join(' ')}</td>
                {verified && (
                  <>
                    <td className="whitespace-nowrap px-2 py-1">{o ? <StatusBadge s={o.status} /> : <Badge tone="muted">pending</Badge>}</td>
                    <td className="num whitespace-nowrap px-2 py-1 text-right">{o?.fillPx == null ? '—' : <>{num(o.fillPx)}<div className="text-[10px] text-muted-foreground">{o.features?.fillTime ?? ''}</div></>}</td>
                    <td className="num whitespace-nowrap px-2 py-1 text-right">{o?.exitPx == null ? '—' : <>{num(o.exitPx)}<div className="text-[10px] text-muted-foreground">{o.features?.exitTime ?? ''}</div></>}</td>
                    <td className={signed(o?.netPct)}>{spct(o?.netPct)}</td>
                    <td className={signed(o?.aboveTargetPct)}>{spct(o?.aboveTargetPct)}</td>
                    <td className={signed(o?.worstPct)}>{spct(o?.worstPct)}</td>
                    <td className={signed(o?.closeVsFillPct)}>{spct(o?.closeVsFillPct)}</td>
                    <td className="min-w-[28rem] px-2 py-1 text-[11.5px] leading-snug">{o?.reasons.join(' ') ?? ''}</td>
                  </>
                )}
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}
