import { useCallback, useEffect, useState } from 'react'
import { Activity, Brain, Crosshair, Download, History, ListChecks, Lock, RefreshCw, Scale, TableProperties } from 'lucide-react'
import { LiveCheck } from '@/pages/AIMonitorLiveCheck'
import { TomorrowPlan } from '@/pages/AIMonitorLearning'
import { Badge, Card, CardBody, CardHeader, Field, Input, Segmented, Select } from '@/components/ui/primitives'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/overlays'
import { EmptyState, LoadingState, PageHeader, Stat } from '@/components/common'
import { Button } from '@/components/ui/button'
import { useAppStore } from '@/store/useAppStore'
import { cn, fmtNum, fmtPct } from '@/lib/utils'
import {
  monitorExport, monitorPredictions, monitorRuns, monitorStocks, monitorSummary,
  type ModelPerf, type MonitorFilters, type MonitorSummary, type PerfStats, type PredictionRow, type RecordingRun,
} from '@/api/aimonitor'

const MODELS = [
  { value: '', label: 'All models' }, { value: 'ensemble', label: 'Ensemble' }, { value: 'knn', label: 'k-NN' }, { value: 'ridge', label: 'Ridge' },
  { value: 'logistic', label: 'Logistic' }, { value: 'regime', label: 'Regime' }, { value: 'monte-carlo', label: 'Monte Carlo' }, { value: 'base-rate', label: 'Base rate (baseline)' },
]
const HEALTH_TONE = { good: 'up', warn: 'warn', bad: 'down', info: 'muted' } as const
type HView = 'all' | '5' | '10' | '20'

const pct = (x: number | null | undefined, d = 1) => (x === null || x === undefined ? '—' : fmtPct(x, d, false))
const spct = (x: number | null | undefined, d = 2) => (x === null || x === undefined ? '—' : fmtPct(x, d))
const num = (x: number | null | undefined) => (x === null || x === undefined ? '—' : fmtNum(x))
const label = (m: string) => MODELS.find((x) => x.value === m)?.label ?? m

/** Super Admin only. The server enforces this (403 for everyone else); the page also refuses to render. */
export default function AIMonitor() {
  const user = useAppStore((s) => s.user)
  if (!user?.isSuperAdmin) {
    return (
      <EmptyState icon={<Lock />} title="Not available" description="AI Model Monitoring is restricted to the Super Admin." />
    )
  }
  return <Monitor />
}

