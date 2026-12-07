// Quant Lab → Next session: for every stock, what the next session looks like from today's close,
// with the measured record of past calls shown next to every number. Nothing here is a promise:
// the headline accuracy is computed from stored forecasts after their next session closed.
import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { useNavigate } from 'react-router-dom'
import { Ban, CandlestickChart, CheckCircle2, Download, ExternalLink, Play, RefreshCw, XCircle } from 'lucide-react'
import { Badge, Card, CardBody, CardHeader, Segmented, Select } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { Table, TBody, TD, TH, THead, TR } from '@/components/ui/table'
import { EmptyState, LoadingState, Notice, Stat } from '@/components/common'
import { ApiError } from '@/api/client'
import { quantApi, type ConfidenceBin, type ForecastCall, type ForecastDetail, type ForecastList, type ForecastRow, type ForecastRun, type ForecastSummary, type ForecastTier, type FundamentalsSummary, type PlanRule, type WalkForwardSummary } from '@/api/quant'
import { useAppStore } from '@/store/useAppStore'
import { cn, fmtCompact, fmtDate, fmtDateTimeIST, fmtMoney, fmtNum } from '@/lib/utils'

const pct = (v: number | null | undefined, d = 1, signed = false) => (v === null || v === undefined || !Number.isFinite(v) ? '—' : `${signed && v > 0 ? '+' : ''}${(v * 100).toFixed(d)}%`)
const num = (v: number | null | undefined, d = 2) => (v === null || v === undefined || !Number.isFinite(v) ? '—' : v.toFixed(d))
const ci = (c: [number | null, number | null] | null | undefined, d = 0) => (c && c[0] !== null && c[1] !== null ? `${pct(c[0], d)}–${pct(c[1], d)}` : '—')
const errMsg = (e: unknown) => (e instanceof ApiError ? e.message : (e as Error)?.message ?? 'Request failed')
const money = (v: number | null | undefined, currency: string) => (v === null || v === undefined ? '—' : currency === 'INR' ? `₹${(v / 1e7).toLocaleString('en-IN', { maximumFractionDigits: 0 })} cr` : `${currency} ${fmtCompact(v)}`)

// ---------------------------------------------------------------------------- report download
// The report is the table as filtered on screen, one row per stock, written as a UTF-8 CSV (with
// BOM so Excel reads the ₹ and non-ASCII names). Numbers are raw so a spreadsheet can compute on them;
// percentages are written as percent values (56.3 means 56.3%).
const pctCell = (v: number | null | undefined, d = 1) => (v === null || v === undefined || !Number.isFinite(v) ? '' : (v * 100).toFixed(d))
const csvCell = (v: unknown) => {
  if (v === null || v === undefined) return ''
  const s = typeof v === 'number' ? (Number.isFinite(v) ? String(v) : '') : String(v)
  return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s
}
const REPORT_COLUMNS: [string, (r: ForecastRow) => unknown][] = [
  ['Symbol', (r) => r.symbol],
  ['Name', (r) => r.name],
  ['Sector', (r) => r.sector],
  ['As of', (r) => r.asOf],
  ['Next session', (r) => r.nextSession],
  ['Close', (r) => r.close],
  ['P(up) %', (r) => pctCell(r.probUp)],
  ['Edge %', (r) => pctCell(r.edge, 2)],
  ['Call', (r) => r.call],
  ['Tier', (r) => (r.call === 'WAIT' ? '' : r.tier)],
  ['Direction', (r) => r.direction],
  ['Expected open', (r) => r.levels?.expectedOpen],
  ['Expected close', (r) => r.levels?.expectedClose],
  ['Close 80% low', (r) => r.levels?.closeRange80[0]],
  ['Close 80% high', (r) => r.levels?.closeRange80[1]],
  ['Open 80% low', (r) => r.levels?.openRange80[0]],
  ['Open 80% high', (r) => r.levels?.openRange80[1]],
  ['Entry', (r) => r.levels?.entry],
  ['Stop', (r) => r.levels?.stop],
  ['Target', (r) => r.levels?.target],
  ['Risk %', (r) => pctCell(r.levels?.riskPct, 2)],
  ['Reward %', (r) => pctCell(r.levels?.rewardPct, 2)],
  ['Quantity', (r) => r.sizing?.quantity],
  ['Capital required', (r) => r.sizing?.capitalRequired],
  ['Max planned loss', (r) => r.sizing?.maxPlannedLoss],
  ['Sizing note', (r) => r.sizing?.note],
  ['Stock record: direction right %', (r) => pctCell(r.evaluation?.hitRate)],
  ['Stock record: sessions', (r) => r.evaluation?.sessions],
  ['Flags', (r) => (r.flags ?? []).map((f) => f.text).join(' | ')],
  ['Fundamental cautions', (r) => (r.fundamentalCautions ?? []).join(' | ')],
  ['Fundamental strengths', (r) => (r.fundamentalStrengths ?? []).join(' | ')],
  ['Scheduled events', (r) => (r.events ?? []).map((e) => `${e.date} ${e.name}`).join(' | ')],
  ['News headlines (3d)', (r) => r.newsCount],
  ['Explanation', (r) => r.explanation],
  ['Actual close', (r) => r.outcome?.close],
  ['Actual return %', (r) => pctCell(r.outcome?.return, 2)],
  ['Direction correct', (r) => (r.outcome ? (r.outcome.correct ? 'yes' : 'no') : '')],
  ['Plan exit', (r) => r.outcome?.planExit],
  ['Plan net return %', (r) => pctCell(r.outcome?.planNetReturn, 2)],
]
function downloadCsv(name: string, header: string[], body: unknown[][]) {
  const csv = '\ufeff' + [header, ...body].map((r) => r.map(csvCell).join(',')).join('\r\n')
  const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }))
  const a = document.createElement('a')
  a.href = url
  a.download = name
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function CallBadge({ call, tier }: { call: ForecastCall; tier?: ForecastTier }) {
  const tone = call === 'BUY' ? 'up' : call === 'AVOID' ? 'down' : 'muted'
  return (
    <span className="inline-flex items-center gap-1">
      <Badge tone={tone}>{call}</Badge>
      {tier && call !== 'WAIT' && <Badge tone={tier === 'HIGH' ? 'primary' : 'outline'}>{tier.toLowerCase()}</Badge>}
    </span>
  )
}

