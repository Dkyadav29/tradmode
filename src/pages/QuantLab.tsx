import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { useNavigate } from 'react-router-dom'
import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { Ban, CandlestickChart, CheckCircle2, FlaskConical, Play, RefreshCw, RotateCcw, ShieldAlert, XCircle } from 'lucide-react'
import { Badge, Card, CardBody, CardHeader, Field, Input, Segmented } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { Table, TBody, TD, TH, THead, TR } from '@/components/ui/table'
import { Tabs, TabsContent, TabsList, TabsTrigger, Switch } from '@/components/ui/overlays'
import { EmptyState, LoadingState, Notice, PageHeader, Stat } from '@/components/common'
import { ApiError } from '@/api/client'
import { quantApi, type Allocation, type Calibration, type DecisionOut, type ExperimentFull, type ExperimentRow, type Overview, type Regime, type RiskProfile, type Run, type StrategyVersion } from '@/api/quant'
import { useAppStore } from '@/store/useAppStore'
import { useChartTheme } from '@/hooks/useChartTheme'
import { cn, fmtDate, fmtDateTimeIST, fmtMoney, fmtNum } from '@/lib/utils'
import NextSession from '@/components/quant/NextSession'
import MLLab from '@/components/quant/MLLab'

const pct = (v: number | null | undefined, d = 1) => (v === null || v === undefined || !Number.isFinite(v) ? '—' : `${(v * 100).toFixed(d)}%`)
const num = (v: number | null | undefined, d = 2) => (v === null || v === undefined || !Number.isFinite(v) ? '—' : v.toFixed(d))
const errMsg = (e: unknown) => (e instanceof ApiError ? e.message : (e as Error)?.message ?? 'Request failed')

function SignalBadge({ s }: { s: string }) {
  if (s === 'BUY') return <Badge tone="up">BUY</Badge>
  if (s === 'SELL') return <Badge tone="down">SELL</Badge>
  return <Badge tone="muted">WAIT</Badge>
}

function RegimeBadge({ r }: { r?: Regime | null }) {
  if (!r) return <span className="text-muted-foreground">—</span>
  const tone = r.primary.includes('BULL') ? 'up' : r.primary.includes('BEAR') ? 'down' : 'muted'
  return (
    <span className="inline-flex flex-wrap items-center gap-1">
      <Badge tone={tone}>{r.label ?? r.primary}</Badge>
      {(r.flagLabels ?? []).map((f) => <Badge key={f} tone="outline">{f}</Badge>)}
    </span>
  )
}

export default function QuantLab() {
  const market = useAppStore((s) => s.market)
  const [ov, setOv] = useState<Overview | null>(null)
  const [err, setErr] = useState('')
  const load = useCallback(() => quantApi.overview(market).then(setOv).catch((e) => setErr(errMsg(e))), [market])
  useEffect(() => { load() }, [load])

  const active = ov?.strategies.filter((s) => s.status === 'ACTIVE').length ?? 0
  const pending = ov?.strategies.filter((s) => s.status === 'PENDING').length ?? 0
  return (
    <div className="space-y-3">
      <PageHeader
        title="Quant Lab"
        description="Generates strategy hypotheses, backtests them with real costs, validates them out of sample and only then lets approved strategies produce signals. It says WAIT whenever the evidence is not good enough."
        badges={<Badge tone="ai"><FlaskConical /> Research · analysis only</Badge>}
      />
      <Notice tone="warn">Signals here are research output, not investment advice. The engine never places orders — use a plan on the Manual Trading page (paper) and confirm every order yourself.</Notice>
      {err && <Notice tone="warn" title="Could not load Quant Lab">{err}</Notice>}
      {ov && (
        <Card>
          <CardBody className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
            <Stat label="Market regime" value={<RegimeBadge r={ov.marketRegime} />} sub={ov.benchmark ?? 'no benchmark'} />
            <Stat label="Experiments run" value={ov.experiments.total} sub={`of ${ov.searchSpace.toLocaleString()} in the search space`} />
            <Stat label="Validated" value={ov.experiments.validated} sub={`${ov.experiments.rejected} rejected (kept on record)`} />
            <Stat label="Active strategies" value={active} sub={pending ? `${pending} awaiting approval` : 'approved by an admin'} />
            <Stat label="Live orders" value="Off" sub="Analysis mode only" />
            <Stat label="Last research run" value={ov.runs[0] ? ov.runs[0].status : '—'} sub={ov.runs[0] ? fmtDateTimeIST(ov.runs[0].createdAt) : 'none yet'} />
          </CardBody>
        </Card>
      )}
      <Tabs defaultValue="decisions">
        <TabsList>
          <TabsTrigger value="decisions">Decisions</TabsTrigger>
          <TabsTrigger value="next">Next session</TabsTrigger>
          <TabsTrigger value="research">Research</TabsTrigger>
          <TabsTrigger value="strategies">Strategies</TabsTrigger>
          <TabsTrigger value="ml">ML lab</TabsTrigger>
          <TabsTrigger value="calibration">Accuracy & latency</TabsTrigger>
          <TabsTrigger value="risk">Risk limits</TabsTrigger>
        </TabsList>
        <TabsContent value="decisions" className="mt-3"><Decisions market={market} /></TabsContent>
        <TabsContent value="next" className="mt-3"><NextSession market={market} /></TabsContent>
        <TabsContent value="research" className="mt-3"><Research market={market} overview={ov} onChange={load} /></TabsContent>
        <TabsContent value="strategies" className="mt-3"><Strategies market={market} isAdmin={!!ov?.isAdmin} onChange={load} /></TabsContent>
        <TabsContent value="ml" className="mt-3"><MLLab market={market} /></TabsContent>
        <TabsContent value="calibration" className="mt-3"><CalibrationPanel market={market} /></TabsContent>
        <TabsContent value="risk" className="mt-3"><RiskPanel /></TabsContent>
      </Tabs>
    </div>
  )
}

