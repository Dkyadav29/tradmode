import { useEffect, useMemo, useState } from 'react'
import { History, Lock, Save, SlidersHorizontal } from 'lucide-react'
import { Badge, Card, CardBody, CardHeader, Field, Input } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { LoadingState, Notice } from '@/components/common'
import { Table, TBody, TD, TH, THead, TR } from '@/components/ui/table'
import { fnoApi, type FnoConfig, type FnoConfigChanges, type FnoStatus } from '@/api/fno'
import { ErrorLine, Help, MapEditor, fmtN, num, useAction, useLoader, when } from './shared'

type NumKey = 'risk_per_trade_pct' | 'daily_loss_limit_pct' | 'portfolio_heat_cap_pct' | 'min_cash_ratio_pct' | 'trading_capital' | 'directional_prob_threshold' | 'regime_confidence_threshold'
  | 'breadth_long_min_pct' | 'breadth_short_max_pct' | 'oi_rise_tolerance_pct' | 'divergence_threshold' | 'vix_reduce_factor' | 'event_vix_sessions' | 'data_staleness_limit_sec'
  | 'margin_quote_max_age_sec' | 'retry_cooldown_sec' | 'max_retries_per_session'

interface Spec { key: NumKey; label: string; help: string; step: number; unit?: string; baseline?: { value: number; kind: 'max' | 'min' } }

const GROUPS: { title: string; brd: string; fields: Spec[] }[] = [
  { title: 'Risk budget', brd: 'BRD §3.3 — every value here is a pre-trade veto, not advice', fields: [
    { key: 'risk_per_trade_pct', label: 'Risk per trade', unit: '% of capital', step: 0.05, help: 'Lots = floor(capital × this ÷ loss per lot). BRD baseline 0.5%.', baseline: { value: 0.5, kind: 'max' } },
    { key: 'daily_loss_limit_pct', label: 'Daily loss limit', unit: '%', step: 0.1, help: 'New entries are refused (S03) once the session loss reaches this. Baseline 1.5%.', baseline: { value: 1.5, kind: 'max' } },
    { key: 'portfolio_heat_cap_pct', label: 'Portfolio heat cap', unit: '%', step: 0.1, help: 'Sum of open entry-to-stop risk. Baseline 4%.', baseline: { value: 4, kind: 'max' } },
    { key: 'min_cash_ratio_pct', label: 'Minimum cash share of margin', unit: '%', step: 1, help: 'The 50:50 rule (V04). Below 50% the §10 sign-off condition fails.', baseline: { value: 50, kind: 'min' } },
    { key: 'trading_capital', label: 'Trading capital', unit: '₹', step: 1000, help: '0 = use the broker-reported net equity at signal time.' },
  ] },
  { title: 'Signal gate (step 1)', brd: 'BRD §4', fields: [
    { key: 'directional_prob_threshold', label: 'Directional probability', step: 0.01, help: 'Signals below this probability are refused (S01).' },
    { key: 'regime_confidence_threshold', label: 'Regime confidence', step: 0.01, help: 'Minimum regime-model confidence (S01).' },
  ] },
  { title: 'Micro-structure gate (step 2)', brd: 'BRD §4 — V07 strike OI, S10 breadth, V08 divergence', fields: [
    { key: 'breadth_long_min_pct', label: 'Breadth for longs', unit: '% advancing', step: 1, help: 'Long index trades need at least this share of constituents advancing.' },
    { key: 'breadth_short_max_pct', label: 'Breadth contradicting shorts', unit: '% advancing', step: 1, help: 'A short is contradicted when advancing share is at or above this.' },
    { key: 'oi_rise_tolerance_pct', label: 'OI rise tolerance', unit: '%', step: 0.5, help: 'Open interest at the gated strike counts as rising above this session change.' },
    { key: 'divergence_threshold', label: 'Cash vs futures divergence', step: 0.05, help: 'Divergence score above which entries are vetoed (V08).' },
  ] },
  { title: 'Volatility and events (step 3)', brd: 'BRD §4 — VIX × (1 + event weight) before binary events', fields: [
    { key: 'vix_reduce_factor', label: 'Size factor near the band', step: 0.05, help: 'Multiplier when adjusted VIX is within 10% above the band; further above is a veto (S02).' },
    { key: 'event_vix_sessions', label: 'Event VIX window', unit: 'sessions', step: 1, help: 'Sessions before a binary event in which VIX is scaled by the event weight.' },
  ] },
  { title: 'Data, margin and retries', brd: 'BRD §4 steps 4–6 and the retry policy', fields: [
    { key: 'data_staleness_limit_sec', label: 'Data staleness limit', unit: 's', step: 1, help: 'A snapshot older than this is refused (S05). Baseline 10 s.', baseline: { value: 10, kind: 'max' } },
    { key: 'margin_quote_max_age_sec', label: 'Margin quote max age', unit: 's', step: 5, help: 'A broker basket-margin quote older than this is not used for release (S08).', baseline: { value: 60, kind: 'max' } },
    { key: 'retry_cooldown_sec', label: 'Retry cooldown', unit: 's', step: 5, help: 'Wait before the single permitted re-attempt of a transient veto.' },
    { key: 'max_retries_per_session', label: 'Retries per signal per session', step: 1, help: 'BRD allows one. Beyond it the signal is refused (S09).', baseline: { value: 1, kind: 'max' } },
  ] },
]

