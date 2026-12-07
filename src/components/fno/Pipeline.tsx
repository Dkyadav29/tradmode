import { useEffect, useState } from 'react'
import { FlaskConical, Plus, Send, Trash2, Workflow } from 'lucide-react'
import { ApiError } from '@/api/client'
import { Badge, Card, CardBody, CardHeader, Field, Input, Select } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { Notice } from '@/components/common'
import { Table, TBody, TD, TH, THead, TR } from '@/components/ui/table'
import { cn } from '@/lib/utils'
import { fnoApi, type FnoLegInput, type FnoPipelineResult, type FnoSignalInput, type FnoStatus } from '@/api/fno'
import { ErrorLine, Help, JsonBlock, Pairs, Toggle, TypedConfirm, fmtN, nowIso, num, useAction, useLoader, when } from './shared'

const DRAFT_KEY = 'trdomode-fno-signal-draft'

interface Form {
  underlying: string; direction: 'LONG' | 'SHORT'; instrumentClass: FnoSignalInput['instrumentClass']; modelVersion: string; strategy: string
  entry: string; stop: string; target: string; prob: string; regime: string; regimeConf: string; metaViable: boolean; metaNetExpected: string
  vix: string; maxHoldSessions: string; orderType: 'LIMIT' | 'MARKET'; pointValue: string; signalKey: string
  retryAllowed: boolean; eventStrategyActive: boolean; expiryHoldValidated: boolean
}
interface LegRow { symbol: string; side: 'BUY' | 'SELL'; role: 'primary' | 'hedge'; price: string }
interface MicroForm { spot: string; callStrike: string; callOi: string; callOiOpen: string; putStrike: string; putOi: string; putOiOpen: string; breadth: string; divergence: string; source: string }
interface Draft { form: Form; legs: LegRow[]; micro: MicroForm; includeMicro: boolean }

const EMPTY: Draft = {
  form: { underlying: 'NIFTY', direction: 'LONG', instrumentClass: 'index_options', modelVersion: '', strategy: '', entry: '', stop: '', target: '', prob: '0.6', regime: 'TRENDING', regimeConf: '0.65', metaViable: true, metaNetExpected: '', vix: '', maxHoldSessions: '5', orderType: 'LIMIT', pointValue: '1', signalKey: '', retryAllowed: false, eventStrategyActive: false, expiryHoldValidated: false },
  legs: [{ symbol: '', side: 'BUY', role: 'primary', price: '' }],
  micro: { spot: '', callStrike: '', callOi: '', callOiOpen: '', putStrike: '', putOi: '', putOiOpen: '', breadth: '', divergence: '', source: '' },
  includeMicro: true,
}

function loadDraft(): Draft {
  try {
    const raw = localStorage.getItem(DRAFT_KEY)
    if (raw) {
      const d = JSON.parse(raw) as Draft
      return { ...EMPTY, ...d, form: { ...EMPTY.form, ...d.form }, micro: { ...EMPTY.micro, ...d.micro } }
    }
  } catch {
    /* ignore a corrupt draft */
  }
  return EMPTY
}