// ---------------------------------------------------------------------------- decisions
function Decisions({ market }: { market: string }) {
  const [rows, setRows] = useState<DecisionOut[] | null>(null)
  const [meta, setMeta] = useState<{ generatedAt: string; activeStrategies: number } | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [sel, setSel] = useState<DecisionOut | null>(null)
  const [filter, setFilter] = useState<'all' | 'signals'>('all')
  const [universe, setUniverse] = useState<'app' | 'all'>('app')
  const scan = (refresh = false) => {
    setBusy(true)
    setErr('')
    quantApi.scan(market, universe, refresh)
      .then((r) => { setRows(r.results); setMeta(r); setSel((s) => r.results.find((x) => x.symbol === s?.symbol) ?? r.results[0] ?? null) })
      .catch((e) => setErr(errMsg(e)))
      .finally(() => setBusy(false))
  }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => scan(), [market, universe])
  const shown = (rows ?? []).filter((r) => filter === 'all' || r.signal !== 'WAIT')
  const counts = (rows ?? []).reduce((a, r) => ({ ...a, [r.signal]: (a[r.signal] ?? 0) + 1 }), {} as Record<string, number>)

  return (
    <div className="grid gap-3 xl:grid-cols-[minmax(0,1fr)_minmax(0,520px)]">
      <Card>
        <CardHeader
          title="Universe scan"
          subtitle={meta ? `${meta.activeStrategies} active strateg${meta.activeStrategies === 1 ? 'y' : 'ies'} · ${counts.BUY ?? 0} buy · ${counts.SELL ?? 0} sell · ${counts.WAIT ?? 0} wait · ${fmtDateTimeIST(meta.generatedAt)}` : 'Every stock, latest completed session'}
          actions={<>
            <Segmented size="xs" value={universe} onChange={setUniverse} disabled={busy} options={[{ value: 'app', label: 'App stocks' }, { value: 'all', label: 'Full research universe', title: 'App stocks + NIFTY 500 research universe (slower)' }]} />
            <Segmented size="xs" value={filter} onChange={setFilter} options={[{ value: 'all', label: 'All' }, { value: 'signals', label: 'Buy / sell only' }]} />
            <Button size="xs" variant="outline" onClick={() => scan(true)} disabled={busy}><RefreshCw className={cn(busy && 'animate-spin')} /> Rescan</Button>
          </>}
        />
        {err && <Notice tone="warn" className="m-3">{err}</Notice>}
        {rows === null || (busy && !rows.length) ? <LoadingState label={universe === 'all' ? 'Scanning the full universe (can take a minute)' : 'Scanning'} rows={6} /> : shown.length === 0 ? (
          <EmptyState icon={<Ban />} title="No trade" description={meta?.activeStrategies ? 'No stock has a validated, risk-approved setup right now. That is a valid answer.' : 'No strategy has been validated and approved yet, so every stock is WAIT. Run research and approve a validated strategy first.'} />
        ) : (
          <div className="overflow-x-auto">
            <Table>
              <THead><TR><TH>Stock</TH><TH>Signal</TH><TH>Regime</TH><TH className="text-right">Last close</TH><TH className="text-right">Entry</TH><TH className="text-right">Stop</TH><TH className="text-right">Qty</TH><TH className="text-right">Confidence</TH><TH>Why</TH></TR></THead>
              <TBody>
                {shown.map((r) => (
                  <TR key={r.symbol} className={cn('cursor-pointer', sel?.symbol === r.symbol && 'bg-accent/60')} onClick={() => setSel(r)}>
                    <TD className="font-medium">{r.symbol}</TD>
                    <TD><SignalBadge s={r.signal} /></TD>
                    <TD><RegimeBadge r={r.stockRegime} /></TD>
                    <TD className="num text-right">{r.lastClose !== null && r.lastClose !== undefined ? fmtNum(r.lastClose) : '—'}</TD>
                    <TD className="num text-right">{r.signal !== 'WAIT' && r.entryPrice ? fmtNum(r.entryPrice) : '—'}</TD>
                    <TD className="num text-right">{r.signal === 'BUY' && r.stopLoss ? fmtNum(r.stopLoss) : '—'}</TD>
                    <TD className="num text-right">{r.signal !== 'WAIT' ? r.quantity ?? '—' : '—'}</TD>
                    <TD className="num text-right">{r.signal === 'BUY' ? pct(r.modelConfidence, 0) : '—'}</TD>
                    <TD className="max-w-[340px] truncate text-[11.5px] text-muted-foreground" title={r.reasons?.join(' ')}>{r.reasons?.[0] ?? r.error}</TD>
                  </TR>
                ))}
              </TBody>
            </Table>
          </div>
        )}
      </Card>
      {sel ? <DecisionCard d={sel} /> : <Card><EmptyState title="Select a stock" /></Card>}
    </div>
  )
}

function Row({ k, v, className }: { k: string; v: ReactNode; className?: string }) {
  return (
    <div className={cn('flex items-start justify-between gap-3 border-b border-border/50 py-1 text-[12px] last:border-0', className)}>
      <span className="shrink-0 text-muted-foreground">{k}</span>
      <span className="num text-right">{v}</span>
    </div>
  )
}