const draftFrom = (c: FnoConfig) => Object.fromEntries(GROUPS.flatMap((g) => g.fields).map((f) => [f.key, String(c[f.key])])) as Record<NumKey, string>
const sortKeys = (o: Record<string, number>) => JSON.stringify(Object.fromEntries(Object.entries(o).sort(([a], [b]) => a.localeCompare(b))))

function diff(cfg: FnoConfig, draft: Record<NumKey, string>, vix: Record<string, number>, lat: Record<string, number>, closeTime: string, owner: string) {
  const changes: FnoConfigChanges = {}
  const rows: { key: string; before: string; after: string }[] = []
  const invalid: string[] = []
  const warnings: string[] = []
  for (const f of GROUPS.flatMap((g) => g.fields)) {
    const n = num(draft[f.key])
    if (n === null || n < 0) {
      invalid.push(f.label)
      continue
    }
    if (f.baseline && ((f.baseline.kind === 'max' && n > f.baseline.value) || (f.baseline.kind === 'min' && n < f.baseline.value))) warnings.push(`${f.label} ${n}${f.unit ? ' ' + f.unit : ''} is ${f.baseline.kind === 'max' ? 'above' : 'below'} the BRD baseline of ${f.baseline.value}`)
    if (Math.abs(n - cfg[f.key]) > 1e-9) {
      changes[f.key] = n
      rows.push({ key: f.label, before: fmtN(cfg[f.key], 6), after: fmtN(n, 6) })
    }
  }
  if (sortKeys(vix) !== sortKeys(cfg.vix_bands)) {
    changes.vix_bands = vix
    rows.push({ key: 'VIX bands', before: JSON.stringify(cfg.vix_bands), after: JSON.stringify(vix) })
  }
  if (sortKeys(lat) !== sortKeys(cfg.signal_latency_limit_sec)) {
    changes.signal_latency_limit_sec = lat
    rows.push({ key: 'Signal latency limits', before: JSON.stringify(cfg.signal_latency_limit_sec), after: JSON.stringify(lat) })
  }
  const curTime = cfg.expiry_force_close_time.slice(0, 5)
  if (!/^\d{2}:\d{2}$/.test(closeTime)) invalid.push('Expiry force-close time')
  else if (closeTime !== curTime) {
    changes.expiry_force_close_time = closeTime
    rows.push({ key: 'Expiry force-close (IST)', before: curTime, after: closeTime })
    if (closeTime > '14:30') warnings.push(`Expiry force-close ${closeTime} is later than the BRD's 14:30 IST`)
  }
  const o = owner.trim()
  if (o.toLowerCase() !== (cfg.riskOwner ?? '').toLowerCase()) {
    changes.riskOwner = o || null
    rows.push({ key: 'Risk owner', before: cfg.riskOwner ?? '—', after: o || '—' })
  }
  return { changes, rows, invalid, warnings }
}

