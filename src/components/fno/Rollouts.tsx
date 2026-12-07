import { useState } from 'react'
import { ArrowUpRight, CalendarPlus, GitBranchPlus, RotateCcw, Scale } from 'lucide-react'
import { Badge, Card, CardBody, CardHeader, Field, Input, Textarea } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { LoadingState, Notice } from '@/components/common'
import { cn } from '@/lib/utils'
import { fnoApi, type FnoRollout, type FnoRolloutInput, type FnoRolloutStage } from '@/api/fno'
import { ErrorLine, Help, Pairs, Toggle, fmtN, num, useAction, useLoader, when } from './shared'

const STAGE_TONE: Record<FnoRolloutStage, 'up' | 'warn' | 'muted' | 'down'> = { FULL: 'up', PARTIAL: 'warn', SHADOW: 'muted', ROLLED_BACK: 'down', REJECTED: 'down' }

const today = () => new Date().toISOString().slice(0, 10)
function isoWeek(d = new Date()): string {
  const t = new Date(Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()))
  const day = t.getUTCDay() || 7
  t.setUTCDate(t.getUTCDate() + 4 - day)
  const start = new Date(Date.UTC(t.getUTCFullYear(), 0, 1))
  const week = Math.ceil(((t.getTime() - start.getTime()) / 86400000 + 1) / 7)
  return `${t.getUTCFullYear()}-W${String(week).padStart(2, '0')}`
}
function parseJsonMap(text: string): Record<string, number> | null | 'invalid' {
  const t = text.trim()
  if (!t) return null
  try {
    const v = JSON.parse(t) as Record<string, unknown>
    if (!v || typeof v !== 'object' || Array.isArray(v) || Object.values(v).some((x) => typeof x !== 'number')) return 'invalid'
    return v as Record<string, number>
  } catch {
    return 'invalid'
  }
}