function DecisionCard({ d }: { d: DecisionOut }) {
  const navigate = useNavigate()
  const selectSymbol = useAppStore((s) => s.selectSymbol)
  const buy = d.signal === 'BUY'
  const ch = d.charges && 'buy' in d.charges ? d.charges : null
  const tf = d.timeframes
  const arrow = (v?: number) => (v === 1 ? '▲ up' : v === -1 ? '▼ down' : '◆ flat')
  return (
    <Card className="h-fit">
      <CardHeader
        title={<span className="inline-flex items-center gap-2">{d.symbol} <SignalBadge s={d.signal} /> <span className="text-[11px] font-normal text-muted-foreground">{d.action?.replace(/_/g, ' ')}</span></span>}
        subtitle={`${d.stock} · ${d.exchange} · ${d.instrument}`}
        actions={d.signal !== 'WAIT' && <Button size="xs" variant="outline" onClick={() => { selectSymbol(d.symbol); navigate('/trade') }}><CandlestickChart /> Paper trade</Button>}
      />
      <CardBody className="space-y-3">
        <p className={cn('rounded-md p-2 text-[12px] leading-relaxed', buy ? 'bg-up/10' : d.signal === 'SELL' ? 'bg-down/10' : 'bg-muted/50')}>{d.explanation}</p>
        <div>
          <Row k="Current price" v={d.currentPrice !== null ? `${fmtNum(d.currentPrice)} ${d.currency}` : '—'} />
          <Row k="Data source" v={d.dataSource} />
          <Row k="Data freshness" v={d.dataFreshness.ok ? <Badge tone="up">OK · last bar {d.dataFreshness.lastBar}</Badge> : <Badge tone="warn">Stale: {d.dataFreshness.issues.join(' ')}</Badge>} />
          <Row k="Market regime" v={<RegimeBadge r={d.marketRegime} />} />
          <Row k="Stock regime" v={<RegimeBadge r={d.stockRegime} />} />
          <Row k="Timeframes (D / W / M)" v={tf ? <span className={cn(tf.conflict && 'text-warn')}>{arrow(tf.daily)} · {arrow(tf.weekly)} · {arrow(tf.monthly)}{tf.conflict ? ' — conflict' : ''}</span> : '—'} />
          <Row k="Trading style" v={d.tradingStyle} />
          {d.signal !== 'WAIT' && <>
            <Row k="Entry price (limit)" v={fmtNum(d.entryPrice!)} />
            {d.entryRange && <Row k="Entry range" v={`${fmtNum(d.entryRange[0])} – ${fmtNum(d.entryRange[1])}`} />}
            {d.expectedExecutionPrice && <Row k="Expected execution" v={`${fmtNum(d.expectedExecutionPrice)} (slippage ≈ ${num(d.slippageEstimatePct, 2)}%)`} />}
            <Row k="Order type" v={d.orderType} />
            {d.marketOrderSuitability && <Row k="Market order" v={<span className="text-[11px]">{d.marketOrderSuitability}</span>} />}
          </>}
          {buy && <>
            <Row k="Stop loss (trigger)" v={fmtNum(d.stopLoss!)} />
            {d.stopExecutionRisk && <Row k="Stop execution risk" v={<span className="text-[11px]">{d.stopExecutionRisk.note}</span>} />}
            <Row k="Target 1 / 2 / 3" v={(d.targets ?? []).map(fmtNum).join(' / ')} />
            <Row k="Quantity" v={`${d.quantity} (limit: ${d.sizing?.binding})`} />
            {d.sizing?.kelly && (
              <Row k="Kelly size" v={d.sizing.kelly.fractionUsed !== undefined
                ? <span title={`Per-trade Kelly fraction ${pct(d.sizing.kelly.perTradeFraction, 2)} × your Kelly fraction ${d.sizing.kelly.userFraction}${d.sizing.kelly.worstTradeCap !== null && d.sizing.kelly.worstTradeCap !== undefined ? `, capped at ${pct(d.sizing.kelly.worstTradeCap, 1)} by the worst trade vs daily-loss limit` : ''}`}>{pct(d.sizing.kelly.fractionUsed, 2)} of equity</span>
                : <span className="text-[11px]">{d.sizing.kelly.note ?? '—'}</span>} />
            )}
            <Row k="Capital required" v={fmtMoney(d.capitalRequired!)} />
            {ch && <Row k="Charges (buy / sell at stop)" v={`${fmtMoney(ch.buy.total)} / ${fmtMoney(ch.sellAtStop.total)}`} />}
            <Row k="Maximum planned loss" v={<span className="text-down">{fmtMoney(d.maximumPlannedLoss!)}</span>} />
            <Row k="Expected net reward" v={<span className={(d.expectedNetReward ?? 0) > 0 ? 'text-up' : 'text-down'}>{fmtMoney(d.expectedNetReward!)}</span>} />
            <Row k="Risk / reward" v={`1:1 · 1:2 · 1:3 (expected ${num(d.riskReward?.expected)}R)`} />
            <Row k="Model confidence" v={pct(d.modelConfidence, 0)} />
            <Row k="Historical win rate" v={`${pct(d.historicalWinRate, 0)} (95% CI ${pct(d.historicalWinRateCI?.[0], 0)}–${pct(d.historicalWinRateCI?.[1], 0)})`} />
            <Row k="Sample size" v={`${d.sampleSize} out-of-sample trades`} />
            <Row k="P(Target 1 before stop)" v={<span title={d.forecastT1Basis}>{pct(d.forecastT1, 0)}</span>} />
            <Row k="Holding horizon" v={<span title={d.holdingBasis}>{d.horizonSessions ?? num(d.expectedHoldingSessions, 0)} sessions{d.holdingBasis?.startsWith('Ornstein') ? ' (half-life)' : ''}</span>} />
          </>}
          {d.signalExpiry && <Row k="Signal expiry" v={fmtDateTimeIST(d.signalExpiry)} />}
        </div>
        {d.invalidation && d.signal !== 'WAIT' && (
          <div>
            <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">Invalidation conditions</div>
            <ul className="list-disc space-y-0.5 pl-4 text-[11.5px]">{d.invalidation.map((x) => <li key={x}>{x}</li>)}</ul>
          </div>
        )}
        {d.signal === 'WAIT' && d.reasons?.length > 0 && (
          <div>
            <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">Why no trade</div>
            <ul className="list-disc space-y-0.5 pl-4 text-[11.5px]">{d.reasons.map((x) => <li key={x}>{x}</li>)}</ul>
          </div>
        )}
        {d.votes.length > 0 && (
          <div>
            <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">Strategy ensemble</div>
            <div className="space-y-1">
              {d.votes.map((v) => (
                <div key={v.strategyId} className="flex items-start justify-between gap-2 rounded border px-2 py-1 text-[11.5px]">
                  <div className="min-w-0">
                    <div className="font-medium">{v.label} <span className="text-muted-foreground">v{v.version}</span></div>
                    <div className="text-muted-foreground">{v.allowed ? v.detail || 'No signal today' : v.blockedBy}</div>
                    {v.partner && <div className="text-muted-foreground">Peer {v.partner.symbol} · hedge ratio {num(v.partner.beta)} · ADF t {num(v.partner.tstat)} · half-life {num(v.partner.halfLife, 1)} sessions</div>}
                  </div>
                  <Badge tone={!v.allowed ? 'outline' : v.signal === 'BUY' ? 'up' : v.signal === 'EXIT' ? 'down' : v.signal === 'HOLD' ? 'primary' : 'muted'}>{v.allowed ? v.signal : 'disabled'}</Badge>
                </div>
              ))}
            </div>
          </div>
        )}
        <details className="text-[11px] text-muted-foreground">
          <summary className="cursor-pointer">Not assessed & latency</summary>
          <ul className="mt-1 list-disc space-y-0.5 pl-4">{d.unsupported.map((x) => <li key={x}>{x}</li>)}</ul>
          {d.latencyMs && <p className="mt-1">Decision latency: {Object.entries(d.latencyMs).map(([k, v]) => `${k} ${v.toFixed(1)} ms`).join(' · ')}</p>}
        </details>
      </CardBody>
    </Card>
  )
}