function build(d: Draft): { signal?: FnoSignalInput; errors: string[] } {
  const f = d.form
  const errors: string[] = []
  const entry = num(f.entry), stop = num(f.stop), prob = num(f.prob), regimeConf = num(f.regimeConf)
  if (!f.underlying.trim()) errors.push('underlying')
  if (!f.modelVersion.trim()) errors.push('model version')
  if (entry === null) errors.push('entry')
  if (stop === null) errors.push('stop')
  if (prob === null || prob < 0 || prob > 1) errors.push('probability (0–1)')
  if (regimeConf === null) errors.push('regime confidence')
  const legs: FnoLegInput[] = d.legs.filter((l) => l.symbol.trim()).map((l) => ({ symbol: l.symbol.trim().toUpperCase(), side: l.side, role: l.role, price: num(l.price) }))
  if (legs.length === 0) errors.push('at least one leg symbol')
  if (legs.length && !legs.some((l) => l.role === 'primary')) legs[0].role = 'primary'
  let micro: FnoSignalInput['micro'] = null
  if (d.includeMicro) {
    const spot = num(d.micro.spot)
    if (spot === null) errors.push('micro snapshot spot')
    else {
      const oi = (s: string, o: string, op: string) => (num(s) !== null && num(o) !== null ? { strike: num(s)!, oi: num(o)!, oiSessionOpen: num(op) ?? num(o)! } : null)
      micro = { asOf: nowIso(), spot, callOiAbove: oi(d.micro.callStrike, d.micro.callOi, d.micro.callOiOpen), putOiBelow: oi(d.micro.putStrike, d.micro.putOi, d.micro.putOiOpen), breadthAdvPct: num(d.micro.breadth), divergenceScore: num(d.micro.divergence), source: d.micro.source.trim() }
    }
  }
  if (errors.length) return { errors }
  return {
    errors,
    signal: {
      underlying: f.underlying.trim().toUpperCase(), direction: f.direction, legs, entry: entry!, stop: stop!, target: num(f.target), prob: prob!, regime: f.regime.trim() || 'default', regimeConf: regimeConf!,
      metaViable: f.metaViable, metaNetExpected: num(f.metaNetExpected), modelVersion: f.modelVersion.trim(), signalTs: nowIso(), strategy: f.strategy.trim(), maxHoldSessions: num(f.maxHoldSessions) ?? 5,
      instrumentClass: f.instrumentClass, micro, vix: num(f.vix), eventStrategyActive: f.eventStrategyActive, expiryHoldValidated: f.expiryHoldValidated, retryAllowed: f.retryAllowed,
      orderType: f.orderType, pointValue: num(f.pointValue) ?? 1, signalKey: f.signalKey.trim() || undefined,
    },
  }
}

const isVetoResult = (e: unknown): e is ApiError & { data: FnoPipelineResult } => e instanceof ApiError && e.status === 422 && !!e.data && typeof e.data === 'object' && 'orderRef' in (e.data as object)