export function Rollouts({ reloadStatus }: { reloadStatus: () => Promise<void> }) {
  const { data, error, loading, reload } = useLoader(fnoApi.rollouts)
  const act = useAction()
  const [form, setForm] = useState({ modelVersion: '', backtestExpectancy: '', ciLow: '', ciHigh: '', strategyId: '', previousId: '', note: '', priorMetrics: '', priorThresholds: '' })
  const [panel, setPanel] = useState<{ id: number; kind: 'session' | 'review' | 'rollback' } | null>(null)
  const [session, setSession] = useState({ date: today(), returns: '', gateBreach: false, killSwitch: false, marginBreach: false })
  const [review, setReview] = useState({ week: isoWeek(), deflated: '' })
  const [rollbackReason, setRollbackReason] = useState('')

  const refresh = async () => {
    await reload()
    await reloadStatus()
  }

  const metrics = parseJsonMap(form.priorMetrics)
  const thresholds = parseJsonMap(form.priorThresholds)
  const formOk = form.modelVersion.trim() && num(form.backtestExpectancy) !== null && num(form.ciLow) !== null && num(form.ciHigh) !== null && metrics !== 'invalid' && thresholds !== 'invalid' && (num(form.ciLow) ?? 0) <= (num(form.ciHigh) ?? 0)

  const create = async () => {
    if (!formOk) return
    const body: FnoRolloutInput = {
      modelVersion: form.modelVersion.trim(), backtestExpectancy: num(form.backtestExpectancy)!, ciLow: num(form.ciLow)!, ciHigh: num(form.ciHigh)!,
      strategyId: form.strategyId ? Number(form.strategyId) : null, previousId: form.previousId ? Number(form.previousId) : null, priorRegimeMetrics: metrics, priorRegimeThresholds: thresholds, note: form.note.trim(),
    }
    const r = await act.run(() => fnoApi.createRollout(body), `Rollout ${body.modelVersion} created`)
    if (r) {
      setForm({ modelVersion: '', backtestExpectancy: '', ciLow: '', ciHigh: '', strategyId: '', previousId: '', note: '', priorMetrics: '', priorThresholds: '' })
      await refresh()
    }
  }

  const doAction = async (r: FnoRollout, kind: 'session' | 'advance' | 'review' | 'rollback') => {
    let body: Record<string, unknown> = {}
    let confirmText: string | null = null
    if (kind === 'session') {
      const returns = session.returns.split(/[\s,;]+/).filter(Boolean).map(Number)
      if (returns.some((x) => !Number.isFinite(x))) {
        act.setError('Trade returns must be numbers separated by commas or spaces.')
        return
      }
      body = { date: session.date, tradeReturns: returns, gateBreach: session.gateBreach, killSwitch: session.killSwitch, marginBreach: session.marginBreach }
    } else if (kind === 'review') {
      const v = num(review.deflated)
      if (v === null || !/^\d{4}-W\d{2}$/.test(review.week)) {
        act.setError('Enter the ISO week (e.g. 2026-W49) and a numeric deflated performance.')
        return
      }
      body = { week: review.week, deflatedPerformance: v }
      confirmText = v < 0 ? 'Record a negative deflated week? Two consecutive negative weeks roll the model back automatically.' : null
    } else if (kind === 'advance') {
      confirmText = `Advance ${r.modelVersion} from ${r.stage} to ${r.gate.next}? Orders from it will be sized at ${r.gate.next === 'FULL' ? '100' : '25'}% (further limited by the deployment phase).`
    } else {
      body = { reason: rollbackReason.trim() || 'manual rollback' }
      confirmText = `Roll back ${r.modelVersion}? It stops sizing orders; the previous version becomes current if one is linked.`
    }
    if (confirmText && !window.confirm(confirmText)) return
    const out = await act.run(() => fnoApi.rolloutAction(r.id, kind, body), `${r.modelVersion}: ${kind} recorded`)
    if (out) {
      setPanel(null)
      setSession({ date: today(), returns: '', gateBreach: false, killSwitch: false, marginBreach: false })
      setReview({ week: isoWeek(), deflated: '' })
      setRollbackReason('')
      await refresh()
    }
  }

  if (loading && !data) return <LoadingState label="Loading rollouts" rows={5} />
  if (!data) return <ErrorLine error={error ?? 'Rollouts unavailable'} />

  return (
    <div className="space-y-3">
      <Notice tone="info" title="BRD §7 — staged rollout of every model version">
        SHADOW records what it would have done at 0% size for at least 5 sessions. PARTIAL sizes at 25% for at least 10 sessions and 20 trades. Both gates require realised expectancy inside the backtest's 90% CI and no breaches. A weekly deflated-performance review that is negative twice in a row rolls the version back. A new version is REJECTED outright when it fails the prior-regime (anti-forgetting) check.
      </Notice>
      <ErrorLine error={act.error} ok={act.ok} />

      <div className="grid gap-3 lg:grid-cols-3">
        <div className="space-y-3 lg:col-span-2">
          {data.length === 0 && <Card><CardBody><Help>No rollouts yet. Create one on the right; the live path refuses every signal until a version is at PARTIAL or FULL (S06).</Help></CardBody></Card>}
          {data.map((r) => (
            <Card key={r.id} className={cn(r.isCurrent && 'border-primary/40')}>
              <CardHeader title={<span className="flex items-center gap-2">{r.modelVersion} <Badge tone={STAGE_TONE[r.stage]}>{r.stage}</Badge>{r.isCurrent && <Badge tone="primary">current</Badge>}</span>}
                subtitle={`Size ${r.sizeMultiplier * 100}% · stage since ${when(r.stageStartedAt)} · created ${when(r.createdAt)}${r.previousId ? ` · replaces #${r.previousId}` : ''}`} icon={<Scale />}
                actions={(r.stage === 'SHADOW' || r.stage === 'PARTIAL') && (
                  <>
                    <Button size="xs" variant="outline" onClick={() => setPanel(panel?.id === r.id && panel.kind === 'session' ? null : { id: r.id, kind: 'session' })}><CalendarPlus /> Session</Button>
                    <Button size="xs" variant="outline" onClick={() => setPanel(panel?.id === r.id && panel.kind === 'review' ? null : { id: r.id, kind: 'review' })}>Weekly review</Button>
                    <Button size="xs" disabled={!r.gate.ok || act.busy} title={r.gate.ok ? '' : r.gate.reasons.join('; ')} onClick={() => void doAction(r, 'advance')}><ArrowUpRight /> Advance to {r.gate.next ?? '—'}</Button>
                    <Button size="xs" variant="destructive" onClick={() => setPanel(panel?.id === r.id && panel.kind === 'rollback' ? null : { id: r.id, kind: 'rollback' })}><RotateCcw /> Roll back</Button>
                  </>
                )} />
              <CardBody className="grid gap-3 md:grid-cols-2">
                <Pairs items={[
                  ['Backtest expectancy', `${fmtN(r.backtestExpectancy, 4)} · CI [${fmtN(r.ci[0], 4)}, ${fmtN(r.ci[1], 4)}]`],
                  ['Realised', r.realisedExpectancy === null ? '— (no trades yet)' : fmtN(r.realisedExpectancy, 4)],
                  ['Sessions / trades', `${r.sessions} / ${r.trades}`],
                  ['Breaches', `${r.gateBreaches} gate · ${r.killSwitchTriggers} kill switch · ${r.marginBreaches} margin`],
                  ['Prior-regime check', r.priorRegimeCheck ? JSON.stringify(r.priorRegimeCheck) : 'not supplied'],
                  ['Note', r.note || '—'],
                ]} />
                <div className="space-y-1 text-[12px]">
                  <div className="font-medium">Gate to {r.gate.next ?? 'next stage'}: <Badge tone={r.gate.ok ? 'up' : 'warn'}>{r.gate.ok ? 'ready' : 'not yet'}</Badge></div>
                  {r.gate.reasons.map((x) => <div key={x} className="text-muted-foreground">· {x}</div>)}
                  {r.weeklyReviews.length > 0 && <div className="pt-1 font-medium">Weekly reviews</div>}
                  {r.weeklyReviews.slice(-6).map((w) => <div key={w.week} className={w.deflatedPerformance < 0 ? 'text-down' : 'text-muted-foreground'}>{w.week}: {fmtN(w.deflatedPerformance, 4)}</div>)}
                </div>
                {panel?.id === r.id && panel.kind === 'session' && (
                  <div className="space-y-2 rounded-md border p-2 md:col-span-2">
                    <div className="grid gap-2 sm:grid-cols-3">
                      <Field label="Session date"><Input type="date" value={session.date} onChange={(e) => setSession({ ...session, date: e.target.value })} /></Field>
                      <Field label="Trade returns (fraction per trade)" className="sm:col-span-2"><Input value={session.returns} onChange={(e) => setSession({ ...session, returns: e.target.value })} placeholder="0.012, -0.004, 0.02 (empty = no trades)" /></Field>
                    </div>
                    <div className="flex flex-wrap gap-4">
                      <Toggle checked={session.gateBreach} onChange={(v) => setSession({ ...session, gateBreach: v })} label="Gate breach this session" />
                      <Toggle checked={session.killSwitch} onChange={(v) => setSession({ ...session, killSwitch: v })} label="Kill switch triggered" />
                      <Toggle checked={session.marginBreach} onChange={(v) => setSession({ ...session, marginBreach: v })} label="Margin breach (V03/V04)" />
                    </div>
                    <Button size="sm" disabled={act.busy} onClick={() => void doAction(r, 'session')}>Record session</Button>
                  </div>
                )}
                {panel?.id === r.id && panel.kind === 'review' && (
                  <div className="flex flex-wrap items-end gap-2 rounded-md border p-2 md:col-span-2">
                    <Field label="ISO week"><Input value={review.week} onChange={(e) => setReview({ ...review, week: e.target.value })} className="w-32 font-mono" /></Field>
                    <Field label="Deflated performance"><Input type="number" step="0.0001" value={review.deflated} onChange={(e) => setReview({ ...review, deflated: e.target.value })} className="w-40" /></Field>
                    <Button size="sm" disabled={act.busy} onClick={() => void doAction(r, 'review')}>Record review</Button>
                  </div>
                )}
                {panel?.id === r.id && panel.kind === 'rollback' && (
                  <div className="flex flex-wrap items-end gap-2 rounded-md border border-down/40 p-2 md:col-span-2">
                    <Field label="Reason" className="min-w-[260px] flex-1"><Input value={rollbackReason} onChange={(e) => setRollbackReason(e.target.value)} placeholder="Why this version is withdrawn" /></Field>
                    <Button size="sm" variant="destructive" disabled={act.busy} onClick={() => void doAction(r, 'rollback')}><RotateCcw /> Roll back now</Button>
                  </div>
                )}
              </CardBody>
            </Card>
          ))}
        </div>

        <Card className="self-start">
          <CardHeader title="New model version" icon={<GitBranchPlus />} subtitle="Starts in SHADOW. Fails the anti-forgetting gate → REJECTED." />
          <CardBody className="space-y-2">
            <Field label="Model version"><Input value={form.modelVersion} onChange={(e) => setForm({ ...form, modelVersion: e.target.value })} placeholder="e.g. trend-v4" /></Field>
            <div className="grid grid-cols-3 gap-2">
              <Field label="Backtest expectancy"><Input type="number" step="0.0001" value={form.backtestExpectancy} onChange={(e) => setForm({ ...form, backtestExpectancy: e.target.value })} /></Field>
              <Field label="CI low"><Input type="number" step="0.0001" value={form.ciLow} onChange={(e) => setForm({ ...form, ciLow: e.target.value })} /></Field>
              <Field label="CI high"><Input type="number" step="0.0001" value={form.ciHigh} onChange={(e) => setForm({ ...form, ciHigh: e.target.value })} /></Field>
            </div>
            <div className="grid grid-cols-2 gap-2">
              <Field label="Quant strategy version id" hint="optional"><Input type="number" value={form.strategyId} onChange={(e) => setForm({ ...form, strategyId: e.target.value })} /></Field>
              <Field label="Replaces rollout" hint="optional">
                <select className="h-8 w-full rounded-md border border-input bg-background/60 px-2 text-[13px]" value={form.previousId} onChange={(e) => setForm({ ...form, previousId: e.target.value })}>
                  <option value="">none</option>
                  {data.map((r) => <option key={r.id} value={r.id}>#{r.id} {r.modelVersion} ({r.stage})</option>)}
                </select>
              </Field>
            </div>
            <Field label="Prior-regime metrics (JSON)" hint="anti-forgetting" error={metrics === 'invalid' ? 'Must be a JSON object of numbers' : undefined}><Textarea value={form.priorMetrics} onChange={(e) => setForm({ ...form, priorMetrics: e.target.value })} placeholder='{"2022_bear": 0.31, "2024_range": 0.18}' className="min-h-[48px] font-mono text-[11.5px]" /></Field>
            <Field label="Prior-regime thresholds (JSON)" error={thresholds === 'invalid' ? 'Must be a JSON object of numbers' : undefined}><Textarea value={form.priorThresholds} onChange={(e) => setForm({ ...form, priorThresholds: e.target.value })} placeholder='{"2022_bear": 0.25, "2024_range": 0.15}' className="min-h-[48px] font-mono text-[11.5px]" /></Field>
            <Field label="Note"><Input value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} /></Field>
            <Button onClick={() => void create()} disabled={act.busy || !formOk}><GitBranchPlus /> Create rollout</Button>
            <Help>The new version's metrics on each prior regime must stay at or above the thresholds; otherwise it is recorded as REJECTED and never sizes an order.</Help>
          </CardBody>
        </Card>
      </div>
    </div>
  )
}
