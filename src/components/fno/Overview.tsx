import { useState } from 'react'
import { Activity, ArrowRight, ListChecks, OctagonX, ShieldCheck } from 'lucide-react'
import { Badge, Card, CardBody, CardHeader, Field, Input } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { Stat } from '@/components/common'
import { cn } from '@/lib/utils'
import { fnoApi, type FnoStatus } from '@/api/fno'
import { Check, ErrorLine, Help, fmtN, useAction, when } from './shared'

type KillBody = Parameters<typeof fnoApi.killSwitch>[0]

/** What still stands between the current state and a live order, in the order the BRD's operating sequence expects. */
function nextSteps(s: FnoStatus): { label: string; tab: string }[] {
  const out: { label: string; tab: string }[] = []
  if (s.registrations.length === 0) out.push({ label: 'Register the exchange Algo ID, hosting and static IP for a broker connection', tab: 'registrations' })
  else if (!s.registrations.some((r) => r.status === 'ACTIVE')) out.push({ label: 'Activate a registration once the IP is whitelisted and the daily 2FA login is tested', tab: 'registrations' })
  if (s.contracts.count === 0) out.push({ label: 'Load the NSE contract master; lot sizes are read from it at order construction (V06)', tab: 'contracts' })
  if (!s.config.riskOwner) out.push({ label: 'Name the risk owner who signs phase gates and can halt the system', tab: 'config' })
  if (!s.drills.some((d) => d.passed)) out.push({ label: 'Run and log the kill-switch drill (required before the first live order)', tab: 'overview' })
  if (s.rollouts.length === 0) out.push({ label: 'Create a model rollout; it starts in SHADOW and sizes orders at 0%', tab: 'rollouts' })
  if (s.phase.phase < 3) out.push({ label: `Deployment phase ${s.phase.phase} (${s.phase.name}): live orders are refused until phase 3 (S07)`, tab: 'phases' })
  if (s.config.trading_capital === 0) out.push({ label: 'Trading capital is 0, so the risk budget is computed on broker net equity; set it explicitly if that is not intended', tab: 'config' })
  return out
}