// ---------------------------------------------------------------------------- research
function Research({ market, overview, onChange }: { market: string; overview: Overview | null; onChange: () => void }) {
  const [runs, setRuns] = useState<Run[]>([])
  const [status, setStatus] = useState<'' | 'VALIDATED' | 'REJECTED'>('')
  const [exps, setExps] = useState<{ count: number; results: ExperimentRow[] } | null>(null)
  const [sel, setSel] = useState<number | null>(null)
  const [budget, setBudget] = useState(60)
  const [err, setErr] = useState('')
  const loadRuns = useCallback(() => quantApi.runs(market).then(setRuns).catch((e) => setErr(errMsg(e))), [market])
  const loadExps = useCallback(() => quantApi.experiments(market, status).then(setExps).catch((e) => setErr(errMsg(e))), [market, status])
  useEffect(() => { loadRuns() }, [loadRuns])
  useEffect(() => { loadExps() }, [loadExps])
  const running = runs.some((r) => r.status === 'RUNNING' || r.status === 'QUEUED')
  useEffect(() => {
    if (!running) return
    const t = setInterval(() => { loadRuns().then(() => { loadExps(); onChange() }) }, 3000)
    return () => clearInterval(t)
  }, [running, loadRuns, loadExps, onChange])
  const start = () => {
    setErr('')
    quantApi.startRun(market, { budget }).then(() => loadRuns()).catch((e) => setErr(errMsg(e)))
  }
  const last = runs[0]
  return (
    <div className="space-y-3">
      <div className="grid gap-3 lg:grid-cols-[minmax(0,380px)_minmax(0,1fr)]">
        <Card className="h-fit">
          <CardHeader title="Research cycle" subtitle="Generate → backtest → walk-forward → holdout → gates" />
          <CardBody className="space-y-2 text-[12px]">
            <p className="text-muted-foreground">Each run samples untested candidates from {overview?.searchSpace.toLocaleString() ?? '…'} combinations of {overview?.families.length ?? 11} hypothesis families (including the walk-forward ML-ranked rotation), risk overlays (regime filter, ATR stop, time stop) and parameters. Every result is stored permanently, including rejections, and counts toward the deflated-Sharpe hurdle.</p>
            {overview?.isAdmin ? (
              <div className="flex items-end gap-2">
                <Field label="Candidates" className="w-28"><Input type="number" min={5} max={400} value={budget} onChange={(e) => setBudget(Number(e.target.value))} /></Field>
                <Button onClick={start} disabled={running}><Play /> {running ? 'Running…' : 'Start run'}</Button>
              </div>
            ) : <Notice tone="info">Only an admin can start research runs.</Notice>}
            {err && <p role="alert" className="text-down">{err}</p>}
            {last && (
              <div className="rounded-md bg-muted/40 p-2">
                <div className="flex items-center justify-between"><span className="font-medium">Run #{last.id}</span><Badge tone={last.status === 'DONE' ? 'up' : last.status === 'FAILED' ? 'down' : 'primary'}>{last.status}</Badge></div>
                {last.status === 'RUNNING' && <div className="mt-1 text-muted-foreground">{last.progress.stage} {last.progress.done}/{last.progress.total}</div>}
                {last.summary.tested !== undefined && <div className="mt-1">{last.summary.tested} tested · <span className="text-up">{last.summary.validated} validated</span> · {last.summary.rejected} rejected · {last.summary.seconds}s</div>}
                {last.summary.note && <div className="mt-1 text-muted-foreground">{last.summary.note}</div>}
                {last.error && <div className="mt-1 whitespace-pre-wrap text-down">{last.error.split('\n')[0]}</div>}
              </div>
            )}
          </CardBody>
        </Card>
        <Card>
          <CardHeader title="Why candidates fail · walk-forward by family" subtitle={last ? `Run #${last.id}` : 'No run yet'} />
          {last?.summary.walkForward ? (
            <CardBody className="grid gap-3 md:grid-cols-2">
              <div>
                <div className="mb-1 text-[11px] text-muted-foreground">Gate failures (candidates)</div>
                {Object.entries(last.summary.gateFailures ?? {}).sort((a, b) => b[1] - a[1]).map(([g, n]) => (
                  <div key={g} className="flex items-center gap-2 text-[11.5px]">
                    <span className="w-28 shrink-0 text-muted-foreground">{g.replace(/_/g, ' ')}</span>
                    <div className="h-2 flex-1 rounded bg-muted"><div className="h-2 rounded bg-down/60" style={{ width: `${(100 * n) / (last.summary.tested || 1)}%` }} /></div>
                    <span className="num w-8 text-right">{n}</span>
                  </div>
                ))}
                {last.summary.partners && (
                  <p className="mt-2 text-[11px] text-muted-foreground">
                    Pairs screen: {last.summary.partners.withPartner} of {last.summary.partners.stocks} stocks have a cointegrated sector peer (Engle–Granger, 5%)
                    {last.summary.partners.medianHalfLife ? `, median half-life ${num(last.summary.partners.medianHalfLife, 1)} sessions` : ''}.
                    {last.summary.partners.skippedSectors.length ? ` Skipped large groups: ${last.summary.partners.skippedSectors.join(', ')}.` : ''}
                  </p>
                )}
              </div>
              <div>
                <div className="mb-1 text-[11px] text-muted-foreground">Walk-forward out-of-sample (best-in-training picked each fold)</div>
                <Table>
                  <THead><TR><TH>Family</TH><TH className="text-right">OOS Sharpe</TH><TH className="text-right">OOS return</TH></TR></THead>
                  <TBody>
                    {Object.entries(last.summary.walkForward).map(([k, w]) => (
                      <TR key={k}><TD className="text-[11.5px]">{w.label}</TD><TD className="num text-right">{num(w.oos.sharpe)}</TD><TD className={cn('num text-right', (w.oos.totalReturn ?? 0) >= 0 ? 'text-up' : 'text-down')}>{pct(w.oos.totalReturn)}</TD></TR>
                    ))}
                  </TBody>
                </Table>
              </div>
            </CardBody>
          ) : <EmptyState title="No completed run" description="Start a research run to see results." />}
        </Card>
      </div>
      <div className="grid gap-3 xl:grid-cols-[minmax(0,1fr)_minmax(0,560px)]">
        <Card>
          <CardHeader
            title={`Experiment registry · ${exps?.count ?? 0}`}
            subtitle="Ranked by out-of-sample (holdout) Sharpe after costs"
            actions={<Segmented size="xs" value={status} onChange={setStatus} options={[{ value: '', label: 'All' }, { value: 'VALIDATED', label: 'Validated' }, { value: 'REJECTED', label: 'Rejected' }]} />}
          />
          {!exps ? <LoadingState /> : exps.results.length === 0 ? <EmptyState title="No experiments" /> : (
            <div className="max-h-[560px] overflow-auto">
              <Table>
                <THead><TR><TH>#</TH><TH>Strategy</TH><TH>Status</TH><TH className="text-right">OOS Sharpe</TH><TH className="text-right">Dev Sharpe</TH><TH className="text-right">OOS trades</TH><TH className="text-right">Win</TH><TH className="text-right">DSR</TH></TR></THead>
                <TBody>
                  {exps.results.map((e) => (
                    <TR key={e.id} className={cn('cursor-pointer', sel === e.id && 'bg-accent/60')} onClick={() => setSel(e.id)}>
                      <TD className="text-muted-foreground">{e.trial}</TD>
                      <TD className="max-w-[260px]">
                        <div className="truncate text-[12px] font-medium">{e.description.familyLabel}</div>
                        <div className="truncate text-[10.5px] text-muted-foreground">{Object.entries(e.description.params).map(([k, v]) => `${k}=${v}`).join(' ')} · {e.description.riskModel}</div>
                      </TD>
                      <TD>{e.status === 'VALIDATED' ? <Badge tone="up"><CheckCircle2 /> validated</Badge> : <Badge tone="muted" title={e.failed.join(', ')}><XCircle /> {e.failed.length} gate{e.failed.length === 1 ? '' : 's'}</Badge>}</TD>
                      <TD className="num text-right">{num(e.holdout.sharpe)}</TD>
                      <TD className="num text-right text-muted-foreground">{num(e.dev.sharpe)}</TD>
                      <TD className="num text-right">{e.holdout.trades ?? 0}</TD>
                      <TD className="num text-right">{pct(e.holdout.winRate, 0)}</TD>
                      <TD className="num text-right">{num(e.dsr)}</TD>
                    </TR>
                  ))}
                </TBody>
              </Table>
            </div>
          )}
        </Card>
        {sel ? <ExperimentDetail id={sel} /> : <Card><EmptyState title="Select an experiment" description="See its hypothesis, every gate, the equity curve, walk-forward folds and regime breakdown." /></Card>}
      </div>
    </div>
  )
}

