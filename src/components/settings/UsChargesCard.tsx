import { useEffect, useState } from 'react'
import { RotateCcw, Save } from 'lucide-react'
import type { UsChargeConfig } from '@/types'
import { US_DEFAULT_CHARGE_CONFIG, computeChargesUS, isUsConfig } from '@/lib/charges'
import { Badge, Card, CardBody, CardHeader, Field, Input } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { Notice } from '@/components/common'
import { useAppStore } from '@/store/useAppStore'
import { fmtINR } from '@/lib/utils'

const LIMITS: Record<Exclude<keyof UsChargeConfig, 'market' | 'profileName' | 'lastReviewed'>, [number, number, string, string]> = {
  commissionPerOrder: [0, 100, 'Commission per order ($)', '0.01'],
  commissionPerShare: [0, 1, 'Commission per share ($)', '0.0001'],
  commissionMin: [0, 100, 'Minimum commission ($)', '0.01'],
  secFeePerMillion: [0, 1000, 'SEC fee ($ per $1M sold)', '0.01'],
  tafPerShare: [0, 0.01, 'FINRA TAF ($ per share sold)', '0.000001'],
  tafMax: [0, 100, 'FINRA TAF cap per trade ($)', '0.01'],
}

/** Charge rates for US equities (commission + SEC fee + FINRA TAF). */
export function UsChargesCard() {
  const cfg = useAppStore((s) => s.chargeConfig)
  const source = useAppStore((s) => s.chargeSource)
  const save = useAppStore((s) => s.setChargeConfig)
  const resetToDefault = useAppStore((s) => s.resetChargeConfig)
  const current = isUsConfig(cfg) ? cfg : US_DEFAULT_CHARGE_CONFIG
  const [draft, setDraft] = useState<UsChargeConfig>(current)
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null)
  useEffect(() => setDraft(current), [current])

  const errors = Object.entries(LIMITS)
    .filter(([k, [min, max]]) => {
      const v = draft[k as keyof typeof LIMITS]
      return !Number.isFinite(v) || v < min || v > max
    })
    .map(([, [min, max, label]]) => `${label} must be ${min}–${max}`)
  if (!draft.profileName.trim()) errors.push('Profile name is required')
  const dirty = JSON.stringify(draft) !== JSON.stringify(current)
  const buy = computeChargesUS(draft, 'BUY', 100, 100).total
  const sell = computeChargesUS(draft, 'SELL', 100, 100).total

  const onSave = async () => {
    setMsg(null)
    try {
      await save(draft)
      setMsg({ ok: true, text: 'Saved' })
    } catch (e) {
      setMsg({ ok: false, text: e instanceof Error ? e.message : String(e) })
    }
  }

  return (
    <Card id="charges">
      <CardHeader title="Transaction charge rates · US stocks" subtitle="Used by the order ticket, expense calculator, journal and backtests" actions={<Badge tone="warn">Estimates — verify with your broker</Badge>} />
      <CardBody className="space-y-3">
        <Notice tone="warn">
          Most US brokers charge no commission on stock trades. Regulatory fees apply to sells only: the SEC Section 31 fee and the FINRA Trading Activity Fee. Both rates change during the year; check the current values with your broker.
        </Notice>
        {source && (
          <p className="text-[11.5px] text-muted-foreground">
            In use: {source.kind === 'custom' ? <>your saved rates (“{source.name}”)</> : <>the platform default “{source.name}”</>}. The server applies these to every US order.
          </p>
        )}
        <div className="grid grid-cols-2 gap-2">
          <Field label="Broker profile name"><Input value={draft.profileName} maxLength={60} onChange={(e) => setDraft({ ...draft, profileName: e.target.value })} /></Field>
          <Field label="Rates last reviewed"><Input value={draft.lastReviewed} maxLength={80} onChange={(e) => setDraft({ ...draft, lastReviewed: e.target.value })} /></Field>
        </div>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
          {(Object.keys(LIMITS) as (keyof typeof LIMITS)[]).map((k) => (
            <Field key={k} label={LIMITS[k][2]}>
              <Input type="number" step={LIMITS[k][3]} min={LIMITS[k][0]} max={LIMITS[k][1]} value={draft[k]} onChange={(e) => setDraft({ ...draft, [k]: Number(e.target.value) })} />
            </Field>
          ))}
        </div>
        <p className="text-[11.5px] text-muted-foreground">
          Preview — 100 shares at $100: buy charges <span className="num text-foreground">{fmtINR(buy)}</span>, sell charges <span className="num text-foreground">{fmtINR(sell)}</span>.
        </p>
        {errors.length > 0 && <p role="alert" className="text-[11.5px] text-down">{errors.join(' · ')}</p>}
        {msg && <p role="status" className={`text-[11.5px] ${msg.ok ? 'text-up' : 'text-down'}`}>{msg.text}</p>}
        <div className="flex flex-wrap justify-end gap-2">
          <Button variant="ghost" size="sm" onClick={() => setDraft({ ...US_DEFAULT_CHARGE_CONFIG })}><RotateCcw /> Load example defaults</Button>
          {source?.kind === 'custom' && <Button variant="ghost" size="sm" onClick={() => void resetToDefault()}>Use platform default</Button>}
          <Button variant="outline" size="sm" disabled={!dirty} onClick={() => setDraft(current)}>Discard changes</Button>
          <Button size="sm" disabled={!dirty || errors.length > 0} onClick={() => void onSave()}><Save /> Save rates</Button>
        </div>
      </CardBody>
    </Card>
  )
}