export function ConfigPanel({ status, reloadStatus }: { status: FnoStatus; reloadStatus: () => Promise<void> }) {
  const { data, error, loading, reload } = useLoader(fnoApi.config)
  const act = useAction()
  const cfg = data?.config
  const [draft, setDraft] = useState<Record<NumKey, string> | null>(null)
  const [vix, setVix] = useState<Record<string, number>>({})
  const [lat, setLat] = useState<Record<string, number>>({})
  const [closeTime, setCloseTime] = useState('14:30')
  const [owner, setOwner] = useState('')
  const [note, setNote] = useState('')
  const [editorKey, setEditorKey] = useState(0)

  useEffect(() => {
    if (!cfg) return
    setDraft(draftFrom(cfg))
    setVix(cfg.vix_bands)
    setLat(cfg.signal_latency_limit_sec)
    setCloseTime(cfg.expiry_force_close_time.slice(0, 5))
    setOwner(cfg.riskOwner ?? '')
    setEditorKey((k) => k + 1)
  }, [cfg])

  const d = useMemo(() => (cfg && draft ? diff(cfg, draft, vix, lat, closeTime, owner) : null), [cfg, draft, vix, lat, closeTime, owner])

  const save = async () => {
    if (!d || !d.rows.length) return
    const r = await act.run(() => fnoApi.updateConfig(d.changes, note), `Saved ${d.rows.length} change(s) with approval note`)
    if (r) {
      setNote('')
      await reload()
      await reloadStatus()
    }
  }

  if (loading && !cfg) return <LoadingState label="Loading F&O configuration" rows={6} />
  if (!cfg || !draft || !d) return <ErrorLine error={error ?? 'Configuration unavailable'} />

  return (
    <div className="space-y-3">
      <Notice tone="info" title="Every parameter here is a veto the pipeline enforces">
        Changes take effect on the next signal, are written to the change log with the approver and note, and are refused without a note. Values the BRD fixes in code (OPS cap, lot table, cost schedule) are shown at the bottom and cannot be edited here.
      </Notice>

      <div className="grid gap-3 lg:grid-cols-2">
        {GROUPS.map((g) => (
          <Card key={g.title}>
            <CardHeader title={g.title} subtitle={g.brd} icon={<SlidersHorizontal />} />
            <CardBody className="grid gap-3 sm:grid-cols-2">
              {g.fields.map((f) => (
                <Field key={f.key} label={f.label} hint={f.unit}>
                  <div>
                    <Input type="number" step={f.step} min={0} value={draft[f.key]} onChange={(e) => setDraft({ ...draft, [f.key]: e.target.value })} aria-label={f.label} />
                    <Help className="mt-1">{f.help}</Help>
                  </div>
                </Field>
              ))}
            </CardBody>
          </Card>
        ))}

        <Card>
          <CardHeader title="VIX bands by regime" subtitle="Maximum adjusted VIX per regime; 'default' applies to any other regime (S02)" icon={<SlidersHorizontal />} />
          <CardBody>
            <MapEditor key={`vix-${editorKey}`} value={vix} onChange={setVix} keyLabel="Regime" valueLabel="Max VIX" suggestions={['default', 'TRENDING', 'RANGING', 'VOLATILE']} step={0.5} />
          </CardBody>
        </Card>
        <Card>
          <CardHeader title="Signal latency limits" subtitle="Seconds from signal timestamp to gateway per instrument class (S12). BRD: 3 s index options, 5 s stock futures" icon={<SlidersHorizontal />} />
          <CardBody>
            <MapEditor key={`lat-${editorKey}`} value={lat} onChange={setLat} keyLabel="Instrument class" valueLabel="Seconds" suggestions={['index_options', 'stock_futures', 'index_futures', 'stock_options']} step={0.5} />
          </CardBody>
        </Card>

        <Card>
          <CardHeader title="Exit policy" subtitle="BRD §5 — stops are fixed at entry; only this clock is configurable" icon={<SlidersHorizontal />} />
          <CardBody>
            <Field label="Expiry force-close time (IST)" hint="short option legs">
              <div>
                <Input type="time" value={closeTime} onChange={(e) => setCloseTime(e.target.value)} className="w-40" />
                <Help className="mt-1">Short CE/PE legs are closed or rolled by this time on expiry day unless the strategy's expiry-hold was validated.</Help>
              </div>
            </Field>
          </CardBody>
        </Card>
        <Card>
          <CardHeader title="Governance" subtitle="BRD §10 — the human with authority to halt the system" icon={<SlidersHorizontal />} />
          <CardBody>
            <Field label="Risk owner (admin email)">
              <div>
                <Input type="email" placeholder="admin@example.com — leave empty to clear" value={owner} onChange={(e) => setOwner(e.target.value)} />
                <Help className="mt-1">Must be an existing admin account. Once named, only the risk owner can sign phase exits and entries.</Help>
              </div>
            </Field>
          </CardBody>
        </Card>
      </div>

      <Card className={d.rows.length ? 'border-primary/50' : undefined}>
        <CardHeader title="Pending changes" icon={<Save />} subtitle={d.rows.length ? `${d.rows.length} parameter(s) differ from the saved configuration` : 'No unsaved changes'} />
        <CardBody className="space-y-2">
          {d.invalid.length > 0 && <ErrorLine error={`Not a valid number: ${d.invalid.join(', ')}`} />}
          {d.warnings.map((w) => <Notice key={w} tone="warn">{w}. The change is allowed with a logged approval, but the deviation stays visible in the change log.</Notice>)}
          {d.rows.length > 0 && (
            <Table>
              <THead><TR><TH>Parameter</TH><TH>Saved</TH><TH>New</TH></TR></THead>
              <TBody>{d.rows.map((r) => <TR key={r.key}><TD>{r.key}</TD><TD className="num text-muted-foreground">{r.before}</TD><TD className="num font-semibold">{r.after}</TD></TR>)}</TBody>
            </Table>
          )}
          <div className="flex flex-wrap items-end gap-2">
            <Field label="Approval note (required)" className="min-w-[280px] flex-1"><Input placeholder="Who approved this and why" value={note} onChange={(e) => setNote(e.target.value)} /></Field>
            <Button onClick={() => void save()} disabled={act.busy || !d.rows.length || !!d.invalid.length || !note.trim()}><Save /> Save with approval</Button>
            <Button variant="ghost" disabled={act.busy || !d.rows.length} onClick={() => { setDraft(draftFrom(cfg)); setVix(cfg.vix_bands); setLat(cfg.signal_latency_limit_sec); setCloseTime(cfg.expiry_force_close_time.slice(0, 5)); setOwner(cfg.riskOwner ?? ''); setEditorKey((k) => k + 1) }}>Discard</Button>
          </div>
          <ErrorLine error={act.error} ok={act.ok} />
          <Help>Last saved {when(cfg.updatedAt)}.</Help>
        </CardBody>
      </Card>

      <div className="grid gap-3 lg:grid-cols-2">
        <Card>
          <CardHeader title="Fixed in code by the BRD" icon={<Lock />} subtitle="Changing these means a code change, a test run and a new sign-off" />
          <CardBody className="space-y-2 text-[12px]">
            <div><span className="text-muted-foreground">Order-per-second cap: </span><Badge tone="muted">{status.opsCap.cap} / s</Badge> over a rolling {status.opsCap.windowSec} s window per segment, in the order gateway (SEBI retail algo ceiling of 10 with safety margin).</div>
            <div><span className="text-muted-foreground">Cost schedule: </span>FY 2026-27 statutory rates; options STT 0.15% on sell premium, futures 0.05% on sell notional, stamp 0.003% / 0.002%, SEBI ₹10 per crore, GST 18%. An admin ChargeSchedule for segment FO in /admin overrides it.</div>
            <div className="text-muted-foreground">Index lot sizes (NSE circular FAOP70616, from the January 2026 series; the lot used on an order is always re-read from the contract master):</div>
            <Table>
              <THead><TR><TH>Underlying</TH><TH className="text-right">Lot</TH><TH>Effective</TH><TH>Circular</TH></TR></THead>
              <TBody>
                {status.contracts.lotRevisions.map((r) => <TR key={`${r.underlying}-${r.effectiveFrom}`}><TD>{r.underlying}</TD><TD className="num text-right">{r.lotSize}</TD><TD>{r.effectiveFrom}</TD><TD className="text-muted-foreground">{r.circular}</TD></TR>)}
                {status.contracts.lotRevisions.length === 0 && <TR><TD colSpan={4} className="text-muted-foreground">Not seeded yet (Contracts tab → Seed lot revisions).</TD></TR>}
              </TBody>
            </Table>
          </CardBody>
        </Card>
        <Card>
          <CardHeader title="Change log" icon={<History />} subtitle="Append-only. Every change carries its approver and note." />
          <div className="max-h-[420px] overflow-auto">
            <Table>
              <THead><TR><TH>When (IST)</TH><TH>By</TH><TH>Note</TH><TH>Changes</TH></TR></THead>
              <TBody>
                {(data?.changes ?? []).map((c) => (
                  <TR key={c.ts}>
                    <TD className="text-muted-foreground">{when(c.ts)}</TD>
                    <TD>{c.by ?? '—'}</TD>
                    <TD className="whitespace-normal">{c.note}</TD>
                    <TD className="whitespace-normal text-[11px]">{Object.keys(c.after).map((k) => <div key={k}><span className="font-mono">{k}</span>: <span className="text-muted-foreground">{JSON.stringify(c.before[k])}</span> → <span className="font-semibold">{JSON.stringify(c.after[k])}</span></div>)}</TD>
                  </TR>
                ))}
                {(data?.changes ?? []).length === 0 && <TR><TD colSpan={4} className="text-muted-foreground">No changes recorded.</TD></TR>}
              </TBody>
            </Table>
          </div>
        </Card>
      </div>
    </div>
  )
}