function ExperimentDetail({ id }: { id: number }) {
  const [e, setE] = useState<ExperimentFull | null>(null)
  const th = useChartTheme()
  useEffect(() => { setE(null); quantApi.experiment(id).then(setE).catch(() => setE(null)) }, [id])
  const data = useMemo(() => (e?.metrics.equity ?? []).map(([d, v]) => ({ d, v })), [e])
  if (!e) return <Card><LoadingState /></Card>
  const m = e.metrics
  const fmtGate = (g: { gate: string; value: number | null }) => g.value === null ? '—' : ['drawdown', 'risk_free'].includes(g.gate) ? pct(g.value) : ['trades', 'walk_forward', 'sample_size', 'drawdown_duration'].includes(g.gate) ? String(g.value) : num(g.value)
  const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
  return (
    <Card className="h-fit">
      <CardHeader title={`#${e.trial} ${e.description.familyLabel}`} subtitle={e.status === 'VALIDATED' ? 'Passed every gate' : `Rejected: ${e.failed.join(', ')}`} />
      <CardBody className="space-y-3 text-[12px]">
        <div className="space-y-0.5 rounded-md bg-muted/40 p-2">
          <div><span className="text-muted-foreground">Hypothesis:</span> {e.description.hypothesis}</div>
          <div><span className="text-muted-foreground">Entry:</span> {e.description.entry}</div>
          <div><span className="text-muted-foreground">Exit:</span> {e.description.exit}</div>
          <div><span className="text-muted-foreground">Risk model:</span> {e.description.riskModel}</div>
          <div><span className="text-muted-foreground">Parameters:</span> {Object.entries(e.description.params).map(([k, v]) => `${k}=${v}`).join(', ')}{m.freeParameters !== undefined ? ` · ${m.freeParameters} free parameters incl. active overlays` : ''}</div>
          <div><span className="text-muted-foreground">Costs:</span> {num(m.costModel.buyPct, 3)}% buy · {num(m.costModel.sellPct, 3)}% sell + slippage</div>
        </div>
        {e.description.cautions && e.description.cautions.length > 0 && (
          <Notice tone="info" title="Hypothesis cautions">
            <ul className="list-disc space-y-0.5 pl-4">{e.description.cautions.map((c) => <li key={c}>{c}</li>)}</ul>
          </Notice>
        )}
        <div style={{ height: 180 }}>
          <ResponsiveContainer>
            <LineChart data={data} margin={{ top: 6, right: 8, left: 0, bottom: 0 }}>
              <CartesianGrid stroke={th.grid} vertical={false} />
              <XAxis dataKey="d" {...th.axis} minTickGap={40} tickFormatter={(d) => fmtDate(d).slice(3)} />
              <YAxis {...th.axis} width={44} domain={['auto', 'auto']} tickFormatter={(v) => v.toFixed(2)} />
              <Tooltip {...th.tooltip} labelFormatter={(d) => fmtDate(String(d))} formatter={(v: number) => [v.toFixed(3), 'Equity (net)']} />
              <ReferenceLine x={m.split.devEnd} stroke={th.series[1]} strokeDasharray="4 3" label={{ value: 'holdout →', fontSize: 10, fill: th.series[1], position: 'insideTopRight' }} />
              <Line dataKey="v" stroke={th.series[0]} strokeWidth={2} dot={false} isAnimationActive={false} />
            </LineChart>
          </ResponsiveContainer>
        </div>
        <Table>
          <THead><TR><TH>Gate</TH><TH className="text-right">Value</TH><TH className="text-right">Needs</TH><TH /></TR></THead>
          <TBody>
            {e.gates.map((g) => (
              <TR key={g.gate}>
                <TD className="whitespace-normal text-[11.5px]">{g.label}</TD>
                <TD className="num text-right">{fmtGate(g)}</TD>
                <TD className="num text-right text-muted-foreground">{g.threshold === null ? '—' : fmtGate({ gate: g.gate, value: g.threshold })}</TD>
                <TD>{g.pass ? <CheckCircle2 className="size-3.5 text-up" /> : <XCircle className="size-3.5 text-down" />}</TD>
              </TR>
            ))}
          </TBody>
        </Table>
        <div className="grid gap-3 md:grid-cols-2">
          <div>
            <div className="mb-1 text-[11px] text-muted-foreground">Walk-forward test folds</div>
            {m.folds.map((f) => <Row key={f.from} k={`${fmtDate(f.from)} → ${fmtDate(f.to)}`} v={<span className={(f.totalReturn ?? 0) >= 0 ? 'text-up' : 'text-down'}>{pct(f.totalReturn)} · {f.trades} tr</span>} />)}
          </div>
          <div>
            <div className="mb-1 text-[11px] text-muted-foreground">By market regime (full period)</div>
            {Object.entries(m.regimes).map(([k, r]) => <Row key={k} k={`${k} (${r.days}d)`} v={`Sharpe ${num(r.sharpe)}`} />)}
          </div>
        </div>
        <div className="grid grid-cols-2 gap-x-4">
          <Row k="OOS CAGR / max DD" v={`${pct(m.holdout.cagr)} / ${pct(m.holdout.maxDrawdown)}`} />
          <Row k={`${m.benchmark.symbol} OOS Sharpe`} v={num(m.benchmark.holdout.sharpe)} />
          <Row k="OOS longest drawdown" v={m.holdout.maxDrawdownDuration !== undefined && m.holdout.maxDrawdownDuration !== null ? `${m.holdout.maxDrawdownDuration} sessions` : '—'} />
          <Row k="Information ratio vs benchmark" v={num(m.benchmark.informationRatio)} />
          <Row k="OOS profit factor" v={num(m.holdout.profitFactor)} />
          <Row k="Correlation to benchmark" v={num(m.benchmark.correlation)} />
          <Row k="OOS win rate (95% CI)" v={`${pct(m.holdout.winRate, 0)} (${pct(m.holdout.winRateCI?.[0], 0)}–${pct(m.holdout.winRateCI?.[1], 0)})`} />
          <Row k="Deflated Sharpe" v={`${num(m.dsr.value)} · ${m.dsr.trials} trials`} />
          {m.robustness?.ensembleSharpeHoldout !== undefined && <Row k="Neighbour-ensemble OOS Sharpe" v={<span title="Equal capital across this candidate and its neighbouring parameter sets (Chan ch. 3)">{num(m.robustness?.ensembleSharpeHoldout)}</span>} />}
        </div>
        {m.kelly && (
          <div>
            <div className="mb-1 text-[11px] text-muted-foreground" title={m.kelly.basis}>Kelly (Chan ch. 6) · out of sample</div>
            <div className="grid grid-cols-2 gap-x-4">
              <Row k="Kelly leverage (full / half)" v={`${num(m.kelly.leverage)} / ${num(m.kelly.half)}`} />
              <Row k="Max growth rate S²/2 (half-Kelly)" v={`${pct(m.kelly.growthRateMax)} (${pct(m.kelly.growthRateHalfKelly)})`} />
              <Row k="Per-trade Kelly fraction (half)" v={`${pct(m.kelly.perTrade, 2)} (${pct(m.kelly.perTradeHalf, 2)})`} />
              <Row k="Worst day / worst trade" v={<span className="text-down">{pct(m.kelly.worstDay)} / {pct(m.kelly.worstTrade)}</span>} />
            </div>
          </div>
        )}
        {m.halfLife && (
          <Row k="Mean-reversion half-life vs avg holding" v={<span title={`Ornstein–Uhlenbeck half-life of ${m.halfLife.basis}, median over ${m.halfLife.stocks} stocks on the development window (Chan ex. 7.5)`}>{num(m.halfLife.medianSessions, 1)} vs {num(m.halfLife.avgHoldSessions, 1)} sessions</span>} />
        )}
        {(m.byYear?.length || m.byMonth?.length) ? (
          <div className="grid gap-3 md:grid-cols-2">
            {m.byYear && m.byYear.length > 0 && (
              <div>
                <div className="mb-1 text-[11px] text-muted-foreground">By calendar year (does the edge fade?)</div>
                {m.byYear.map((y) => <Row key={y.year} k={`${y.year} (${y.days}d)`} v={<span className={(y.totalReturn ?? 0) >= 0 ? 'text-up' : 'text-down'}>{pct(y.totalReturn)} · Sharpe {num(y.sharpe)}</span>} />)}
              </div>
            )}
            {m.byMonth && m.byMonth.length > 0 && (
              <div>
                <div className="mb-1 text-[11px] text-muted-foreground">By calendar month (seasonality check)</div>
                <div className="grid grid-cols-4 gap-1">
                  {m.byMonth.map((b) => <div key={b.month} className={cn('rounded border px-1.5 py-0.5 text-[11px]', b.totalReturn >= 0 ? 'text-up' : 'text-down')} title={`${b.days} sessions · mean daily ${pct(b.meanDaily, 3)}`}>{months[b.month - 1]} {pct(b.totalReturn, 0)}</div>)}
                </div>
              </div>
            )}
          </div>
        ) : null}
      </CardBody>
    </Card>
  )
}