export function Pipeline({ status, reloadStatus }: { status: FnoStatus; reloadStatus: () => Promise<void> }) {
  const act = useAction()
  const [draft, setDraft] = useState<Draft>(loadDraft)
  const [regId, setRegId] = useState(String(status.registrations[0]?.id ?? ''))
  const [useBrokerMargin, setUseBrokerMargin] = useState(false)
  const [confirmText, setConfirmText] = useState('')
  const [result, setResult] = useState<FnoPipelineResult | null>(null)
  const [lookup, setLookup] = useState(draft.form.underlying)
  const symbols = useLoader(() => (lookup.trim().length >= 3 ? fnoApi.contracts({ underlying: lookup.trim().toUpperCase(), limit: 600 }) : Promise.resolve(null)), [lookup])

  useEffect(() => {
    try {
      localStorage.setItem(DRAFT_KEY, JSON.stringify(draft))
    } catch {
      /* storage unavailable */
    }
  }, [draft])

  const f = draft.form
  const setF = <K extends keyof Form>(k: K, v: Form[K]) => setDraft((d) => ({ ...d, form: { ...d.form, [k]: v } }))
  const setM = <K extends keyof MicroForm>(k: K, v: string) => setDraft((d) => ({ ...d, micro: { ...d.micro, [k]: v } }))
  const setLeg = (i: number, patch: Partial<LegRow>) => setDraft((d) => ({ ...d, legs: d.legs.map((l, j) => (j === i ? { ...l, ...patch } : l)) }))
  const built = build(draft)
  const reg = status.registrations.find((r) => String(r.id) === regId)

  const blockers: string[] = []
  if (!reg) blockers.push('No Algo registration selected')
  if (reg && reg.status !== 'ACTIVE') blockers.push(`Registration ${reg.algoId} is ${reg.status} (V09)`)
  if (reg && reg.brokerStatus !== 'CONNECTED') blockers.push(`Broker session is ${reg.brokerStatus}; a same-day OAuth + 2FA login is required (V10)`)
  if (status.killSwitch.anyTriggered) blockers.push('Kill switch is triggered (V01)')
  if (status.phase.phase < 3) blockers.push(`Deployment phase ${status.phase.phase} · ${status.phase.name}; live orders need phase 3 or later (S07)`)
  if (!status.rollouts.some((r) => (r.stage === 'PARTIAL' || r.stage === 'FULL') && r.modelVersion === f.modelVersion.trim())) blockers.push(`No current rollout of model version "${f.modelVersion || '…'}" at PARTIAL or FULL (S06)`)
  const canLive = blockers.length === 0 && !!built.signal && confirmText === 'SUBMIT LIVE'

  const evaluate = async () => {
    if (!built.signal || !reg) return
    const r = await act.run(() => fnoApi.evaluate(reg.id, built.signal!, useBrokerMargin))
    if (r) {
      setResult(r)
      await reloadStatus()
    }
  }
  const submit = async () => {
    if (!built.signal || !reg || !canLive) return
    if (!window.confirm(`Send a LIVE order for ${built.signal.underlying} ${built.signal.direction} through ${reg.algoId}? The pipeline can still veto it; if it releases, real money is at risk.`)) return
    const r = await act.run(async () => {
      try {
        return await fnoApi.submit(reg.id, built.signal!)
      } catch (e) {
        if (isVetoResult(e)) return e.data
        throw e
      }
    })
    setConfirmText('')
    if (r) {
      setResult(r)
      await reloadStatus()
    }
  }

  const symbolList = symbols.data?.results ?? []
  const modelVersions = Array.from(new Set(status.rollouts.map((r) => r.modelVersion)))

  return (
    <div className="space-y-3">
      <Notice tone="info" title="BRD §4 — the seven-step pipeline, run exactly as the live path runs it">
        Evaluate runs steps 1–5 for real (signal gate, micro gate, event/VIX, sizing + margin, gateway preflight), constructs the orders and writes a SHADOW record; nothing is sent. Submit is the same code with sending enabled; it is refused unless the phase, rollout stage, registration and kill switch allow it. Without a micro-structure snapshot every signal is vetoed with V07, by design.
      </Notice>

      <div className="grid gap-3 lg:grid-cols-3">
        <div className="space-y-3 lg:col-span-2">
          <Card>
            <CardHeader title="Signal" icon={<Workflow />} subtitle="What the model asserts. The pipeline decides whether it becomes an order." actions={<Button size="xs" variant="ghost" onClick={() => setDraft(EMPTY)}>Reset form</Button>} />
            <CardBody className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <Field label="Algo registration" className="sm:col-span-2">
                <Select value={regId} onChange={(e) => setRegId(e.target.value)}>
                  <option value="">Select…</option>
                  {status.registrations.map((r) => <option key={r.id} value={r.id}>{r.algoId} · {r.strategyName} · {r.broker} ({r.status}, {r.brokerStatus})</option>)}
                </Select>
              </Field>
              <Field label="Underlying"><Input value={f.underlying} onChange={(e) => setF('underlying', e.target.value.toUpperCase())} onBlur={() => setLookup(f.underlying)} list="fno-underlyings" /></Field>
              <datalist id="fno-underlyings">{status.contracts.underlyings.map((u) => <option key={u} value={u} />)}</datalist>
              <Field label="Direction">
                <Select value={f.direction} onChange={(e) => setF('direction', e.target.value as Form['direction'])}><option>LONG</option><option>SHORT</option></Select>
              </Field>
              <Field label="Instrument class">
                <Select value={f.instrumentClass} onChange={(e) => setF('instrumentClass', e.target.value as Form['instrumentClass'])}>
                  <option value="index_options">index_options</option><option value="index_futures">index_futures</option><option value="stock_futures">stock_futures</option><option value="stock_options">stock_options</option>
                </Select>
              </Field>
              <Field label="Model version" hint="must be in rollout"><Input value={f.modelVersion} onChange={(e) => setF('modelVersion', e.target.value)} list="fno-models" placeholder={modelVersions[0] ?? 'e.g. trend-v3'} /></Field>
              <datalist id="fno-models">{modelVersions.map((m) => <option key={m} value={m} />)}</datalist>
              <Field label="Strategy label"><Input value={f.strategy} onChange={(e) => setF('strategy', e.target.value)} /></Field>
              <Field label="Signal key" hint="retry identity"><Input value={f.signalKey} onChange={(e) => setF('signalKey', e.target.value)} placeholder="auto: underlying:direction:model:date" /></Field>
              <Field label="Entry"><Input type="number" step="0.05" value={f.entry} onChange={(e) => setF('entry', e.target.value)} /></Field>
              <Field label="Stop (fixed at entry)"><Input type="number" step="0.05" value={f.stop} onChange={(e) => setF('stop', e.target.value)} /></Field>
              <Field label="Target" hint="optional"><Input type="number" step="0.05" value={f.target} onChange={(e) => setF('target', e.target.value)} /></Field>
              <Field label="Point value" hint="₹ per point per unit"><Input type="number" step="0.5" value={f.pointValue} onChange={(e) => setF('pointValue', e.target.value)} /></Field>
              <Field label="Directional probability"><Input type="number" step="0.01" min={0} max={1} value={f.prob} onChange={(e) => setF('prob', e.target.value)} /></Field>
              <Field label="Regime"><Input value={f.regime} onChange={(e) => setF('regime', e.target.value)} list="fno-regimes" /></Field>
              <datalist id="fno-regimes">{Object.keys(status.config.vix_bands).map((r) => <option key={r} value={r} />)}</datalist>
              <Field label="Regime confidence"><Input type="number" step="0.01" min={0} max={1} value={f.regimeConf} onChange={(e) => setF('regimeConf', e.target.value)} /></Field>
              <Field label="Meta-model net expected (₹)"><Input type="number" step="1" value={f.metaNetExpected} onChange={(e) => setF('metaNetExpected', e.target.value)} /></Field>
              <Field label="India VIX"><Input type="number" step="0.01" value={f.vix} onChange={(e) => setF('vix', e.target.value)} /></Field>
              <Field label="Max hold (sessions)"><Input type="number" step="1" min={1} value={f.maxHoldSessions} onChange={(e) => setF('maxHoldSessions', e.target.value)} /></Field>
              <Field label="Order type">
                <Select value={f.orderType} onChange={(e) => setF('orderType', e.target.value as Form['orderType'])}><option>LIMIT</option><option>MARKET</option></Select>
              </Field>
              <div className="flex flex-wrap items-center gap-4 sm:col-span-2 lg:col-span-4">
                <Toggle checked={f.metaViable} onChange={(v) => setF('metaViable', v)} label="Meta-model confirms viability after costs" />
                <Toggle checked={f.retryAllowed} onChange={(v) => setF('retryAllowed', v)} label="Allow one retry after a transient veto" />
                <Toggle checked={f.eventStrategyActive} onChange={(v) => setF('eventStrategyActive', v)} label="Event-specific strategy (may trade in a blackout)" />
                <Toggle checked={f.expiryHoldValidated} onChange={(v) => setF('expiryHoldValidated', v)} label="Expiry hold validated (skip 14:30 force-close)" />
              </div>
            </CardBody>
          </Card>

          <Card>
            <CardHeader title="Legs" subtitle="Hedges are released before the primary leg. Symbols come from the contract master; the lot size is re-read there at order construction." actions={<Button size="xs" variant="outline" onClick={() => setDraft((d) => ({ ...d, legs: [...d.legs, { symbol: '', side: 'BUY', role: 'hedge', price: '' }] }))}><Plus /> Add leg</Button>} />
            <CardBody className="space-y-2">
              <datalist id="fno-symbols">{symbolList.map((c) => <option key={c.symbol} value={c.symbol}>{`${c.type} ${c.expiry}${c.strike ? ' ' + c.strike : ''} lot ${c.lotSize}`}</option>)}</datalist>
              {draft.legs.map((l, i) => (
                <div key={i} className="grid gap-2 sm:grid-cols-[1fr_110px_110px_120px_auto]">
                  <Input aria-label="Symbol" value={l.symbol} onChange={(e) => setLeg(i, { symbol: e.target.value.toUpperCase() })} list="fno-symbols" placeholder={symbolList[0]?.symbol ?? 'NIFTY26JAN24000CE'} className="font-mono" />
                  <Select aria-label="Side" value={l.side} onChange={(e) => setLeg(i, { side: e.target.value as LegRow['side'] })}><option>BUY</option><option>SELL</option></Select>
                  <Select aria-label="Role" value={l.role} onChange={(e) => setLeg(i, { role: e.target.value as LegRow['role'] })}><option value="primary">primary</option><option value="hedge">hedge</option></Select>
                  <Input aria-label="Leg price" type="number" step="0.05" value={l.price} onChange={(e) => setLeg(i, { price: e.target.value })} placeholder="price (= entry)" />
                  <Button size="icon-sm" variant="ghost" aria-label="Remove leg" disabled={draft.legs.length === 1} onClick={() => setDraft((d) => ({ ...d, legs: d.legs.filter((_, j) => j !== i) }))}><Trash2 /></Button>
                </div>
              ))}
              {lookup.trim().length >= 3 && !symbols.loading && symbolList.length === 0 && <Help>No active contracts for {lookup.toUpperCase()} in the contract master. Load it under Contracts, or the series check fails (S04).</Help>}
            </CardBody>
          </Card>

          <Card>
            <CardHeader title="Micro-structure snapshot" subtitle={`Step 2 inputs as of now. Older than ${status.config.data_staleness_limit_sec}s is refused (S05).`} actions={<Toggle checked={draft.includeMicro} onChange={(v) => setDraft((d) => ({ ...d, includeMicro: v }))} label="Include snapshot" />} />
            {draft.includeMicro && (
              <CardBody className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
                <Field label="Spot"><Input type="number" step="0.05" value={draft.micro.spot} onChange={(e) => setM('spot', e.target.value)} /></Field>
                <Field label="Breadth (% advancing)"><Input type="number" step="0.1" value={draft.micro.breadth} onChange={(e) => setM('breadth', e.target.value)} /></Field>
                <Field label="Cash–futures divergence"><Input type="number" step="0.01" value={draft.micro.divergence} onChange={(e) => setM('divergence', e.target.value)} /></Field>
                <Field label="Feed / source" className="lg:col-span-2"><Input value={draft.micro.source} onChange={(e) => setM('source', e.target.value)} placeholder="licensed option-chain feed name" /></Field>
                <div className="rounded-md border p-2 lg:col-span-5">
                  <Help className="mb-2">Open interest at the gated strikes (V07: a long is refused while call OI above spot is rising; a short while put OI below spot is rising).</Help>
                  <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-6">
                    <Field label="Call strike above"><Input type="number" value={draft.micro.callStrike} onChange={(e) => setM('callStrike', e.target.value)} /></Field>
                    <Field label="Call OI now"><Input type="number" value={draft.micro.callOi} onChange={(e) => setM('callOi', e.target.value)} /></Field>
                    <Field label="Call OI at open"><Input type="number" value={draft.micro.callOiOpen} onChange={(e) => setM('callOiOpen', e.target.value)} /></Field>
                    <Field label="Put strike below"><Input type="number" value={draft.micro.putStrike} onChange={(e) => setM('putStrike', e.target.value)} /></Field>
                    <Field label="Put OI now"><Input type="number" value={draft.micro.putOi} onChange={(e) => setM('putOi', e.target.value)} /></Field>
                    <Field label="Put OI at open"><Input type="number" value={draft.micro.putOiOpen} onChange={(e) => setM('putOiOpen', e.target.value)} /></Field>
                  </div>
                </div>
              </CardBody>
            )}
          </Card>
        </div>

        <div className="space-y-3">
          <Card>
            <CardHeader title="Run" icon={<FlaskConical />} />
            <CardBody className="space-y-3">
              {built.errors.length > 0 && <Help>Missing or invalid: {built.errors.join(', ')}.</Help>}
              <Toggle checked={useBrokerMargin} onChange={setUseBrokerMargin} label="Use the broker basket-margin API (else local estimate, flagged as such)" />
              <Button className="w-full" variant="secondary" disabled={act.busy || !built.signal || !reg} onClick={() => void evaluate()}><FlaskConical /> Evaluate (dry run, records SHADOW)</Button>
              <div className="rounded-md border border-down/40 p-2">
                <div className="mb-1 text-[12px] font-semibold text-down">Live submission</div>
                {blockers.length > 0 ? (
                  <ul className="mb-2 list-disc pl-4 text-[11.5px] text-muted-foreground">{blockers.map((b) => <li key={b}>{b}</li>)}</ul>
                ) : (
                  <Help className="mb-2">All gateway preconditions this screen can see are met. The pipeline still applies every veto.</Help>
                )}
                <TypedConfirm id="fno-live-confirm" phrase="SUBMIT LIVE" value={confirmText} onChange={setConfirmText} />
                <Button className="mt-2 w-full" variant="destructive" disabled={act.busy || !canLive} onClick={() => void submit()}><Send /> Submit live order</Button>
              </div>
              <ErrorLine error={act.error} ok={act.ok} />
            </CardBody>
          </Card>

          {result && (
            <Card className={cn(result.released ? 'border-up/50' : result.veto ? 'border-down/50' : 'border-primary/40')}>
              <CardHeader title={<span className="flex items-center gap-2">Result <Badge tone={result.mode === 'dry_run' ? 'muted' : 'warn'}>{result.mode}</Badge>{result.released ? <Badge tone="up">RELEASED</Badge> : result.veto ? <Badge tone="down">{result.veto}</Badge> : <Badge tone="primary">SHADOW</Badge>}</span>} subtitle={<span className="font-mono">{result.orderRef}</span>} />
              <CardBody className="space-y-2">
                {result.reason && <div className="text-[12px]">{result.reason}</div>}
                {result.retryAfter && <Help>Transient veto: one retry allowed after {when(result.retryAfter)}.</Help>}
                <Table>
                  <THead><TR><TH>#</TH><TH>Step</TH><TH>Result</TH></TR></THead>
                  <TBody>
                    {result.steps.map((s) => (
                      <TR key={s.step}>
                        <TD className="num">{s.step}</TD>
                        <TD className="whitespace-normal">{s.name}</TD>
                        <TD className="whitespace-normal">{s.ok ? <Badge tone="up">ok</Badge> : <Badge tone="down">{s.veto ?? 'veto'}</Badge>}{s.reason && <div className="text-[11px] text-muted-foreground">{s.reason}</div>}</TD>
                      </TR>
                    ))}
                  </TBody>
                </Table>
                {result.size && <Pairs items={Object.entries(result.size).map(([k, v]) => [k, fmtN(v, 4)] as [string, string])} />}
                {result.margin && <Pairs items={Object.entries(result.margin).map(([k, v]) => [k, fmtN(v, 2)] as [string, string])} />}
                {result.orders.length > 0 && <div><Help className="mb-1">Orders constructed ({result.orders.length})</Help><JsonBlock value={result.orders} /></div>}
                {result.acks.length > 0 && <div><Help className="mb-1">Broker acknowledgements</Help><JsonBlock value={result.acks} /></div>}
                {result.exitPlans.length > 0 && <Help>Exit plans created: {result.exitPlans.join(', ')} (see Exits).</Help>}
              </CardBody>
            </Card>
          )}
        </div>
      </div>
    </div>
  )
}
