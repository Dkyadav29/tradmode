import { useState } from 'react'
import { ChevronRight, ClipboardCheck, Milestone, PenLine } from 'lucide-react'
import { Badge, Card, CardBody, CardHeader, Field, Input, Segmented, Textarea } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { LoadingState, Notice } from '@/components/common'
import { cn } from '@/lib/utils'
import { fnoApi, type FnoPhaseGate } from '@/api/fno'
import { Check, ErrorLine, Help, useAction, useLoader, when } from './shared'

function parseEvidence(text: string): Record<string, unknown> {
  const t = text.trim()
  if (!t) return {}
  if (t.startsWith('{')) {
    try {
      return JSON.parse(t) as Record<string, unknown>
    } catch {
      return { note: t }
    }
  }
  return { note: t }
}

export function Phases({ reloadStatus }: { reloadStatus: () => Promise<void> }) {
  const { data, error, loading, reload } = useLoader(fnoApi.phases)
  const act = useAction()
  const [openGate, setOpenGate] = useState<string | null>(null)
  const [evidence, setEvidence] = useState<Record<string, string>>({})
  const [kind, setKind] = useState<'exit' | 'entry'>('exit')
  const [note, setNote] = useState('')

  const refresh = async () => {
    await reload()
    await reloadStatus()
  }

  const gate = async (phase: number, g: FnoPhaseGate, passed: boolean) => {
    const id = `${phase}:${g.key}`
    const r = await act.run(() => fnoApi.phaseAction({ action: 'gate', phase, key: g.key, evidence: parseEvidence(evidence[id] ?? ''), passed }), `${g.label}: recorded as ${passed ? 'passed' : 'not passed'}`)
    if (r) {
      setOpenGate(null)
      await refresh()
    }
  }

  const sign = async () => {
    if (!data) return
    const phase = kind === 'exit' ? data.phase : data.phase + 1
    const r = await act.run(() => fnoApi.phaseAction({ action: 'signoff', phase, kind, note }), `Signed ${kind} of phase ${phase}`)
    if (r) {
      setNote('')
      await refresh()
    }
  }

  const advance = async () => {
    if (!data || !window.confirm(`Advance the deployment from phase ${data.phase} to phase ${data.canAdvance.to}? ${data.canAdvance.to !== null && data.canAdvance.to >= 3 ? 'Real orders become possible at the new size multiplier.' : ''}`)) return
    const r = await act.run(() => fnoApi.phaseAction({ action: 'advance' }), `Now in phase ${data.canAdvance.to}`)
    if (r) await refresh()
  }

  if (loading && !data) return <LoadingState label="Loading deployment phases" rows={6} />
  if (!data) return <ErrorLine error={error ?? 'Phases unavailable'} />

  const nextName = data.canAdvance.to !== null ? data.phases.find((p) => p.phase === data.canAdvance.to)?.name : null

  return (
    <div className="space-y-3">
      <Card className="border-primary/40">
        <CardHeader title={`Phase ${data.phase} · ${data.name}`} icon={<Milestone />} subtitle={`Entered ${when(data.enteredAt)}${data.entrySignedBy ? ` · signed by ${data.entrySignedBy}` : ''} · size multiplier ${data.sizeMultiplier * 100}%`}
          actions={<Button size="sm" disabled={!data.canAdvance.ok || act.busy} onClick={() => void advance()}><ChevronRight /> Advance to phase {data.canAdvance.to ?? '—'}{nextName ? ` · ${nextName}` : ''}</Button>} />
        <CardBody className="space-y-2">
          {data.canAdvance.ok ? (
            <Notice tone="info" title="Every gate is passed and both sign-offs are in place">The advance is logged with your account. Phases 3 and above also require all nine §10 sign-off conditions, which currently hold.</Notice>
          ) : (
            <div>
              <Help className="mb-1">Blocked from advancing:</Help>
              <ul className="list-disc space-y-0.5 pl-5 text-[12px]">{data.canAdvance.missing.map((m) => <li key={m}>{m}</li>)}</ul>
            </div>
          )}
          <ErrorLine error={act.error} ok={act.ok} />
        </CardBody>
      </Card>

      <div className="grid gap-3 lg:grid-cols-3">
        <div className="space-y-3 lg:col-span-2">
          {data.phases.map((p) => {
            const state = p.phase < data.phase ? 'done' : p.phase === data.phase ? 'current' : 'future'
            return (
              <Card key={p.phase} className={cn(state === 'current' && 'border-primary/50', state === 'future' && 'opacity-70')}>
                <CardHeader title={`Phase ${p.phase} · ${p.name}`} subtitle={`Duration ${p.duration}`} icon={<ClipboardCheck />}
                  actions={<Badge tone={state === 'done' ? 'up' : state === 'current' ? 'primary' : 'muted'}>{state === 'done' ? 'completed' : state === 'current' ? 'current' : 'ahead'}</Badge>} />
                <CardBody className="space-y-2">
                  {p.gates.map((g) => {
                    const id = `${p.phase}:${g.key}`
                    return (
                      <div key={g.key} className="rounded-md border p-2">
                        <div className="flex flex-wrap items-start justify-between gap-2">
                          <Check ok={g.passed} label={<span>{g.label} <Badge tone="outline" className="ml-1">{g.automatic ? 'automatic' : 'manual evidence'}</Badge></span>}
                            detail={g.passed ? `${g.automatic ? 'Evaluated from system records' : `Recorded by ${g.passedBy ?? '—'}`}${g.passedAt ? ` · ${when(g.passedAt)}` : ''}` : g.automatic ? 'Evaluated from system records on every load' : 'Needs recorded evidence from a named admin'} />
                          {!g.automatic && <Button size="xs" variant="outline" onClick={() => setOpenGate(openGate === id ? null : id)}><PenLine /> Evidence</Button>}
                        </div>
                        {Object.keys(g.evidence ?? {}).length > 0 && <div className="mt-1 text-[11px] text-muted-foreground">Evidence: {JSON.stringify(g.evidence)}</div>}
                        {openGate === id && (
                          <div className="mt-2 space-y-2">
                            <Textarea value={evidence[id] ?? ''} onChange={(e) => setEvidence({ ...evidence, [id]: e.target.value })} placeholder='Reference, numbers or JSON, e.g. {"vendor": "…", "contract": "C-1"}' />
                            <div className="flex gap-2">
                              <Button size="sm" disabled={act.busy} onClick={() => void gate(p.phase, g, true)}>Record as passed</Button>
                              <Button size="sm" variant="outline" disabled={act.busy} onClick={() => void gate(p.phase, g, false)}>Record as not passed</Button>
                            </div>
                          </div>
                        )}
                      </div>
                    )
                  })}
                </CardBody>
              </Card>
            )
          })}
        </div>

        <div className="space-y-3">
          <Card>
            <CardHeader title="Risk-owner sign-off" icon={<PenLine />} subtitle="Exit of the current phase and entry of the next, each with a note" />
            <CardBody className="space-y-2">
              <Segmented value={kind} onChange={setKind} options={[{ value: 'exit', label: `Exit phase ${data.phase}` }, { value: 'entry', label: `Enter phase ${data.phase + 1}`, disabled: data.canAdvance.to === null }]} />
              <Field label="Sign-off note (required)"><Input value={note} onChange={(e) => setNote(e.target.value)} placeholder="What was reviewed and why it is acceptable" /></Field>
              <Button size="sm" onClick={() => void sign()} disabled={act.busy || !note.trim()}>Sign</Button>
              <Help>Only an admin can sign. Once a risk owner is named under Configure, only that account can sign.</Help>
            </CardBody>
          </Card>
          <Card>
            <CardHeader title="Sign-offs recorded" subtitle="Latest first" />
            <CardBody className="space-y-1 text-[12px]">
              {data.signoffs.map((s) => <div key={`${s.phase}-${s.kind}-${s.at}`}><Badge tone="muted">phase {s.phase} {s.kind}</Badge> {s.by ?? '—'} · {when(s.at)}<div className="text-muted-foreground">{s.note}</div></div>)}
              {data.signoffs.length === 0 && <Help>None yet.</Help>}
            </CardBody>
          </Card>
          <Card>
            <CardHeader title="Phase history" />
            <CardBody className="space-y-1 text-[12px]">
              {data.history.map((h) => <div key={h.at}>{when(h.at)}: phase {h.from} → {h.to} by {h.by ?? '—'}</div>)}
              {data.history.length === 0 && <Help>The system has stayed in phase 0 since setup.</Help>}
            </CardBody>
          </Card>
        </div>
      </div>
    </div>
  )
}