// ---------------------------------------------------------------------------- strategies
function Strategies({ market, isAdmin, onChange }: { market: string; isAdmin: boolean; onChange: () => void }) {
  const [rows, setRows] = useState<StrategyVersion[] | null>(null)
  const [err, setErr] = useState('')
  const load = useCallback(() => quantApi.strategies(market).then(setRows).catch((e) => setErr(errMsg(e))), [market])
  useEffect(() => { load() }, [load])
  const act = (id: number, a: 'approve' | 'retire' | 'rollback') => {
    if (a !== 'approve' && !window.confirm(`${a === 'retire' ? 'Retire' : 'Roll back'} this strategy version?`)) return
    quantApi.strategyAction(id, a).then(() => { load(); onChange() }).catch((e) => setErr(errMsg(e)))
  }
  return (
    <div className="space-y-3">
    <Card>
      <CardHeader title="Strategy versions" subtitle="Validated strategies need an admin's approval before they produce signals. Parameters never change in place; rollback re-activates the previous version." />
      {err && <Notice tone="warn" className="m-3">{err}</Notice>}
      {!rows ? <LoadingState /> : rows.length === 0 ? (
        <EmptyState icon={<ShieldAlert />} title="No validated strategies" description="Nothing has passed every out-of-sample gate yet. Keep researching — or accept that the data does not support a trading edge right now." />
      ) : (
        <div className="overflow-x-auto">
          <Table>
            <THead><TR><TH>Strategy</TH><TH>Status</TH><TH className="text-right">OOS Sharpe</TH><TH className="text-right">OOS trades</TH><TH className="text-right">Win</TH><TH>Approved</TH><TH className="text-right">Actions</TH></TR></THead>
            <TBody>
              {rows.map((v) => (
                <TR key={v.id}>
                  <TD className="max-w-[320px]"><div className="font-medium">{v.label} v{v.version}</div><div className="truncate text-[10.5px] text-muted-foreground">{v.description.riskModel}</div></TD>
                  <TD><Badge tone={v.status === 'ACTIVE' ? 'up' : v.status === 'PENDING' ? 'warn' : 'muted'}>{v.status}</Badge></TD>
                  <TD className="num text-right">{num(v.holdout.sharpe)}</TD>
                  <TD className="num text-right">{v.holdout.trades ?? 0}</TD>
                  <TD className="num text-right">{pct(v.holdout.winRate, 0)}</TD>
                  <TD className="text-[11px] text-muted-foreground">{v.approvedAt ? `${v.approvedBy ?? ''} · ${fmtDateTimeIST(v.approvedAt)}` : '—'}</TD>
                  <TD className="text-right">
                    {isAdmin ? (
                      <div className="flex justify-end gap-1">
                        {v.status === 'PENDING' && <Button size="xs" variant="buy" onClick={() => act(v.id, 'approve')}><CheckCircle2 /> Approve</Button>}
                        {v.status === 'ACTIVE' && v.previousId && <Button size="xs" variant="outline" onClick={() => act(v.id, 'rollback')}><RotateCcw /> Roll back</Button>}
                        {v.status !== 'RETIRED' && <Button size="xs" variant="ghost" onClick={() => act(v.id, 'retire')}><Ban /> Retire</Button>}
                      </div>
                    ) : <span className="text-[11px] text-muted-foreground">admin only</span>}
                  </TD>
                </TR>
              ))}
            </TBody>
          </Table>
        </div>
      )}
    </Card>
    <AllocationPanel market={market} />
    </div>
  )
}