export function Overview({ status, reload, onGoTo }: { status: FnoStatus; reload: () => Promise<void>; onGoTo: (tab: string) => void }) {
  const { busy, error, ok, run } = useAction()
  const [reason, setReason] = useState('')
  const [note, setNote] = useState('')
  const ks = status.killSwitch
  const triggered = ks.anyTriggered
  const steps = nextSteps(status)

  const act = async (body: KillBody, confirmText: string | null, success: string) => {
    if (confirmText && !window.confirm(confirmText)) return
    const r = await run(() => fnoApi.killSwitch(body), success)
    if (r) {
      setReason('')
      setNote('')
      await reload()
    }
  }

  const triggeredScopes = [
    ...(ks.global.triggered ? [{ id: undefined as number | undefined, label: 'global', sw: ks.global }] : []),
    ...status.registrations.filter((r) => r.killSwitch?.triggered).map((r) => ({ id: r.id, label: r.algoId, sw: r.killSwitch! })),
  ]

  return (
    <div className="space-y-3">
      <Card className={cn('p-3', triggered && 'border-down/60')}>
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
          <Stat label="Deployment phase" value={`${status.phase.phase} · ${status.phase.name}`} sub={`size multiplier ${status.phase.sizeMultiplier * 100}%`} />
          <Stat label="OPS cap" value={`${status.opsCap.cap} / s`} sub={`rolling ${status.opsCap.windowSec}s window · hard-coded`} title={Object.entries(status.opsCap.segments).map(([k, v]) => `${k}: ${v} in window`).join('\n') || 'no orders in the current window'} />
          <Stat label="Risk per trade" value={`${status.config.risk_per_trade_pct}%`} sub={`daily loss ${status.config.daily_loss_limit_pct}% · heat ${status.config.portfolio_heat_cap_pct}%`} />
          <Stat label="Cash rule" value={`${status.config.min_cash_ratio_pct}% cash`} sub={status.config.trading_capital ? `capital ₹${fmtN(status.config.trading_capital, 0)}` : 'capital: broker net equity'} />
          <Stat label="Contract master" value={fmtN(status.contracts.count, 0)} sub={status.contracts.underlyings.slice(0, 4).join(', ') || 'not loaded'} tone={status.contracts.count ? undefined : -1} />
          <Stat label="Execution log" value={fmtN(status.records.total, 0)} sub={`${status.records.vetoesToday} vetoes today · chain ${status.records.chain.ok ? 'intact' : 'BROKEN'}`} tone={status.records.chain.ok ? undefined : -1} />
        </div>
      </Card>

      <ErrorLine error={error} ok={ok} />

      <div className="grid gap-3 lg:grid-cols-3">
        <Card className={cn('lg:col-span-2', triggered ? 'border-down/60' : 'border-warn/40')}>
          <CardHeader title="Kill switch" icon={<OctagonX />} subtitle="Trigger cancels every pending order carrying the Algo ID, turns live orders off, revokes the broker session and rejects every incoming order at the gateway (V01). Re-arming needs a named admin and a note." />
          <CardBody className="grid gap-3 md:grid-cols-2">
            <div className="space-y-2 text-[12px]">
              <div>
                <span className="text-muted-foreground">Global switch: </span>
                {ks.global.triggered ? <span className="font-semibold text-down">TRIGGERED {when(ks.global.triggeredAt)} by {ks.global.triggeredBy ?? '—'} ({ks.global.reason || 'no reason'})</span> : <span className="text-up">armed</span>}
                {ks.global.resetAt ? <span className="text-muted-foreground"> · last re-armed {when(ks.global.resetAt)} by {ks.global.resetBy}: {ks.global.resetNote}</span> : null}
                <span className="text-muted-foreground"> · triggered {ks.global.triggerCount}×</span>
              </div>
              {status.registrations.map((r) => (
                <div key={r.id} className="flex flex-wrap items-center gap-2">
                  <span className="text-muted-foreground">{r.algoId} ({r.strategyName}, {r.broker}, {r.status}):</span>
                  {r.killSwitch?.triggered ? <span className="font-semibold text-down">TRIGGERED {when(r.killSwitch.triggeredAt)} · {r.killSwitch.pendingCancelled} pending cancelled</span> : <span className="text-up">armed</span>}
                  {!r.killSwitch?.triggered && !ks.global.triggered && (
                    <Button size="xs" variant="outline" disabled={busy} onClick={() => void act({ action: 'trigger', registrationId: r.id, reason: reason || 'manual trigger' }, `Trigger the kill switch for ${r.algoId} only?`, `Kill switch triggered for ${r.algoId}`)}>
                      Trigger {r.algoId}
                    </Button>
                  )}
                </div>
              ))}
              {status.registrations.length === 0 && <Help>No Algo registration yet. The global switch still gates every order; register the Algo ID under Registrations once the broker has whitelisted the static IP.</Help>}
            </div>
            <div className="space-y-2">
              {!ks.global.triggered && (
                <>
                  <Field label="Reason"><Input placeholder="Why the system is being halted" value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
                  <Button variant="destructive" disabled={busy} onClick={() => void act({ action: 'trigger', reason: reason || 'manual trigger' }, 'Trigger the GLOBAL kill switch? Pending orders are cancelled, live orders are turned off and broker sessions are revoked.', 'Global kill switch triggered')}>
                    <OctagonX /> Trigger kill switch (all algos)
                  </Button>
                </>
              )}
              {triggeredScopes.length > 0 && (
                <>
                  <Field label="Re-arm note (required)"><Input placeholder="What was fixed and who approved re-arming" value={note} onChange={(e) => setNote(e.target.value)} /></Field>
                  <div className="flex flex-wrap gap-2">
                    {triggeredScopes.map((t) => (
                      <Button key={t.label} variant="outline" disabled={busy || !note.trim()} onClick={() => void act({ action: 'reset', registrationId: t.id, note }, `Re-arm the ${t.label} kill switch? Only do this after the cause has been resolved.`, `${t.label} switch re-armed`)}>
                        <ShieldCheck /> Re-arm {t.label}
                      </Button>
                    ))}
                  </div>
                </>
              )}
              <div className="flex flex-wrap gap-2 pt-1">
                {status.registrations.map((r) => (
                  <Button key={r.id} size="sm" variant="outline" disabled={busy || triggered} onClick={() => void act({ action: 'drill', registrationId: r.id }, `Run and log the kill-switch drill for ${r.algoId}? Pending orders with this tag are cancelled, a post-trigger order is attempted and must be rejected, then the switch is re-armed.`, `Drill logged for ${r.algoId}`)}>
                    Run drill · {r.algoId}
                  </Button>
                ))}
              </div>
              {status.drills.length > 0 ? (
                <Help>
                  Last drill {when(status.drills[0].triggeredAt)} by {status.drills[0].operator}: {status.drills[0].pendingCancelled} pending cancelled, post-trigger attempt {status.drills[0].postTriggerAttemptRejected ? `rejected (${status.drills[0].rejectionCode})` : 'NOT rejected'} · <span className={status.drills[0].passed ? 'text-up' : 'text-down'}>{status.drills[0].passed ? 'PASSED' : 'FAILED'}</span>
                </Help>
              ) : (
                <Help>No drill logged yet. The BRD requires one before the first live order.</Help>
              )}
            </div>
          </CardBody>
        </Card>

        <Card>
          <CardHeader title="What is next" icon={<ListChecks />} subtitle={steps.length ? `${steps.length} step(s) before live orders` : 'Nothing outstanding on this screen'} />
          <CardBody className="space-y-1.5">
            {steps.map((s) => (
              <button key={s.label} type="button" onClick={() => onGoTo(s.tab)} className="flex w-full items-start gap-2 rounded-md border px-2 py-1.5 text-left text-[12px] hover:bg-accent">
                <ArrowRight className="mt-0.5 size-3.5 shrink-0 text-primary" />
                <span>{s.label}</span>
              </button>
            ))}
            {steps.length === 0 && <Help>Registrations, contract master, risk owner, drill and rollout are in place. Phase gates decide the rest.</Help>}
          </CardBody>
        </Card>
      </div>

      <div className="grid gap-3 lg:grid-cols-2">
        <Card>
          <CardHeader title="Sign-off conditions (BRD §10)" icon={<ShieldCheck />} subtitle={status.signoff.missing.length ? `${status.signoff.missing.length} condition(s) outstanding` : 'All nine conditions hold'} />
          <CardBody className="space-y-1.5">
            {status.signoff.items.map((i) => <Check key={i.key} ok={i.ok} label={i.label} />)}
          </CardBody>
        </Card>
        <Card>
          <CardHeader title="Current model rollouts (BRD §7)" icon={<Activity />} subtitle="Shadow (no orders) → partial 25% → full. Two negative deflated weeks roll back." actions={<Button size="xs" variant="ghost" onClick={() => onGoTo('rollouts')}>Manage</Button>} />
          <CardBody className="space-y-2 text-[12px]">
            {status.rollouts.length === 0 && <Help>No model version is in rollout; the live path refuses every signal (S06).</Help>}
            {status.rollouts.map((r) => (
              <div key={r.id} className="rounded border p-2">
                <div className="flex flex-wrap items-center gap-2"><span className="font-semibold">{r.modelVersion}</span><Badge tone={r.stage === 'FULL' ? 'up' : r.stage === 'PARTIAL' ? 'warn' : 'muted'}>{r.stage}</Badge><span className="text-muted-foreground">size {r.sizeMultiplier * 100}%</span></div>
                <div className="text-muted-foreground">{r.sessions} sessions · {r.trades} trades · realised {r.realisedExpectancy === null ? '—' : fmtN(r.realisedExpectancy, 4)} vs CI [{r.ci[0]}, {r.ci[1]}]</div>
                {r.gate.reasons.length > 0 && <div className="text-warn">{r.gate.reasons.join('; ')}</div>}
              </div>
            ))}
          </CardBody>
        </Card>
      </div>
    </div>
  )
}