function Row({ k, v, className }: { k: ReactNode; v: ReactNode; className?: string }) {
  return (
    <div className={cn('flex items-start justify-between gap-3 border-b border-border/50 py-1 text-[12px] last:border-0', className)}>
      <span className="shrink-0 text-muted-foreground">{k}</span>
      <span className="num text-right">{v}</span>
    </div>
  )
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div>
      <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">{title}</div>
      {children}
    </div>
  )
}

// ---------------------------------------------------------------------------- measured record
function RecordStrip({ s }: { s: ForecastSummary }) {
  if (!s.resolved) {
    return <Notice tone="info" title="No scored forecasts yet">{s.note} Every forecast stored today is scored automatically after its next session closes; the record then appears here.</Notice>
  }
  const buy = s.buyCalls
  return (
    <Card>
      <CardHeader title="Measured record" subtitle={`${s.resolved.toLocaleString()} forecasts scored against the realised next session · ${s.pending} waiting for their session to close. This is the only accuracy figure that counts; no method gives 90%.`} />
      <CardBody className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        <Stat label="Direction right" value={pct(s.hitRate, 1)} sub={`95% CI ${ci(s.hitRateCI)} · always-up guess ${pct(s.baseRate, 1)}`} />
        <Stat label="Brier skill" value={pct(s.skill, 1, true)} sub={`Brier ${num(s.brier, 4)} vs base ${num(s.brierBase, 4)}`} tone={s.skill && s.skill > 0 ? 1 : -1} />
        <Stat label="80% range covered" value={pct(s.coverage80, 0)} sub="target ≈ 80%" />
        <Stat label="BUY calls" value={buy?.n ?? 0} sub={buy?.n ? `direction right ${pct(buy.directionHitRate, 0)} · ${buy.filled} filled` : 'none yet'} />
        <Stat label="BUY plan, net per fill" value={pct(buy?.avgNetReturn, 2, true)} sub={buy?.filled ? `win rate ${pct(buy.winRate, 0)} (${ci(buy.winRateCI)}) · intraday charges` : '—'} tone={buy?.avgNetReturn ? (buy.avgNetReturn > 0 ? 1 : -1) : 0} />
        <Stat label="AVOID calls" value={s.avoidCalls?.n ?? 0} sub={s.avoidCalls?.n ? `next-session avg ${pct(s.avoidCalls.avgNextReturn, 2, true)}` : 'none yet'} />
        <Stat label="WAIT calls" value={s.waitCalls?.n ?? 0} sub={s.waitCalls?.n ? `avg move ±${pct(s.waitCalls.avgAbsReturn, 2)} · ${pct(s.waitCalls.coverage80, 0)} inside range` : 'none yet'} />
        {s.byTier && Object.keys(s.byTier).length > 0 && (
          <div className="col-span-full text-[11.5px] text-muted-foreground">
            By confidence tier: {Object.entries(s.byTier).map(([t, v]) => `${t.toLowerCase()} ${pct(v.hitRate, 0)} (${ci(v.hitRateCI)}, n=${v.n})`).join(' · ')}
            {s.note && <> · {s.note}</>}
          </div>
        )}
      </CardBody>
    </Card>
  )
}

// ---------------------------------------------------------------------------- accuracy by confidence · plan grid
function ConfidenceTable({ bins, title, sub }: { bins: ConfidenceBin[]; title: string; sub: string }) {
  const shown = bins.filter((b) => b.n > 0)
  if (!shown.length) return null
  return (
    <div>
      <div className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">{title}</div>
      <div className="mb-1 text-[11px] text-muted-foreground">{sub}</div>
      <Table>
        <THead><TR><TH>Confidence</TH><TH className="text-right">Calls</TH><TH className="text-right">Share</TH><TH className="text-right">Direction right</TH><TH className="text-right">95% CI</TH></TR></THead>
        <TBody>
          {shown.map((b) => (
            <TR key={b.bin}>
              <TD>{b.bin.replace('-', ' – ').replace('1.00', '1.00')}</TD>
              <TD className="num text-right">{b.n.toLocaleString()}</TD>
              <TD className="num text-right">{b.share !== undefined ? pct(b.share, 0) : '—'}</TD>
              <TD className={cn('num text-right', (b.hitRate ?? 0) > 0.55 ? 'text-up' : '')}>{pct(b.hitRate, 1)}</TD>
              <TD className="num text-right text-muted-foreground">{ci(b.hitRateCI, 0)}</TD>
            </TR>
          ))}
        </TBody>
      </Table>
    </div>
  )
}