function AllocationPanel({ market }: { market: string }) {
  const [a, setA] = useState<Allocation | null>(null)
  const [err, setErr] = useState('')
  useEffect(() => { quantApi.allocation(market).then(setA).catch((e) => setErr(errMsg(e))) }, [market])
  if (err) return <Notice tone="warn">{err}</Notice>
  if (!a) return <LoadingState />
  const al = a.allocation
  return (
    <Card>
      <CardHeader title="Kelly allocation across active strategies" subtitle="Chan ch. 6: F* = C⁻¹M on out-of-sample daily returns · advisory, never changes an order" />
      <CardBody className="space-y-3 text-[12px]">
        <p className="text-muted-foreground">{a.note} Your per-trade Kelly fraction (Risk limits): {a.userKellyFraction}.</p>
        {al.note && <Notice tone="info">{al.note}</Notice>}
        {al.strategies && al.strategies.length > 0 && (
          <>
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <Stat label="Portfolio growth rate" value={pct(al.growthRate)} sub="g = r + F'CF / 2 at full Kelly" />
              <Stat label="Portfolio Sharpe" value={num(al.sharpe)} sub="S = √(F'CF)" />
              <Stat label="Total leverage (full / half)" value={`${num(al.totalLeverage)} / ${num(al.totalHalfKelly)}`} sub={`scaled to ≤ ${al.maxLeverage ?? '—'} for cash`} />
              <Stat label="Common sessions" value={al.commonDays ?? 0} sub={al.from && al.to ? `${fmtDate(al.from)} → ${fmtDate(al.to)}` : ''} />
            </div>
            <div className="overflow-x-auto">
              <Table>
                <THead><TR><TH>Strategy</TH><TH className="text-right">Ann. return</TH><TH className="text-right">Ann. vol</TH><TH className="text-right">Sharpe</TH><TH className="text-right">Kelly f (alone)</TH><TH className="text-right">Kelly f (joint)</TH><TH className="text-right">Half-Kelly</TH><TH className="text-right">Cash-scaled</TH></TR></THead>
                <TBody>
                  {al.strategies.map((s) => (
                    <TR key={s.name}>
                      <TD className="font-medium">{s.name}</TD>
                      <TD className={cn('num text-right', s.meanAnnual >= 0 ? 'text-up' : 'text-down')}>{pct(s.meanAnnual)}</TD>
                      <TD className="num text-right">{pct(s.volAnnual)}</TD>
                      <TD className="num text-right">{num(s.sharpe)}</TD>
                      <TD className="num text-right">{num(s.kellyStandalone)}</TD>
                      <TD className={cn('num text-right', s.kelly < 0 && 'text-down')}>{num(s.kelly)}</TD>
                      <TD className="num text-right">{num(s.halfKelly)}</TD>
                      <TD className="num text-right">{num(s.scaled)}</TD>
                    </TR>
                  ))}
                </TBody>
              </Table>
            </div>
          </>
        )}
        {a.strategies.length > 0 && !(al.strategies && al.strategies.length) && (
          <ul className="list-disc pl-4 text-muted-foreground">{a.strategies.map((s) => <li key={s.id}>{s.name}: {s.hasReturns ? 'returns stored' : 'no stored holdout returns (validated before this feature; re-run research to refresh)'}{s.kelly?.leverage !== null && s.kelly?.leverage !== undefined ? ` · Kelly leverage ${num(s.kelly.leverage)}` : ''}</li>)}</ul>
        )}
      </CardBody>
    </Card>
  )
}