function Monitor() {
  const [draft, setDraft] = useState<MonitorFilters>({})
  const [filters, setFilters] = useState<MonitorFilters>({})
  const [summary, setSummary] = useState<MonitorSummary | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [hview, setHview] = useState<HView>('all')
  const [exporting, setExporting] = useState<string | null>(null)

  const load = useCallback(async () => {
    setBusy(true)
    setError(null)
    try {
      setSummary(await monitorSummary(filters))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }, [filters])
  useEffect(() => void load(), [load])

  const set = (k: keyof MonitorFilters) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setDraft((d) => ({ ...d, [k]: e.target.value }))
  const doExport = async (format: 'csv' | 'xlsx') => {
    setExporting(format)
    try {
      await monitorExport(filters, format)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setExporting(null)
    }
  }
  const t = summary?.totals

  return (
    <div className="space-y-3">
      <PageHeader
        title="AI Model Monitoring"
        description="Every AI forecast is stored when it is made and scored against real NSE prices after 5, 10 and 20 sessions. Internal research tool."
        badges={<Badge tone="down"><Lock /> Super Admin only</Badge>}
        actions={
          <>
            <Button size="sm" variant="outline" onClick={() => void load()} disabled={busy}><RefreshCw className={cn(busy && 'animate-spin')} /> Refresh</Button>
            <Button size="sm" variant="outline" onClick={() => void doExport('csv')} disabled={!!exporting}><Download /> CSV</Button>
            <Button size="sm" onClick={() => void doExport('xlsx')} disabled={!!exporting}><Download /> Excel</Button>
          </>
        }
      />

      <Card>
        <CardBody>
          <form className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-8" onSubmit={(e) => { e.preventDefault(); setFilters(draft) }}>
            <Field label="From"><Input type="date" value={draft.from ?? ''} onChange={set('from')} /></Field>
            <Field label="To"><Input type="date" value={draft.to ?? ''} onChange={set('to')} /></Field>
            <Field label="Stock"><Input placeholder="e.g. TCS" value={draft.symbol ?? ''} onChange={set('symbol')} /></Field>
            <Field label="Model"><Select value={draft.model ?? ''} onChange={set('model')}>{MODELS.map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}</Select></Field>
            <Field label="Direction"><Select value={draft.direction ?? ''} onChange={set('direction')}><option value="">Both</option><option value="UP">UP</option><option value="DOWN">DOWN</option></Select></Field>
            <Field label="Status">
              <Select value={draft.status ?? ''} onChange={set('status')}>
                <option value="">All</option><option value="PENDING">Pending</option><option value="COMPLETED">Completed</option><option value="CORRECT">Correct</option><option value="INCORRECT">Incorrect</option>
              </Select>
            </Field>
            <Field label="Horizon"><Select value={draft.horizon ?? ''} onChange={set('horizon')}><option value="">5, 10, 20</option><option value="5">5 sessions</option><option value="10">10 sessions</option><option value="20">20 sessions</option></Select></Field>
            <div className="flex items-end gap-1.5">
              <Button type="submit" size="sm" className="flex-1">Apply</Button>
              <Button type="button" size="sm" variant="ghost" onClick={() => { setDraft({}); setFilters({}) }}>Clear</Button>
            </div>
          </form>
        </CardBody>
      </Card>

      {error && <Card className="border-down/40 p-3 text-[12px] text-down">{error}</Card>}
      {!summary && busy && <LoadingState label="Loading model performance" rows={6} />}

      {summary && t && (
        <>
          <Card className="p-3">
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-8">
              <Stat label="Predictions" value={t.total.toLocaleString()} sub={summary.range.from ? `${summary.range.from} → ${summary.range.to}` : 'none yet'} />
              <Stat label="UP / DOWN" value={`${t.up.toLocaleString()} / ${t.down.toLocaleString()}`} />
              <Stat label="Completed" value={t.completed.toLocaleString()} sub={`${t.pending.toLocaleString()} pending`} />
              <Stat label="Correct / wrong" value={`${t.correct.toLocaleString()} / ${t.incorrect.toLocaleString()}`} />
              <Stat label="Accuracy" value={pct(t.accuracy)} sub={t.baselineAccuracy !== undefined ? `baseline ${pct(t.baselineAccuracy)}` : undefined} tone={t.edge} />
              <Stat label="Avg stock return" value={spct(t.avgActualReturn)} tone={t.avgActualReturn} />
              <Stat label="Profit factor" value={num(t.profitFactor)} tone={t.profitFactor ? t.profitFactor - 1 : undefined} />
              <Stat label="Max drawdown" value={spct(t.maxDrawdown, 1)} tone={t.maxDrawdown ? -1 : undefined} />
            </div>
          </Card>

          {t.total === 0 ? (
            <Card>
              <EmptyState icon={<History />} title="No predictions recorded yet"
                description="Forecasts are recorded after each market close by the daily picks run (scripts/daily-picks/run.ps1) and scored automatically once 5, 10 and 20 sessions have passed." />
            </Card>
          ) : (
            <>
              <Comparison s={summary} />
              <Card>
                <CardHeader title="Model performance" icon={<Activity />} subtitle="Follow-the-call returns: +stock return for UP calls, −stock return for DOWN calls"
                  actions={<Segmented size="xs" value={hview} onChange={setHview} options={[{ value: 'all', label: 'All horizons' }, { value: '5', label: '5D' }, { value: '10', label: '10D' }, { value: '20', label: '20D' }]} />} />
                <ModelTable models={summary.models} hview={hview} />
              </Card>
            </>
          )}

          <Card>
            <Tabs defaultValue="predictions">
              <div className="border-b px-3 py-2">
                <TabsList>
                  <TabsTrigger value="predictions"><ListChecks /> Predictions</TabsTrigger>
                  <TabsTrigger value="stocks"><TableProperties /> Stock-wise</TabsTrigger>
                  <TabsTrigger value="runs"><History /> Recording log</TabsTrigger>
                  <TabsTrigger value="livecheck"><Crosshair /> Live picks check</TabsTrigger>
                  <TabsTrigger value="tomorrow"><Brain /> Tomorrow plan</TabsTrigger>
                </TabsList>
              </div>
              <TabsContent value="predictions"><Predictions filters={filters} /></TabsContent>
              <TabsContent value="stocks"><Stocks filters={filters} /></TabsContent>
              <TabsContent value="runs"><Runs /></TabsContent>
              <TabsContent value="livecheck"><LiveCheck /></TabsContent>
              <TabsContent value="tomorrow"><TomorrowPlan /></TabsContent>
            </Tabs>
          </Card>
          <p className="text-[10.5px] leading-snug text-muted-foreground">
            Baseline = always calling the direction that was more common for the same stock-dates. Luck chance = probability a no-skill model scores this well.
            Drawdown compounds the average follow-the-call return of each forecast date; holding periods overlap, so read it as a loss-streak indicator.
            When both stop and target fall inside one daily bar, the stop is counted first. A model is only marked "Beats baseline" with a clear edge, luck chance under 5% and profit factor above 1 — never on accuracy alone.
          </p>
        </>
      )}
    </div>
  )
}

function Comparison({ s }: { s: MonitorSummary }) {
  const c = s.comparison
  const list = (xs: string[]) => (xs.length ? xs.map(label).join(', ') : 'none')
  return (
    <Card>
      <CardHeader title="Model comparison" icon={<Scale />} subtitle={`Ranked by ${c.rankedBy}. Models need ${c.minSamples}+ completed evaluations to be ranked.`} />
      <CardBody className="grid gap-3 text-[12px] sm:grid-cols-2 lg:grid-cols-4">
        <Stat label="Best performing" value={c.best ? label(c.best) : '—'} tone={c.best ? 1 : undefined} />
        <Stat label="Worst performing" value={c.worst ? label(c.worst) : '—'} tone={c.worst ? -1 : undefined} />
        <div><div className="text-[11px] text-muted-foreground">Clearly beat the baseline</div><div className="font-medium">{list(c.beatBaseline)}</div></div>
        <div><div className="text-[11px] text-muted-foreground">Below the baseline</div><div className="font-medium">{list(c.belowBaseline)}</div></div>
        <div><div className="text-[11px] text-muted-foreground">Profitable signals (profit factor &gt; 1)</div><div className="font-medium">{list(c.profitable)}</div></div>
        <div><div className="text-[11px] text-muted-foreground">Accuracy declining</div><div className="font-medium">{list(c.declining)}</div></div>
        <div className="sm:col-span-2"><div className="text-[11px] text-muted-foreground">Needs improvement or retraining</div><div className={cn('font-medium', c.needsRetraining.length && 'text-down')}>{list(c.needsRetraining)}</div></div>
      </CardBody>
    </Card>
  )
}

function ModelTable({ models, hview }: { models: ModelPerf[]; hview: HView }) {
  const pick = (m: ModelPerf): PerfStats => (hview === 'all' ? m.overall : m.byHorizon[hview] ?? m.overall)
  const cols: [string, (s: PerfStats, m: ModelPerf) => React.ReactNode][] = [
    ['Predictions', (s) => s.total.toLocaleString()],
    ['UP / DOWN', (s) => `${s.up} / ${s.down}`],
    ['Done / pending', (s) => `${s.completed} / ${s.pending}`],
    ['Correct / wrong', (s) => `${s.correct} / ${s.incorrect}`],
    ['Accuracy', (s) => pct(s.accuracy)],
    ['Baseline', (s) => pct(s.baselineAccuracy)],
    ['Edge', (s) => <span className={cn(s.edge !== undefined && (s.edge > 0 ? 'text-up' : s.edge < 0 ? 'text-down' : ''))}>{spct(s.edge, 1)}</span>],
    ['Luck chance', (s) => pct(s.pValue, 0)],
    ['Avg stock return', (s) => spct(s.avgActualReturn)],
    ['Avg follow-the-call', (s) => spct(s.avgSignedReturn)],
    ['Win / loss', (s) => (s.winRate === undefined ? '—' : `${pct(s.winRate, 0)} / ${pct(s.lossRate, 0)}`)],
    ['Profit factor', (s) => num(s.profitFactor)],
    ['Max DD', (s) => spct(s.maxDrawdown, 1)],
    ['Stop hit', (s) => pct(s.stopHitPct, 0)],
    ['Target hit', (s) => pct(s.targetHitPct, 0)],
    ['Trend (30d)', (_, m) => (m.trend.change === null ? '—' : <span className={cn(m.trend.declining && 'text-down')}>{spct(m.trend.change, 1)}</span>)],
  ]
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-[12px]">
        <thead>
          <tr className="border-b text-left text-[11px] text-muted-foreground">
            <th className="px-3 py-2">Model</th>
            <th className="px-2 py-2">Health</th>
            {cols.map(([h]) => <th key={h} className="whitespace-nowrap px-2 py-2 text-right">{h}</th>)}
          </tr>
        </thead>
        <tbody>
          {models.map((m) => {
            const s = pick(m)
            return (
              <tr key={m.model} className={cn('border-b last:border-0', m.isBaseline && 'bg-muted/30')}>
                <td className="whitespace-nowrap px-3 py-1.5 font-medium">{m.label}</td>
                <td className="px-2 py-1.5"><Badge tone={HEALTH_TONE[m.health.level]} title={m.health.reason}>{m.health.label}</Badge></td>
                {cols.map(([h, f]) => <td key={h} className="num whitespace-nowrap px-2 py-1.5 text-right">{f(s, m)}</td>)}
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

function Predictions({ filters }: { filters: MonitorFilters }) {
  const [page, setPage] = useState(1)
  const [data, setData] = useState<{ count: number; results: PredictionRow[] } | null>(null)
  useEffect(() => setPage(1), [filters])
  useEffect(() => {
    let live = true
    monitorPredictions(filters, page, 100).then((d) => live && setData(d)).catch(() => live && setData({ count: 0, results: [] }))
    return () => void (live = false)
  }, [filters, page])
  if (!data) return <LoadingState label="Loading predictions" rows={4} />
  if (!data.count) return <EmptyState title="No predictions match these filters" />
  const pages = Math.ceil(data.count / 100)
  return (
    <div>
      <div className="overflow-x-auto">
        <table className="w-full text-[12px]">
          <thead>
            <tr className="border-b text-left text-[11px] text-muted-foreground">
              {['Date', 'Stock', 'Model', 'H', 'Call', 'Chance up', 'Entry', 'Stop', 'Target', 'Status', 'Exit date', 'Exit', 'Stock return', 'Follow-the-call', 'Result', 'First hit'].map((h) => <th key={h} className="whitespace-nowrap px-2 py-2">{h}</th>)}
            </tr>
          </thead>
          <tbody>
            {data.results.map((r) => (
              <tr key={r.id} className="border-b last:border-0">
                <td className="px-2 py-1">{r.asOf}</td>
                <td className="px-2 py-1 font-medium">{r.symbol}</td>
                <td className="px-2 py-1">{label(r.model)}</td>
                <td className="num px-2 py-1">{r.horizon}</td>
                <td className={cn('px-2 py-1 font-medium', r.direction === 'UP' ? 'text-up' : 'text-down')}>{r.direction}</td>
                <td className="num px-2 py-1">{pct(r.probUp, 0)}</td>
                <td className="num px-2 py-1">{num(r.entry)}</td>
                <td className="num px-2 py-1">{num(r.stopLoss)}</td>
                <td className="num px-2 py-1">{num(r.target)}</td>
                <td className="px-2 py-1"><Badge tone={r.status === 'PENDING' ? 'muted' : 'primary'}>{r.status === 'PENDING' ? 'Pending' : 'Done'}</Badge></td>
                <td className="px-2 py-1">{r.exitDate ?? '—'}</td>
                <td className="num px-2 py-1">{num(r.exitPrice)}</td>
                <td className="num px-2 py-1">{spct(r.actualReturn)}</td>
                <td className={cn('num px-2 py-1', r.signedReturn !== null && (r.signedReturn > 0 ? 'text-up' : 'text-down'))}>{spct(r.signedReturn)}</td>
                <td className="px-2 py-1">{r.correct === null ? '—' : r.correct ? <Badge tone="up">Correct</Badge> : <Badge tone="down">Wrong</Badge>}</td>
                <td className="px-2 py-1 text-muted-foreground">{r.firstHit === 'TARGET' ? 'Target' : r.firstHit === 'STOP' ? 'Stop' : r.firstHit === 'NONE' ? 'Neither' : '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="flex items-center justify-between px-3 py-2 text-[11px] text-muted-foreground">
        <span>{data.count.toLocaleString()} predictions</span>
        <div className="flex items-center gap-1.5">
          <Button size="xs" variant="outline" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</Button>
          <span>Page {page} of {pages}</span>
          <Button size="xs" variant="outline" disabled={page >= pages} onClick={() => setPage(page + 1)}>Next</Button>
        </div>
      </div>
    </div>
  )
}

function Stocks({ filters }: { filters: MonitorFilters }) {
  const [rows, setRows] = useState<(PerfStats & { symbol: string })[] | null>(null)
  useEffect(() => {
    let live = true
    monitorStocks(filters).then((d) => live && setRows(d.results)).catch(() => live && setRows([]))
    return () => void (live = false)
  }, [filters])
  if (!rows) return <LoadingState label="Loading stocks" rows={4} />
  if (!rows.length) return <EmptyState title="No stocks match these filters" />
  return (
    <div className="overflow-x-auto">
      <p className="px-3 pt-2 text-[11px] text-muted-foreground">Pick one model and one horizon in the filters to compare like with like. Few completed calls per stock means the numbers are mostly noise.</p>
      <table className="w-full text-[12px]">
        <thead>
          <tr className="border-b text-left text-[11px] text-muted-foreground">
            {['Stock', 'Predictions', 'Done', 'Pending', 'Accuracy', 'Baseline', 'Avg stock return', 'Avg follow-the-call', 'Profit factor', 'Stop hit', 'Target hit'].map((h) => <th key={h} className="whitespace-nowrap px-2 py-2">{h}</th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.symbol} className="border-b last:border-0">
              <td className="px-2 py-1 font-medium">{r.symbol}</td>
              <td className="num px-2 py-1">{r.total}</td>
              <td className="num px-2 py-1">{r.completed}</td>
              <td className="num px-2 py-1">{r.pending}</td>
              <td className="num px-2 py-1">{pct(r.accuracy)}</td>
              <td className="num px-2 py-1">{pct(r.baselineAccuracy)}</td>
              <td className="num px-2 py-1">{spct(r.avgActualReturn)}</td>
              <td className={cn('num px-2 py-1', r.avgSignedReturn !== undefined && (r.avgSignedReturn > 0 ? 'text-up' : 'text-down'))}>{spct(r.avgSignedReturn)}</td>
              <td className="num px-2 py-1">{num(r.profitFactor)}</td>
              <td className="num px-2 py-1">{pct(r.stopHitPct, 0)}</td>
              <td className="num px-2 py-1">{pct(r.targetHitPct, 0)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function Runs() {
  const [rows, setRows] = useState<RecordingRun[] | null>(null)
  useEffect(() => {
    monitorRuns().then(setRows).catch(() => setRows([]))
  }, [])
  if (!rows) return <LoadingState label="Loading recording log" rows={3} />
  if (!rows.length) return <EmptyState title="Nothing recorded yet" />
  return (
    <table className="w-full text-[12px]">
      <thead>
        <tr className="border-b text-left text-[11px] text-muted-foreground">
          {['Recorded at', 'Forecast date', 'Market', 'Source', 'Stocks', 'New predictions', 'Already recorded (kept)'].map((h) => <th key={h} className="px-3 py-2">{h}</th>)}
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.id} className="border-b last:border-0">
            <td className="px-3 py-1">{new Date(r.createdAt).toLocaleString()}</td>
            <td className="px-3 py-1">{r.asOf}</td>
            <td className="px-3 py-1">{r.market}</td>
            <td className="px-3 py-1">{r.source}</td>
            <td className="num px-3 py-1">{r.stocks}</td>
            <td className="num px-3 py-1">{r.created.toLocaleString()}</td>
            <td className="num px-3 py-1">{r.skipped.toLocaleString()}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}