function PlanGridTable({ grid, title }: { grid: PlanRule[]; title: string }) {
  if (!grid.some((g) => g.filled > 0)) return null
  return (
    <div>
      <div className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">{title}</div>
      <div className="mb-1 text-[11px] text-muted-foreground">Every rule on the same UP calls, net of intraday charges. A higher hit rate comes from a smaller target and a wider stop; read it together with the net return, never alone.</div>
      <Table>
        <THead><TR><TH>Rule</TH><TH className="text-right">Filled</TH><TH className="text-right">Hit rate</TH><TH className="text-right">Stops / targets</TH><TH className="text-right">Net per fill</TH><TH className="text-right">Total net</TH></TR></THead>
        <TBody>
          {grid.map((g) => (
            <TR key={g.rule} className={g.rule === 't75_s10' ? 'bg-accent/40' : ''}>
              <TD className="text-[11.5px]">{g.label}</TD>
              <TD className="num text-right">{g.filled.toLocaleString()}</TD>
              <TD className="num text-right">{pct(g.winRate, 1)} <span className="text-muted-foreground">{ci(g.winRateCI, 0)}</span></TD>
              <TD className="num text-right">{g.stops} / {g.targets}</TD>
              <TD className={cn('num text-right', (g.avgNetReturn ?? 0) > 0 ? 'text-up' : 'text-down')}>{pct(g.avgNetReturn, 3, true)}</TD>
              <TD className={cn('num text-right', g.sumNet > 0 ? 'text-up' : 'text-down')}>{pct(g.sumNet, 1, true)}</TD>
            </TR>
          ))}
        </TBody>
      </Table>
    </div>
  )
}

function EvidencePanel({ wf, live }: { wf: WalkForwardSummary; live: ForecastSummary }) {
  if (!wf.stocks) return null
  return (
    <Card>
      <CardHeader title="How far can accuracy be pushed, and at what price" subtitle={`Walk-forward evidence pooled over ${wf.stocks} stocks and ${(wf.sessions ?? 0).toLocaleString()} stock-sessions (as of ${wf.asOf ? fmtDate(wf.asOf) : '—'}). The live counterpart fills in as stored forecasts are scored.`} />
      <CardBody className="grid gap-4 lg:grid-cols-2">
        <ConfidenceTable bins={wf.byConfidence ?? []} title="Accuracy by confidence (walk-forward)" sub="Acting only on the strongest calls is the one honest way to raise a hit rate. The share column shows how few sessions qualify." />
        {live.byConfidence && live.byConfidence.some((b) => b.n > 0) ? (
          <ConfidenceTable bins={live.byConfidence} title="Accuracy by confidence (live, scored forecasts)" sub={`${live.resolved.toLocaleString()} stored forecasts scored after their session closed.`} />
        ) : <Notice tone="info" title="Live accuracy by confidence">Appears once stored forecasts have been scored (after the next session closes).</Notice>}
        <div className="lg:col-span-2"><PlanGridTable grid={wf.planGrid ?? []} title="Plan rule design: hit rate versus profit (walk-forward)" /></div>
      </CardBody>
    </Card>
  )
}

