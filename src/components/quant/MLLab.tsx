// Quant Lab → ML lab: studies from Stefan Jansen's *Machine Learning for Algorithmic Trading* (2nd ed.) run on
// the stored market data. Every study is research output rendered from the backend's generic result shape
// (headline, notes, tables, series); nothing here changes strategies or places orders, and every figure shown
// was measured on the data, never promised.
import { useCallback, useEffect, useMemo, useState } from 'react'
import { CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { BookOpen, Play, RefreshCw } from 'lucide-react'
import { Badge, Card, CardBody, CardHeader, Field, Input, Select } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { Table, TBody, TD, TH, THead, TR } from '@/components/ui/table'
import { EmptyState, LoadingState, Notice } from '@/components/common'
import { ApiError } from '@/api/client'
import { quantApi, type MLCatalog, type MLCatalogEntry, type MLSeries, type MLStudy, type MLTable } from '@/api/quant'
import { useChartTheme } from '@/hooks/useChartTheme'
import { cn, fmtDateTimeIST } from '@/lib/utils'

const errMsg = (e: unknown) => (e instanceof ApiError ? e.message : (e as Error)?.message ?? 'Request failed')

function cell(v: string | number | null) {
  if (v === null || v === undefined) return <span className="text-muted-foreground">—</span>
  if (typeof v === 'number') return <span className="num">{Number.isInteger(v) ? v.toLocaleString() : v.toFixed(Math.abs(v) < 1 ? 4 : 2)}</span>
  return v
}

function StatusBadge({ s }: { s: MLStudy['status'] }) {
  return <Badge tone={s === 'DONE' ? 'up' : s === 'FAILED' ? 'down' : 'primary'}>{s}</Badge>
}

function ResultTable({ t }: { t: MLTable }) {
  if (!t.rows.length) return null
  return (
    <div>
      <div className="mb-1 text-[11.5px] font-medium">{t.title}</div>
      <div className="max-h-[380px] overflow-auto rounded-md border">
        <Table>
          <THead><TR>{t.columns.map((c) => <TH key={c} className={cn(c.length < 16 && 'whitespace-nowrap')}>{c}</TH>)}</TR></THead>
          <TBody>
            {t.rows.map((r, i) => (
              <TR key={i}>{r.map((v, j) => <TD key={j} className={cn('text-[11.5px]', typeof v === 'number' && 'text-right')}>{cell(v)}</TD>)}</TR>
            ))}
          </TBody>
        </Table>
      </div>
    </div>
  )
}

function ResultChart({ s }: { s: MLSeries }) {
  const th = useChartTheme()
  const data = useMemo(() => {
    const byX = new Map<string, Record<string, number | string | null>>()
    for (const line of s.lines) for (const [x, y] of line.points) {
      const row = byX.get(x) ?? { x }
      row[line.name] = y
      byX.set(x, row)
    }
    return Array.from(byX.values())
  }, [s])
  if (!s.lines.length || !data.length) return null
  return (
    <div>
      <div className="mb-1 text-[11.5px] font-medium">{s.title}</div>
      <div style={{ height: 220 }}>
        <ResponsiveContainer>
          <LineChart data={data} margin={{ top: 6, right: 8, left: 0, bottom: 0 }}>
            <CartesianGrid stroke={th.grid} vertical={false} />
            <XAxis dataKey="x" {...th.axis} minTickGap={40} />
            <YAxis {...th.axis} width={52} domain={['auto', 'auto']} tickFormatter={(v: number) => (Math.abs(v) < 10 ? v.toFixed(2) : v.toFixed(0))} />
            <Tooltip {...th.tooltip} />
            {s.lines.length > 1 && <Legend wrapperStyle={{ fontSize: 11 }} />}
            {s.lines.map((l, i) => <Line key={l.name} dataKey={l.name} stroke={th.series[i % th.series.length]} strokeWidth={1.6} dot={false} isAnimationActive={false} connectNulls />)}
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>
  )
}

function StudyResult({ id }: { id: number }) {
  const [s, setS] = useState<MLStudy | null>(null)
  const [err, setErr] = useState('')
  useEffect(() => {
    setS(null)
    quantApi.mlStudy(id).then(setS).catch((e) => setErr(errMsg(e)))
  }, [id])
  useEffect(() => {
    if (!s || (s.status !== 'RUNNING' && s.status !== 'QUEUED')) return
    const t = setInterval(() => quantApi.mlStudy(id).then(setS).catch(() => undefined), 2500)
    return () => clearInterval(t)
  }, [s, id])
  if (err) return <Card><CardBody><Notice tone="warn">{err}</Notice></CardBody></Card>
  if (!s) return <Card><LoadingState /></Card>
  const r = s.result
  return (
    <Card>
      <CardHeader
        title={<span className="inline-flex items-center gap-2">Study #{s.id} · {s.kind.replace(/_/g, ' ')} <StatusBadge s={s.status} /></span>}
        subtitle={`${fmtDateTimeIST(s.createdAt)}${r?.chapter ? ` · book ch. ${r.chapter}` : ''}${s.seconds ? ` · ${s.seconds}s` : ''}${Object.keys(s.params ?? {}).length ? ` · ${Object.entries(s.params).map(([k, v]) => `${k}=${v}`).join(', ')}` : ''}`}
      />
      <CardBody className="space-y-3 text-[12px]">
        {(s.status === 'RUNNING' || s.status === 'QUEUED') && <Notice tone="info">Running{s.progress?.stage ? `: ${s.progress.stage}` : ''}{s.progress?.total ? ` ${s.progress.done ?? 0}/${s.progress.total}` : ''}…</Notice>}
        {s.status === 'FAILED' && <Notice tone="warn" title="Study failed">{s.error}</Notice>}
        {r && (
          <>
            <p className="font-medium">{r.headline}</p>
            {r.notes.length > 0 && (
              <Notice tone="info" title="How to read this">
                <ul className="list-disc space-y-0.5 pl-4">{r.notes.map((n) => <li key={n}>{n}</li>)}</ul>
              </Notice>
            )}
            {r.series.map((sr) => <ResultChart key={sr.title} s={sr} />)}
            {r.tables.map((t) => <ResultTable key={t.title} t={t} />)}
          </>
        )}
      </CardBody>
    </Card>
  )
}

export default function MLLab({ market }: { market: string }) {
  const [cat, setCat] = useState<MLCatalog | null>(null)
  const [studies, setStudies] = useState<MLStudy[]>([])
  const [kind, setKind] = useState('factors')
  const [params, setParams] = useState<Record<string, string | number>>({})
  const [sel, setSel] = useState<number | null>(null)
  const [err, setErr] = useState('')
  const load = useCallback(() => quantApi.mlStudies(market).then(setStudies).catch((e) => setErr(errMsg(e))), [market])
  useEffect(() => { quantApi.mlCatalog(market).then(setCat).catch((e) => setErr(errMsg(e))) }, [market])
  useEffect(() => { load() }, [load])
  const running = studies.some((s) => s.status === 'RUNNING' || s.status === 'QUEUED')
  useEffect(() => {
    if (!running) return
    const t = setInterval(load, 3000)
    return () => clearInterval(t)
  }, [running, load])
  const entry: MLCatalogEntry | undefined = cat?.studies.find((c) => c.kind === kind)
  useEffect(() => {
    if (entry) setParams(Object.fromEntries(entry.params.map((p) => [p.key, p.default])))
  }, [entry])
  const start = () => {
    setErr('')
    const clean: Record<string, string | number> = {}
    for (const [k, v] of Object.entries(params)) if (v !== '' && v !== null && v !== undefined) clean[k] = v
    quantApi.startMlStudy(market, { kind, params: clean }).then((s) => { setSel(s.id); load() }).catch((e) => setErr(errMsg(e)))
  }
  return (
    <div className="space-y-3">
      <Notice tone="info">
        Research studies from <em>Machine Learning for Algorithmic Trading</em> (Jansen, 2nd ed.) applied to the stored data, chapter by chapter: alpha factors, purged
        cross-validation of a model zoo, portfolio optimisation, volatility models, data-driven risk factors, Kalman pairs, Bayesian Sharpe ratios, news text, deep learning,
        synthetic data and a reinforcement-learning agent. Every number is measured on this data; small universes and short histories give wide intervals and the notes say so.
        The same machinery feeds the <strong>ML-ranked rotation</strong> family in research runs and the lasso and boosted-tree models in the next-session ensemble.
      </Notice>
      {err && <Notice tone="warn">{err}</Notice>}
      <div className="grid gap-3 lg:grid-cols-[minmax(0,400px)_minmax(0,1fr)]">
        <div className="space-y-3">
          <Card>
            <CardHeader title="Run a study" subtitle={cat?.isAdmin ? 'Admin · runs in the background' : 'Only an admin can start studies'} icon={<BookOpen />} />
            <CardBody className="space-y-2 text-[12px]">
              {!cat ? <LoadingState rows={3} /> : (
                <>
                  <Field label="Study">
                    <Select value={kind} onChange={(e) => setKind(e.target.value)}>
                      {cat.studies.map((c) => <option key={c.kind} value={c.kind}>ch. {c.chapter} · {c.label}</option>)}
                    </Select>
                  </Field>
                  {entry && <p className="text-muted-foreground">{entry.description} <span className="whitespace-nowrap">Typical time: {entry.seconds}s.</span></p>}
                  {entry?.params.map((p) => (
                    <Field key={p.key} label={p.label}>
                      <Input type={p.type === 'int' ? 'number' : 'text'} value={params[p.key] ?? ''} onChange={(e) => setParams((prev) => ({ ...prev, [p.key]: p.type === 'int' ? (e.target.value === '' ? '' : Number(e.target.value)) : e.target.value }))} />
                    </Field>
                  ))}
                  {cat.isAdmin && <Button onClick={start} disabled={running}><Play /> {running ? 'A study is running…' : 'Start study'}</Button>}
                </>
              )}
            </CardBody>
          </Card>
          <Card>
            <CardHeader title={`Studies · ${studies.length}`} actions={<Button variant="ghost" size="sm" onClick={load}><RefreshCw /></Button>} />
            {studies.length === 0 ? <EmptyState title="No study yet" description="Start one on the left; results stay here for the record." /> : (
              <div className="max-h-[520px] overflow-auto">
                <Table>
                  <THead><TR><TH>#</TH><TH>Study</TH><TH>Status</TH><TH>When</TH></TR></THead>
                  <TBody>
                    {studies.map((s) => (
                      <TR key={s.id} className={cn('cursor-pointer', sel === s.id && 'bg-accent/60')} onClick={() => setSel(s.id)}>
                        <TD className="text-muted-foreground">{s.id}</TD>
                        <TD className="max-w-[200px]">
                          <div className="truncate text-[12px] font-medium">{s.kind.replace(/_/g, ' ')}</div>
                          {s.headline && <div className="truncate text-[10.5px] text-muted-foreground" title={s.headline}>{s.headline}</div>}
                          {s.error && <div className="truncate text-[10.5px] text-down" title={s.error}>{s.error}</div>}
                        </TD>
                        <TD><StatusBadge s={s.status} /></TD>
                        <TD className="whitespace-nowrap text-[11px] text-muted-foreground">{fmtDateTimeIST(s.createdAt)}</TD>
                      </TR>
                    ))}
                  </TBody>
                </Table>
              </div>
            )}
          </Card>
        </div>
        {sel ? <StudyResult id={sel} /> : (
          <Card>
            <CardHeader title="Chapter map" subtitle="Where each part of the book lives in this app" />
            <CardBody>
              {!cat ? <LoadingState /> : (
                <Table>
                  <THead><TR><TH>Ch.</TH><TH>Topic</TH><TH>Module</TH></TR></THead>
                  <TBody>
                    {cat.chapters.map((c) => (
                      <TR key={c.chapter}><TD className="num">{c.chapter}</TD><TD className="text-[12px]">{c.title}</TD><TD className="text-[11.5px] text-muted-foreground">quant/ml/{c.module}</TD></TR>
                    ))}
                  </TBody>
                </Table>
              )}
            </CardBody>
          </Card>
        )}
      </div>
    </div>
  )
}
