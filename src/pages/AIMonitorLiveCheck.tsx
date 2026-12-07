// AI Model Monitoring -> Live picks check (Super Admin only; the server enforces it).
// Runs apps/quant/live_tracker for a session and shows: which stocks the system said to BUY, at what prices,
// whether each price was reached, how far above the target it went or how much it lost, and why (from the tape).
import { useCallback, useEffect, useRef, useState } from 'react'
import { Download, Play, RefreshCw } from 'lucide-react'
import { Badge, Card, CardBody, CardHeader, Field, Input } from '@/components/ui/primitives'
import { EmptyState, LoadingState, Notice, Stat } from '@/components/common'
import { Button } from '@/components/ui/button'
import { cn, fmtNum, fmtPct } from '@/lib/utils'
import { liveCheckExport, liveCheckStart, liveCheckState, type LiveCheckPlan, type LiveCheckState, type LiveCheckStatus } from '@/api/aimonitor'

const STATUS: Record<LiveCheckStatus, { label: string; tone: 'up' | 'down' | 'warn' | 'muted' | 'primary' }> = {
  TARGET: { label: 'Target hit', tone: 'up' },
  STOP: { label: 'Stop hit', tone: 'down' },
  OPEN: { label: 'Open', tone: 'warn' },
  RUNNING: { label: 'Running', tone: 'warn' },
  NOT_FILLED: { label: 'Not filled', tone: 'muted' },
  NO_TRADES: { label: 'No trades yet', tone: 'muted' },
  NO_QUOTE: { label: 'No quote', tone: 'muted' },
}
const spct = (x: number | null | undefined, d = 2) => (x === null || x === undefined ? '—' : fmtPct(x, d))
const num = (x: number | null | undefined) => (x === null || x === undefined ? '—' : fmtNum(x))
const signed = (x: number | null | undefined) => cn('num whitespace-nowrap px-2 py-1 text-right', x !== null && x !== undefined && (x > 0 ? 'text-up' : x < 0 ? 'text-down' : ''))
const todayIso = () => new Date().toISOString().slice(0, 10)