// ---------------------------------------------------------------------------- run progress
// Shown while a forecast run is queued or computing (started here with "Compute now" or by the nightly
// script): stocks done out of total, the stock being fitted, percent, and a time-left estimate from the
// run's own pace. The panel polls the run every 3 s, so this re-renders with every update.
function RunProgress({ run }: { run: ForecastRun }) {
  const done = run.progress?.done ?? 0
  const total = run.progress?.total ?? 0
  const queued = run.status === 'QUEUED' || !total
  const share = queued ? 0 : Math.min(1, done / total)
  const scope = run.universe === 'all' ? 'full universe' : 'app stocks'
  let left = ''
  if (!queued && run.startedAt && done >= 5 && done < total) {
    const elapsed = (Date.now() - new Date(run.startedAt).getTime()) / 1000
    const remaining = (elapsed / done) * (total - done)
    if (Number.isFinite(remaining) && remaining > 0) left = remaining < 90 ? `about ${Math.max(5, Math.round(remaining / 5) * 5)} s left` : `about ${Math.round(remaining / 60)} min left`
  }
  return (
    <div className="mx-3 mb-1 mt-2" role="progressbar" aria-label="Forecast run progress" aria-valuemin={0} aria-valuemax={total || 100} aria-valuenow={queued ? undefined : done} aria-valuetext={queued ? 'Queued' : `${done} of ${total} stocks`}>
      <div className="flex items-center justify-between gap-3 text-[11px] text-muted-foreground">
        <span className="truncate">
          {queued ? `Forecast queued (${scope})…` : <>Computing the {scope}: <span className="num text-foreground">{done.toLocaleString()}/{total.toLocaleString()}</span> stocks{run.progress?.symbol ? ` · ${run.progress.symbol}` : ''}</>}
        </span>
        {!queued && <span className="num shrink-0">{Math.round(share * 100)}%{left ? ` · ${left}` : ''}</span>}
      </div>
      <div className="mt-1 h-1.5 overflow-hidden rounded bg-muted">
        <div className={cn('h-1.5 rounded bg-primary transition-all duration-500', queued && 'w-full animate-pulse opacity-40')} style={queued ? undefined : { width: `${Math.max(1, share * 100)}%` }} />
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------- main panel
const CONF_OPTIONS = [{ value: '0.5', label: 'Any' }, { value: '0.55', label: '≥ 55%' }, { value: '0.6', label: '≥ 60%' }, { value: '0.65', label: '≥ 65%' }, { value: '0.7', label: '≥ 70%' }]

export default function NextSession({ market }: { market: string }) {
  const [universe, setUniverse] = useState<'app' | 'all'>('app')
  const [filter, setFilter] = useState<'all' | 'calls' | 'buy'>('all')
  const [minConf, setMinConf] = useState('0.5')
  const [asOf, setAsOf] = useState<string | undefined>(undefined)
  const [data, setData] = useState<ForecastList | null>(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const [run, setRun] = useState<ForecastRun | null>(null)
  const [sel, setSel] = useState<string | null>(null)

  const load = useCallback(() => {
    setBusy(true)
    setErr('')
    return quantApi.forecast(market, universe, asOf)
      .then((r) => { setData(r); setRun(r.run); setSel((s) => (s && r.results.some((x) => x.symbol === s) ? s : r.results[0]?.symbol ?? null)) })
      .catch((e) => setErr(errMsg(e)))
      .finally(() => setBusy(false))
  }, [market, universe, asOf])
  useEffect(() => { load() }, [load])

  const running = run?.status === 'RUNNING' || run?.status === 'QUEUED'
  useEffect(() => {
    if (!running) return
    const t = setInterval(() => {
      quantApi.forecastRuns(market).then((rs) => {
        const latest = rs[0]
        if (!latest) return
        setRun(latest)
        if (latest.status === 'DONE' || latest.status === 'FAILED') load()
      }).catch(() => undefined)
    }, 3000)
    return () => clearInterval(t)
  }, [running, market, load])

  const compute = () => {
    setErr('')
    quantApi.startForecast(market, universe).then(setRun).catch((e) => setErr(errMsg(e)))
  }

  const conf = Number(minConf)
  const rows = (data?.results ?? []).filter((r) => (filter === 'all' || (filter === 'calls' ? r.call !== 'WAIT' : r.call === 'BUY')) && Math.max(r.probUp, 1 - r.probUp) >= conf)
  const counts = (data?.results ?? []).reduce((a, r) => ({ ...a, [r.call]: (a[r.call] ?? 0) + 1 }), {} as Record<string, number>)
  const selected = data?.results.find((r) => r.symbol === sel) ?? null

  const downloadReport = () => {
    if (!data || !rows.length) return
    const scope = universe === 'app' ? 'app-stocks' : 'full-universe'
    const which = filter === 'all' ? '' : filter === 'calls' ? '-buy-avoid' : '-buy-only'
    const minimum = conf > 0.5 ? `-conf${Math.round(conf * 100)}` : ''
    downloadCsv(`trdomode-next-session-${data.asOf ?? 'latest'}-${scope}${which}${minimum}.csv`, REPORT_COLUMNS.map(([h]) => h), rows.map((r) => REPORT_COLUMNS.map(([, f]) => f(r))))
  }

  return (
    <div className="space-y-3">
      <Notice tone="info">
        Forecast, not advice. Each stock's next-session probability and price range come from an ensemble of models fitted on its own history (nearest neighbours, ridge, lasso, logistic, regime buckets, boosted trees); every call is scored after the session closes and the record is shown here.
        Fundamentals, news and scheduled events are shown as context and caution flags, not as promises.
      </Notice>
      {data?.killSwitch && <Notice tone="warn">Kill switch is on (Risk limits): prices and calls are shown, but no position size is issued until it is turned off.</Notice>}
      {err && <Notice tone="warn">{err}</Notice>}
      {data && <RecordStrip s={data.summary} />}
      {data && <EvidencePanel wf={data.walkForward} live={data.summary} />}
      <div className="grid gap-3 xl:grid-cols-[minmax(0,1fr)_minmax(0,540px)]">
        <Card>
          <CardHeader
            title={data?.asOf ? `From the ${fmtDate(data.asOf)} close → ${data.nextSession ? fmtDate(data.nextSession) : 'next session'}` : 'Next session'}
            subtitle={data ? `${data.results.length} stocks · ${counts.BUY ?? 0} buy · ${counts.AVOID ?? 0} avoid · ${counts.WAIT ?? 0} wait${run?.finishedAt ? ` · computed ${fmtDateTimeIST(run.finishedAt)}` : ''}` : 'Loading'}
            actions={<>
              <Segmented size="xs" value={universe} onChange={setUniverse} disabled={busy} options={[{ value: 'app', label: 'App stocks' }, { value: 'all', label: 'Full universe', title: 'Every stock the nightly run forecast' }]} />
              <Segmented size="xs" value={filter} onChange={setFilter} options={[{ value: 'all', label: 'All' }, { value: 'calls', label: 'Buy / avoid' }, { value: 'buy', label: 'Buy only' }]} />
              <Select value={minConf} onChange={(e) => setMinConf(e.target.value)} className="h-7 text-[11px]" aria-label="Minimum confidence" title="Show only calls whose P(up) or P(down) is at least this">
                {CONF_OPTIONS.map((o) => <option key={o.value} value={o.value}>Confidence {o.label}</option>)}
              </Select>
              {data && data.sessions.length > 1 && (
                <Select value={asOf ?? data.asOf ?? ''} onChange={(e) => setAsOf(e.target.value || undefined)} className="h-7 text-[11px]" aria-label="Session">
                  {data.sessions.map((d) => <option key={d} value={d}>{fmtDate(d)}</option>)}
                </Select>
              )}
              {data?.isAdmin && (
                <Button size="xs" variant="outline" onClick={compute} disabled={running} title="Forecast the latest completed session for this universe now (the nightly run does this automatically)">
                  <Play /> {running ? `Computing ${run?.progress?.done ?? 0}/${run?.progress?.total ?? '…'}${run?.progress?.total ? ` · ${Math.round(((run.progress.done ?? 0) / run.progress.total) * 100)}%` : ''}` : 'Compute now'}
                </Button>
              )}
              <Button size="xs" variant="outline" onClick={downloadReport} disabled={!rows.length} title={rows.length ? `Download the ${rows.length} rows shown (current universe, filter and confidence) as a CSV file that opens in Excel` : 'Nothing to download for this filter'}>
                <Download /> Download report
              </Button>
              <Button size="xs" variant="ghost" onClick={load} disabled={busy}><RefreshCw className={cn(busy && 'animate-spin')} /></Button>
            </>}
          />
          {running && run && <RunProgress run={run} />}
          {run?.status === 'FAILED' && <Notice tone="warn" className="m-3" title="Last forecast run failed">{run.error}</Notice>}
          {!data || (busy && !data.results.length) ? <LoadingState rows={6} /> : data.results.length === 0 ? (
            <EmptyState icon={<Ban />} title="No forecasts stored yet" description={data.isAdmin ? 'Press "Compute now" for the app stocks, or run `manage.py forecast_next_session` after the daily ingest for the full universe.' : 'The nightly run stores a forecast for every stock after the close. Nothing has been computed yet.'} />
          ) : rows.length === 0 ? (
            <EmptyState icon={<Ban />} title="Nothing matches this filter" description={conf > 0.5 ? 'No stock reaches that confidence for the next session. Lower the confidence filter, or accept that nothing qualifies today.' : 'Every stock is WAIT for the next session: the edge is below 5% or a caution flag blocks the call. That is a valid answer.'} />
          ) : (
            <div className="overflow-x-auto">
              <Table>
                <THead>
                  <TR>
                    <TH>Stock</TH><TH className="text-right">Close</TH><TH className="text-right">Exp. open</TH>
                    <TH className="text-right">Exp. close (80% range)</TH><TH className="text-right">Entry / Stop / Target</TH><TH className="text-right">Qty</TH><TH className="text-right">Stock record</TH><TH>Flags</TH>
                    <TH>Call</TH><TH className="text-right">P(up)</TH>
                  </TR>
                </THead>
                <TBody>
                  {rows.map((r) => (
                    <TR key={r.symbol} className={cn('cursor-pointer', sel === r.symbol && 'bg-accent/60')} onClick={() => setSel(r.symbol)}>
                      <TD className="font-medium">{r.symbol}{r.outcome && <span className="ml-1" title={`Realised ${pct(r.outcome.return, 2, true)}`}>{r.outcome.correct ? <CheckCircle2 className="inline size-3 text-up" /> : <XCircle className="inline size-3 text-down" />}</span>}</TD>
                      <TD className="num text-right">{fmtNum(r.close)}</TD>
                      <TD className="num text-right">{r.levels ? fmtNum(r.levels.expectedOpen) : '—'}</TD>
                      <TD className="num text-right">{r.levels ? <>{fmtNum(r.levels.expectedClose)} <span className="text-[10.5px] text-muted-foreground">{fmtNum(r.levels.closeRange80[0])}–{fmtNum(r.levels.closeRange80[1])}</span></> : '—'}</TD>
                      <TD className="num text-right text-[11.5px]">{r.levels ? `${fmtNum(r.levels.entry)} / ${fmtNum(r.levels.stop)} / ${fmtNum(r.levels.target)}` : '—'}</TD>
                      <TD className="num text-right">{r.call === 'BUY' ? (r.sizing?.quantity ?? <span title={r.sizing?.note}>—</span>) : '—'}</TD>
                      <TD className="num text-right text-[11.5px]" title={r.evaluation ? `Walk-forward ${r.evaluation.from} → ${r.evaluation.to}: ${pct(r.evaluation.hitRate, 0)} right (${ci(r.evaluation.hitRateCI)}), base ${pct(r.evaluation.baseHitRate, 0)}, Brier skill ${pct(r.evaluation.skill, 1, true)}` : ''}>
                        {r.evaluation ? <>{pct(r.evaluation.hitRate, 0)} <span className="text-muted-foreground">n={r.evaluation.sessions}</span></> : '—'}
                      </TD>
                      <TD className="max-w-[220px] truncate text-[11px] text-muted-foreground" title={r.flags.map((f) => f.text).join(' ')}>{r.flags.length ? r.flags.map((f) => f.code.replace(/_/g, ' ').toLowerCase()).join(', ') : r.tierBasis}</TD>
                      <TD><CallBadge call={r.call} tier={r.tier} /></TD>
                      <TD className={cn('num text-right', r.probUp >= 0.55 ? 'text-up' : r.probUp <= 0.45 ? 'text-down' : '')}>{pct(r.probUp, 0)}</TD>
                    </TR>
                  ))}
                </TBody>
              </Table>
            </div>
          )}
        </Card>
        {selected ? <Detail row={selected} modelLabels={data?.modelLabels ?? {}} /> : <Card><EmptyState title="Select a stock" /></Card>}
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------- detail card
function Detail({ row, modelLabels }: { row: ForecastRow; modelLabels: Record<string, string> }) {
  const navigate = useNavigate()
  const selectSymbol = useAppStore((s) => s.selectSymbol)
  const [d, setD] = useState<ForecastDetail | null>(null)
  const [err, setErr] = useState('')
  useEffect(() => {
    setD(null)
    setErr('')
    quantApi.forecastDetail(row.symbol).then(setD).catch((e) => setErr(errMsg(e)))
  }, [row.symbol, row.id])
  const lv = row.levels
  const ev = row.evaluation
  const sz = row.sizing
  const fund = d?.context.fundamentals ?? null
  return (
    <Card className="h-fit">
      <CardHeader
        title={<span className="inline-flex items-center gap-2">{row.symbol} <CallBadge call={row.call} tier={row.tier} /> <span className="text-[11px] font-normal text-muted-foreground">{row.direction === 'UP' ? '▲' : '▼'} next session {fmtDate(row.nextSession)}</span></span>}
        subtitle={`${row.name ?? ''} · ${row.sector ?? ''} · from the ${fmtDate(row.asOf)} close ${fmtNum(row.close)}`}
        actions={row.call === 'BUY' && <Button size="xs" variant="outline" onClick={() => { selectSymbol(row.symbol); navigate('/trade') }}><CandlestickChart /> Paper trade</Button>}
      />
      <CardBody className="space-y-3">
        <p className={cn('rounded-md p-2 text-[12px] leading-relaxed', row.call === 'BUY' ? 'bg-up/10' : row.call === 'AVOID' ? 'bg-down/10' : 'bg-muted/50')}>{row.explanation}</p>
        {row.outcome && (
          <Notice tone={row.outcome.correct ? 'info' : 'warn'} title={`Realised on ${row.outcome.date ? fmtDate(row.outcome.date) : 'next session'}: ${pct(row.outcome.return, 2, true)} (${row.outcome.correct ? 'direction right' : 'direction wrong'})`}>
            Open {fmtNum(row.outcome.open)} · high {fmtNum(row.outcome.high)} · low {fmtNum(row.outcome.low)} · close {fmtNum(row.outcome.close)} · {row.outcome.insideRange ? 'inside' : 'outside'} the 80% range
            {row.call === 'BUY' && <> · plan {row.outcome.planFilled ? `${row.outcome.planExit} exit, net ${pct(row.outcome.planNetReturn, 2, true)}` : 'not filled'}</>}
          </Notice>
        )}
        {lv && (
          <Section title="Tomorrow's prices (from similar sessions)">
            <Row k="Expected open" v={<>{fmtNum(lv.expectedOpen)} <span className="text-muted-foreground">80% {fmtNum(lv.openRange80[0])}–{fmtNum(lv.openRange80[1])}</span></>} />
            <Row k="Expected close" v={<>{fmtNum(lv.expectedClose)} <span className="text-muted-foreground">80% {fmtNum(lv.closeRange80[0])}–{fmtNum(lv.closeRange80[1])}</span></>} />
            <Row k="P(close above today's)" v={<span className={row.probUp >= 0.5 ? 'text-up' : 'text-down'}>{pct(row.probUp, 1)} <span className="text-muted-foreground">edge {pct(row.edge, 1, true)}</span></span>} />
            {row.models && (
              <Row k="By model" v={<span className="inline-flex flex-wrap justify-end gap-1">{Object.entries(row.models).map(([k, m]) => <Badge key={k} tone="outline" title={`${modelLabels[k] ?? k}: median ${pct(m.median, 2, true)}, 80% ${pct(m.p10, 1)}–${pct(m.p90, 1)}, n=${m.n}`}>{modelLabels[k] ?? k} {pct(m.probUp, 0)}</Badge>)}</span>} />
            )}
          </Section>
        )}
        {lv && (
          <Section title="One-session plan (limit near the open, exit at close unless a level is hit)">
            <Row k="Entry (limit)" v={fmtNum(lv.entry)} />
            <Row k="Stop" v={<>{fmtNum(lv.stop)} <span className="text-muted-foreground">−{pct(lv.riskPct, 2)} · 10% of similar sessions traded below</span></>} />
            <Row k="Target" v={<>{fmtNum(lv.target)} <span className="text-muted-foreground">+{pct(lv.rewardPct, 2)} · 25% of similar sessions traded above</span></>} />
            {row.call === 'BUY' && (sz?.quantity ? <>
              <Row k="Quantity (your risk limits)" v={`${sz.quantity} (limit: ${sz.binding})`} />
              <Row k="Capital required" v={fmtMoney(sz.capitalRequired ?? 0)} />
              <Row k="Maximum planned loss" v={<span className="text-down">{fmtMoney(sz.maxPlannedLoss ?? 0)} ({sz.riskPerTradePct}% of equity)</span>} />
            </> : <Row k="Quantity" v={<span className="text-[11px] text-muted-foreground">{sz?.note ?? 'Only BUY calls are sized.'}</span>} />)}
            {row.call !== 'BUY' && <Row k="Quantity" v={<span className="text-[11px] text-muted-foreground">{row.call === 'AVOID' ? 'No short selling: AVOID means do not buy.' : 'WAIT calls are not sized.'}</span>} />}
          </Section>
        )}
        {ev && (
          <Section title={`This stock's walk-forward record (${ev.sessions} sessions, ${fmtDate(ev.from)} → ${fmtDate(ev.to)})`}>
            <Row k="Direction right" v={<>{pct(ev.hitRate, 1)} <span className="text-muted-foreground">95% CI {ci(ev.hitRateCI)} · base {pct(ev.baseHitRate, 1)}</span></>} />
            <Row k="Brier skill" v={<span className={(ev.skill ?? 0) > 0 ? 'text-up' : 'text-down'}>{pct(ev.skill, 1, true)} <span className="text-muted-foreground">({num(ev.brier, 4)} vs {num(ev.brierBase, 4)})</span></span>} />
            <Row k="80% range covered / MAE" v={`${pct(ev.coverage80, 0)} / ${pct(ev.mae, 2)}`} />
            <Row k="UP calls → plan" v={ev.plan.filled ? <>{ev.plan.calls} calls, {ev.plan.filled} filled, won {pct(ev.plan.winRate, 0)} <span className="text-muted-foreground">({ci(ev.plan.winRateCI)})</span>, avg net <span className={(ev.plan.avgNetReturn ?? 0) > 0 ? 'text-up' : 'text-down'}>{pct(ev.plan.avgNetReturn, 2, true)}</span></> : `${ev.plan.calls} calls, none filled`} />
            <Row k="Plan exits" v={`${ev.plan.targets} target · ${ev.plan.stops} stop · ${ev.plan.filled - ev.plan.targets - ev.plan.stops} at close`} />
            <Row k="DOWN calls" v={ev.downCalls ? `${ev.downCalls} · next-session avg ${pct(ev.downCallsAvgReturn, 2, true)}` : 'none'} />
            {d?.folds && <Row k="By 30-session block" v={d.folds.map((f) => pct(f.hitRate, 0)).join(' · ')} />}
            {ev.byConfidence && <Row k="By confidence" v={ev.byConfidence.filter((b) => b.n > 0).map((b) => `${b.bin}: ${pct(b.hitRate, 0)} (n=${b.n})`).join(' · ')} />}
            {ev.byModel && <Row k="Direction right, by model" v={Object.entries(ev.byModel).map(([k, v]) => `${modelLabels[k] ?? k} ${pct(v.hitRate, 0)}`).join(' · ')} />}
          </Section>
        )}
        {ev?.planGrid && <PlanGridTable grid={ev.planGrid} title={`Plan rule design for ${row.symbol} (walk-forward)`} />}
        {row.flags.length > 0 && (
          <Section title="Caution flags">
            <ul className="list-disc space-y-0.5 pl-4 text-[11.5px]">{row.flags.map((f) => <li key={f.code}><span className={cn('font-medium', f.blocks ? 'text-down' : f.downgrades ? 'text-warn' : '')}>{f.code.replace(/_/g, ' ').toLowerCase()}</span> — {f.text}</li>)}</ul>
          </Section>
        )}
        {row.tierBasis && <p className="text-[11.5px] text-muted-foreground">Confidence tier: {row.tier.toLowerCase()} — {row.tierBasis}</p>}
        {err && <Notice tone="warn">{err}</Notice>}
        {d ? <>
          <Fundamentals f={fund} />
          {d.context.news.length > 0 && (
            <Section title={`News (${d.context.newsCount} headlines in the last 3 days)`}>
              <ul className="space-y-1 text-[11.5px]">
                {d.context.news.map((n) => (
                  <li key={n.url} className="flex items-start gap-2">
                    <Badge tone={n.sentiment === 'positive' ? 'up' : n.sentiment === 'negative' ? 'down' : 'muted'}>{n.sentiment}</Badge>
                    <a href={n.url} target="_blank" rel="noreferrer" className="hover:underline">{n.headline} <ExternalLink className="inline size-3" /></a>
                    <span className="shrink-0 text-muted-foreground">{n.source} · {n.category}</span>
                  </li>
                ))}
              </ul>
            </Section>
          )}
          {d.context.events.length > 0 && <Section title="Scheduled events"><ul className="list-disc pl-4 text-[11.5px]">{d.context.events.map((e) => <li key={`${e.date}${e.name}`}>{fmtDate(e.date)} · {e.name} ({e.kind})</li>)}</ul></Section>}
          {d.features && (
            <details className="text-[11px] text-muted-foreground">
              <summary className="cursor-pointer">Features on the {fmtDate(row.asOf)} close ({Object.keys(d.features).length})</summary>
              <div className="mt-1 grid grid-cols-2 gap-x-4">
                {Object.entries(d.features).map(([k, v]) => <Row key={k} k={d.featureLabels[k] ?? k} v={k === 'dow' ? ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'][Math.round(v)] : k === 'streak' ? v.toFixed(0) : k === 'rsi14' ? (v * 100).toFixed(0) : Math.abs(v) < 5 ? pct(v, 2, true) : v.toFixed(2)} />)}
              </div>
            </details>
          )}
          {d.history.length > 1 && (
            <Section title={`Past forecasts for ${row.symbol} (${d.record.scored} scored${d.record.scored ? `, ${pct(d.record.hitRate, 0)} right, 95% CI ${ci(d.record.hitRateCI)}` : ''})`}>
              <Table>
                <THead><TR><TH>Session</TH><TH>Call</TH><TH className="text-right">P(up)</TH><TH className="text-right">Close</TH><TH className="text-right">Realised</TH><TH className="text-right">Plan</TH></TR></THead>
                <TBody>
                  {d.history.slice(0, 15).map((h) => (
                    <TR key={h.asOf}>
                      <TD>{fmtDate(h.asOf)}</TD><TD><CallBadge call={h.call} tier={h.tier} /></TD><TD className="num text-right">{pct(h.probUp, 0)}</TD><TD className="num text-right">{fmtNum(h.close)}</TD>
                      <TD className={cn('num text-right', h.outcome ? (h.outcome.correct ? 'text-up' : 'text-down') : '')}>{h.outcome ? pct(h.outcome.return, 2, true) : 'pending'}</TD>
                      <TD className="num text-right">{h.outcome && h.call === 'BUY' ? (h.outcome.planFilled ? pct(h.outcome.planNetReturn, 2, true) : 'no fill') : '—'}</TD>
                    </TR>
                  ))}
                </TBody>
              </Table>
            </Section>
          )}
        </> : !err && <LoadingState rows={2} label="Loading context" />}
      </CardBody>
    </Card>
  )
}

// ---------------------------------------------------------------------------- fundamentals
function Fundamentals({ f }: { f: FundamentalsSummary | null }) {
  if (!f) return <Section title="Company fundamentals"><p className="text-[11.5px] text-muted-foreground">No statements stored for this company yet (run `manage.py ingest_fundamentals`).</p></Section>
  const q = f.latestQuarter
  const r = f.ratios
  const g = f.growth
  const cur = f.currency
  return (
    <Section title={`Company fundamentals (quarter ended ${q ? fmtDate(String(q.periodEnd)) : '—'}, ${f.quartersStored} quarters stored)`}>
      {f.resultsPending && <Notice tone="warn" className="mb-1">Results for the quarter ended {fmtDate(f.resultsPending.quarterEnd)} are {f.resultsPending.overdue ? 'overdue' : 'pending'} (due by {fmtDate(f.resultsPending.dueBy)}).</Notice>}
      <div className="grid grid-cols-2 gap-x-4">
        <Row k="Revenue (quarter)" v={<>{money(q?.totalRevenue as number | null, cur)} <span className="text-muted-foreground">YoY {pct(g.revenueYoY, 0, true)}</span></>} />
        <Row k="Net income (quarter)" v={<>{money(q?.netIncome as number | null, cur)} <span className="text-muted-foreground">YoY {pct(g.netIncomeYoY, 0, true)}</span></>} />
        <Row k="Net / operating margin" v={`${pct(r.netMargin, 1)} / ${pct(r.operatingMargin, 1)}`} />
        <Row k="Return on equity (TTM)" v={pct(r.roeTTM, 1)} />
        <Row k="Debt / equity" v={num(r.debtToEquity, 2)} />
        <Row k="Net debt / EBITDA" v={num(r.netDebtToEbitdaTTM, 2)} />
        <Row k="Interest cover" v={num(r.interestCoverage, 1)} />
        <Row k="Current ratio" v={num(r.currentRatio, 2)} />
        <Row k="P/E · P/B" v={`${num(r.pe, 1)} · ${num(r.pb, 2)}`} />
        <Row k="Cash · total debt" v={`${money(q?.cashAndCashEquivalents as number | null, cur)} · ${money(q?.totalDebt as number | null, cur)}`} />
      </div>
      {(f.cautions.length > 0 || f.strengths.length > 0) && (
        <ul className="mt-1 space-y-0.5 text-[11.5px]">
          {f.cautions.map((c) => <li key={c} className="text-warn">⚠ {c}</li>)}
          {f.strengths.map((s) => <li key={s} className="text-up">✓ {s}</li>)}
        </ul>
      )}
      <p className="mt-1 text-[10.5px] text-muted-foreground">{f.source} · fetched {fmtDateTimeIST(f.fetchedAt)}. Balance sheets describe what you would own; they do not predict the next session.</p>
    </Section>
  )
}