// ---------------------------------------------------------------------------- calibration & latency
function CalibrationPanel({ market }: { market: string }) {
  const [c, setC] = useState<Calibration | null>(null)
  const [err, setErr] = useState('')
  useEffect(() => { quantApi.calibration(market).then(setC).catch((e) => setErr(errMsg(e))) }, [market])
  if (err) return <Notice tone="warn">{err}</Notice>
  if (!c) return <LoadingState />
  const lat = c.latency as Record<string, Record<string, number>> & { samples: number }
  return (
    <div className="grid gap-3 lg:grid-cols-2">
      <Card>
        <CardHeader title="Forecast accuracy" subtitle="Every BUY decision is scored later: did Target 1 come before the stop?" />
        <CardBody className="space-y-3">
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <Stat label="Resolved" value={(c.outcomes.T1_FIRST ?? 0) + (c.outcomes.STOP_FIRST ?? 0)} sub={`${c.outcomes.PENDING ?? 0} pending`} />
            <Stat label="T1 first" value={pct(c.hitRate, 0)} sub={c.hitRateCI ? `95% CI ${pct(c.hitRateCI[0], 0)}–${pct(c.hitRateCI[1], 0)}` : '—'} />
            <Stat label="Brier score" value={num(c.brier, 3)} sub={`base rate ${num(c.brierOfBaseRate, 3)} (lower is better)`} />
            <Stat label="Not filled / expired" value={`${c.outcomes.NOT_FILLED ?? 0} / ${c.outcomes.EXPIRED ?? 0}`} />
          </div>
          {c.note && <Notice tone="info">{c.note}</Notice>}
          {c.bins && c.bins.length > 0 && (
            <Table>
              <THead><TR><TH>Forecast</TH><TH className="text-right">n</TH><TH className="text-right">Mean forecast</TH><TH className="text-right">Observed</TH></TR></THead>
              <TBody>{c.bins.map((b) => <TR key={b.from}><TD>{pct(b.from, 0)}–{pct(b.to, 0)}</TD><TD className="num text-right">{b.n}</TD><TD className="num text-right">{pct(b.meanForecast, 0)}</TD><TD className="num text-right">{pct(b.observed, 0)} ({pct(b.observedCI[0], 0)}–{pct(b.observedCI[1], 0)})</TD></TR>)}</TBody>
            </Table>
          )}
        </CardBody>
      </Card>
      <Card>
        <CardHeader title="Decision latency" subtitle={`Server-side, ${lat.samples ?? 0} recent decisions · no broker connected, so order/acknowledgement latency is not measured`} />
        <CardBody>
          {!lat.samples ? <EmptyState title="No decisions yet" /> : (
            <Table>
              <THead><TR><TH>Stage</TH><TH className="text-right">P50</TH><TH className="text-right">P95</TH><TH className="text-right">P99</TH></TR></THead>
              <TBody>
                {(['context', 'data', 'signals', 'risk', 'total'] as const).map((k) => (
                  <TR key={k}><TD>{{ context: 'Load context (benchmark, strategies, portfolio)', data: 'Market data → features', signals: 'Features → signal', risk: 'Signal → risk check & plan', total: 'End-to-end' }[k]}</TD>
                    {(['p50', 'p95', 'p99'] as const).map((q) => <TD key={q} className="num text-right">{lat[k]?.[q] !== undefined ? `${lat[k][q].toFixed(1)} ms` : '—'}</TD>)}</TR>
                ))}
              </TBody>
            </Table>
          )}
        </CardBody>
      </Card>
    </div>
  )
}

// ---------------------------------------------------------------------------- risk limits
const RISK_FIELDS: { key: keyof RiskProfile; label: string; hint: string; step: number }[] = [
  { key: 'risk_per_trade_pct', label: 'Risk per trade (% of equity)', hint: 'Loss between entry and stop', step: 0.05 },
  { key: 'max_position_pct', label: 'Max position (% of equity)', hint: '', step: 1 },
  { key: 'max_portfolio_exposure_pct', label: 'Max portfolio exposure (%)', hint: '', step: 5 },
  { key: 'max_sector_pct', label: 'Max per sector (%)', hint: '', step: 5 },
  { key: 'max_daily_loss_pct', label: 'Max daily loss (%)', hint: 'No new buys after this', step: 0.5 },
  { key: 'max_drawdown_pct', label: 'Max drawdown (%)', hint: 'No new buys after this', step: 1 },
  { key: 'max_correlation', label: 'Max correlation with a holding', hint: '60-day daily returns', step: 0.05 },
  { key: 'max_adv_participation_pct', label: 'Max % of avg daily volume', hint: 'Liquidity limit', step: 0.1 },
  { key: 'min_confidence', label: 'Minimum model confidence (0–1)', hint: 'Below this → WAIT', step: 0.05 },
  { key: 'kelly_fraction', label: 'Kelly fraction (0.1–1)', hint: '0.5 = half-Kelly; per-trade bet from the strategy’s out-of-sample edge (Chan ch. 6)', step: 0.05 },
]

function RiskPanel() {
  const [p, setP] = useState<RiskProfile | null>(null)
  const [msg, setMsg] = useState('')
  useEffect(() => { quantApi.risk().then(setP).catch((e) => setMsg(errMsg(e))) }, [])
  const save = (patch: Partial<RiskProfile>) => quantApi.saveRisk(patch).then((r) => { setP(r); setMsg('Saved.') }).catch((e) => setMsg(errMsg(e)))
  if (!p) return msg ? <Notice tone="warn">{msg}</Notice> : <LoadingState />
  return (
    <Card>
      <CardHeader title="Risk limits" subtitle="Applied to every decision for your account. Any breach turns a BUY into WAIT." />
      <CardBody className="space-y-3">
        <div className={cn('flex items-center justify-between rounded-md border p-2', p.kill_switch ? 'border-down/50 bg-down/10' : '')}>
          <div><div className="text-[13px] font-semibold">Emergency kill switch</div><div className="text-[11.5px] text-muted-foreground">When on, the engine produces no executable signals at all.</div></div>
          <Switch checked={p.kill_switch} onCheckedChange={(v) => save({ kill_switch: v })} aria-label="Kill switch" />
        </div>
        <form className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3" onSubmit={(e) => { e.preventDefault(); save(p) }}>
          {RISK_FIELDS.map((f) => (
            <Field key={f.key} label={f.label} hint={f.hint || undefined}>
              <Input type="number" step={f.step} value={p[f.key] as number} onChange={(e) => setP({ ...p, [f.key]: Number(e.target.value) })} />
            </Field>
          ))}
          <div className="flex items-end gap-2 sm:col-span-2 lg:col-span-3"><Button type="submit">Save limits</Button>{msg && <span className="text-[12px] text-muted-foreground">{msg}</span>}</div>
        </form>
      </CardBody>
    </Card>
  )
}