export function LiveCheck() {
  const [date, setDate] = useState<string>(todayIso())
  const [state, setState] = useState<LiveCheckState | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [exporting, setExporting] = useState(false)
  const timer = useRef<number | null>(null)

  const load = useCallback(async (d: string) => {
    try {
      const s = await liveCheckState(d)
      setState(s)
      setError(null)
      return s
    } catch (e) {
      setError((e as Error).message)
      return null
    }
  }, [])

  // First load: the server's default session (today when it is a trading day, else the last completed one).
  useEffect(() => {
    void (async () => {
      const s = await load(date)
      if (s && s.defaultSession !== date && !s.report) {
        setDate(s.defaultSession)
        await load(s.defaultSession)
      }
    })()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // Poll while a run is in progress for the shown session.
  useEffect(() => {
    const running = state?.job.status === 'RUNNING'
    if (!running) {
      if (timer.current) window.clearInterval(timer.current)
      timer.current = null
      return
    }
    timer.current = window.setInterval(() => void load(date), 3000)
    return () => {
      if (timer.current) window.clearInterval(timer.current)
    }
  }, [state?.job.status, date, load])

  const run = async () => {
    setBusy(true)
    setError(null)
    try {
      await liveCheckStart(date)
      await load(date)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  const doExport = async () => {
    setExporting(true)
    try {
      await liveCheckExport(date)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setExporting(false)
    }
  }

  const job = state?.job
  const running = job?.status === 'RUNNING'
  const report = state?.report ?? null
  const sum = report?.context.summary

  return (
    <div className="space-y-3 p-3">
      <form
        className="flex flex-wrap items-end gap-2"
        onSubmit={(e) => {
          e.preventDefault()
          void load(date)
        }}
      >
        <Field label="Session" className="w-40">
          <Input type="date" value={date} max={todayIso()} onChange={(e) => setDate(e.target.value)} />
        </Field>
        <Button type="submit" size="sm" variant="outline" disabled={busy}><RefreshCw className={cn(running && 'animate-spin')} /> Show saved</Button>
        <Button type="button" size="sm" onClick={() => void run()} disabled={busy || running || !state?.isTradingDay}>
          <Play /> {running ? 'Running…' : report ? 'Run check again' : 'Run check'}
        </Button>
        <Button type="button" size="sm" variant="outline" onClick={() => void doExport()} disabled={exporting || !state?.hasExcel}><Download /> Excel</Button>
        {state && !state.isTradingDay && <Badge tone="muted">Not a trading day</Badge>}
        {state && <Badge tone={state.marketState === 'OPEN' ? 'up' : 'muted'}>Market {state.marketState.toLowerCase().replace('_', '-')}</Badge>}
        {job?.status === 'FAILED' && <Badge tone="down" title={job.error ?? ''}>Last run failed</Badge>}
      </form>
      {error && <Notice tone="warn">{error}</Notice>}
      {running && <Notice tone="info" title="Checking prices">Fetching the session's 1-minute bars for every tracked stock and the indices (about half a minute). The table refreshes by itself.</Notice>}
      {job?.status === 'FAILED' && job.error && <Notice tone="warn" title="The last run failed">{job.error}</Notice>}

      {!state && !error && <LoadingState label="Loading" rows={3} />}
      {state && !report && !running && (
        <EmptyState
          title={`No check saved for ${state.session}`}
          description={state.isTradingDay ? 'Press "Run check" to compare the plans made the evening before with the prices of this session.' : 'Pick a trading day.'}
        />
      )}

      {report && sum && (
        <>
          <Card>
            <CardHeader
              title={`Session ${report.session}${report.final ? ' — final' : ' — live'}`}
              subtitle={`Plans made from the ${report.asOf} close. Prices as of ${report.generatedLocal} from ${report.priceSource}.`}
            />
            <CardBody className="grid gap-3 text-[12px] sm:grid-cols-3 lg:grid-cols-6">
              <Stat label="BUY plans" value={sum.plans} />
              <Stat label="Target hit" value={sum.target} tone={sum.target ? 1 : undefined} />
              <Stat label="Stop hit" value={sum.stop} tone={sum.stop ? -1 : undefined} />
              <Stat label={report.final ? 'Closed without either' : 'Still open'} value={sum.open} />
              <Stat label="Not filled" value={sum.notFilled} />
              <Stat label="Net per filled plan" value={spct(sum.netAvg)} sub={sum.netSum === null ? undefined : `sum ${spct(sum.netSum)} over ${sum.filled}`} tone={sum.netAvg === null ? undefined : sum.netAvg > 0 ? 1 : -1} />
            </CardBody>
            <CardBody className="space-y-1 border-t pt-2 text-[11.5px] leading-snug text-muted-foreground">
              {(report.lines ?? []).map((l, i) => <p key={i}>{l}</p>)}
            </CardBody>
          </Card>

          <Card>
            <CardHeader title="Next-session BUY plans" subtitle="One-session plan from the previous close: limit entry, stop, target. Status follows the 1-minute bars in order." />
            <PlansTable rows={report.plans} final={report.final} />
          </Card>

          {report.swing.length > 0 && (
            <Card>
              <CardHeader title={`AI model swing picks (from the ${report.swingAsOf} close, ${report.swingHorizon}-session horizon)`} subtitle="First touch of stop or target over the sessions since; progress is measured from the entry close." />
              <SwingTable rows={report.swing} />
            </Card>
          )}
        </>
      )}
    </div>
  )
}

function StatusBadge({ s }: { s: LiveCheckStatus }) {
  const m = STATUS[s] ?? { label: s, tone: 'muted' as const }
  return <Badge tone={m.tone}>{m.label}</Badge>
}

function PlansTable({ rows, final }: { rows: LiveCheckPlan[]; final: boolean }) {
  if (!rows.length) return <EmptyState title="No BUY plan for this session" description="The forecaster said WAIT or AVOID on every stock." />
  const heads = ['Stock', 'Entry', 'Stop', 'Target', 'Open', 'High', 'Low', final ? 'Close' : 'Last', 'Day', 'Status', 'Fill', 'Exit', 'Net', 'Above target', 'Worst', 'Close vs fill', 'Scorer', 'Why']
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-[12px]">
        <thead>
          <tr className="border-b text-left text-[11px] text-muted-foreground">
            {heads.map((h) => <th key={h} className="whitespace-nowrap px-2 py-2">{h}</th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.symbol} className="border-b align-top last:border-0">
              <td className="whitespace-nowrap px-2 py-1 font-medium" title={r.name}>{r.symbol}<div className="text-[10px] font-normal text-muted-foreground">{r.tier} · P(up) {r.probUp === null ? '—' : fmtPct(r.probUp, 0, false)}</div></td>
              <td className="num px-2 py-1 text-right">{num(r.entry)}</td>
              <td className="num px-2 py-1 text-right">{num(r.stop)}</td>
              <td className="num px-2 py-1 text-right">{num(r.target)}</td>
              <td className="num px-2 py-1 text-right">{num(r.open)}</td>
              <td className="num px-2 py-1 text-right">{num(r.high)}</td>
              <td className="num px-2 py-1 text-right">{num(r.low)}</td>
              <td className="num px-2 py-1 text-right font-medium">{num(r.last)}</td>
              <td className={signed(r.dayPct)}>{spct(r.dayPct, 1)}</td>
              <td className="whitespace-nowrap px-2 py-1"><StatusBadge s={r.status} /></td>
              <td className="num whitespace-nowrap px-2 py-1 text-right">{r.fillPx === null ? '—' : <>{num(r.fillPx)}<div className="text-[10px] text-muted-foreground">{r.fillTime ?? ''}</div></>}</td>
              <td className="num whitespace-nowrap px-2 py-1 text-right">{r.exitPx === null ? '—' : <>{num(r.exitPx)}<div className="text-[10px] text-muted-foreground">{r.exitTime ?? ''}</div></>}</td>
              <td className={signed(r.netPct)}>{spct(r.netPct)}</td>
              <td className={signed(r.aboveTargetPct)}>{spct(r.aboveTargetPct)}</td>
              <td className={signed(r.worstPct)}>{spct(r.worstPct)}</td>
              <td className={signed(r.closeVsFillPct)}>{spct(r.closeVsFillPct)}</td>
              <td className="whitespace-nowrap px-2 py-1 text-muted-foreground">{r.scorerOutcome ?? '—'}</td>
              <td className="min-w-[28rem] px-2 py-1 text-[11.5px] leading-snug">{r.reasons.join(' ')}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function SwingTable({ rows }: { rows: LiveCheckPlan[] }) {
  const heads = ['Stock', 'Entry', 'Stop', 'Target', 'Last', 'Day', 'Since entry', 'Best', 'Worst', 'To target', 'Session', 'Status', 'Why']
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-[12px]">
        <thead>
          <tr className="border-b text-left text-[11px] text-muted-foreground">
            {heads.map((h) => <th key={h} className="whitespace-nowrap px-2 py-2">{h}</th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.symbol} className="border-b align-top last:border-0">
              <td className="whitespace-nowrap px-2 py-1 font-medium" title={r.name}>{r.symbol}</td>
              <td className="num px-2 py-1 text-right">{num(r.entry)}</td>
              <td className="num px-2 py-1 text-right">{num(r.stop)}</td>
              <td className="num px-2 py-1 text-right">{num(r.target)}</td>
              <td className="num px-2 py-1 text-right font-medium">{num(r.last)}</td>
              <td className={signed(r.dayPct)}>{spct(r.dayPct, 1)}</td>
              <td className={signed(r.grossPct)}>{spct(r.grossPct)}</td>
              <td className={signed(r.bestPct)}>{spct(r.bestPct)}</td>
              <td className={signed(r.worstPct)}>{spct(r.worstPct)}</td>
              <td className={signed(r.toTargetPct)}>{spct(r.toTargetPct)}</td>
              <td className="num whitespace-nowrap px-2 py-1 text-right">{r.sessionN ?? '—'}{r.touchedOn ? <div className="text-[10px] text-muted-foreground">{r.touchedOn}</div> : null}</td>
              <td className="whitespace-nowrap px-2 py-1"><StatusBadge s={r.status} /></td>
              <td className="min-w-[24rem] px-2 py-1 text-[11.5px] leading-snug">{r.reasons.join(' ')}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
