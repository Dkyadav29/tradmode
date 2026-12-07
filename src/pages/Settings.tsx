import { useEffect, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { useForm } from 'react-hook-form'
import { zodResolver } from '@hookform/resolvers/zod'
import { z } from 'zod'
import { Moon, RotateCcw, Save, Sun, Trash2 } from 'lucide-react'
import { api } from '@/api/client'
import type { ChargeConfig } from '@/types'
import { DEFAULT_CHARGE_CONFIG, computeCharges, isUsConfig } from '@/lib/charges'
import { UsChargesCard } from '@/components/settings/UsChargesCard'
import { currentMarket } from '@/lib/market'
import { Badge, Card, CardBody, CardHeader, Field, Input, Select, Segmented } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent } from '@/components/ui/overlays'
import { DataSourceBadge, Notice, PageHeader } from '@/components/common'
import { DATA_SOURCE } from '@/data/provider'
import { useAppStore } from '@/store/useAppStore'
import { fmtINR } from '@/lib/utils'
import { marketInfo } from '@/lib/market'

const pct = (max: number) => z.coerce.number({ invalid_type_error: 'Number required' }).min(0, 'Cannot be negative').max(max, `Must be ≤ ${max}`)
const rule = z.object({ mode: z.enum(['zero', 'flat', 'percent']), flat: pct(1000), percent: pct(5), cap: pct(10000) })
const schema = z.object({
  profileName: z.string().trim().min(1, 'Required').max(60),
  exchange: z.enum(['NSE', 'BSE']),
  brokerage: z.object({ CNC: rule, MIS: rule }),
  sttDeliveryPct: pct(1),
  sttIntradaySellPct: pct(1),
  exchangeTxnPct: z.object({ NSE: pct(0.1), BSE: pct(0.1) }),
  sebiPerCrore: pct(1000),
  stampDeliveryBuyPct: pct(0.5),
  stampIntradayBuyPct: pct(0.5),
  gstPct: pct(50),
  dpChargePerScrip: pct(500),
  lastReviewed: z.string().trim().min(1, 'Note when these rates were checked').max(80),
})

const SOURCE_KINDS = [
  { kind: 'live', text: 'Streaming from an exchange-licensed feed during market hours.' },
  { kind: 'delayed', text: 'Exchange prices refreshed by the server about once a minute during market hours; may lag the exchange.' },
  { kind: 'cached', text: 'Prices stored by the server from the last update (outside market hours, or when the feed is stale). The as-of time is shown.' },
] as const

export default function Settings() {
  const theme = useAppStore((s) => s.theme)
  const setTheme = useAppStore((s) => s.setTheme)
  const cfg = useAppStore((s) => s.chargeConfig)
  const chargeSource = useAppStore((s) => s.chargeSource)
  const setCfg = useAppStore((s) => s.setChargeConfig)
  const resetCfg = useAppStore((s) => s.resetChargeConfig)
  const resetAccount = useAppStore((s) => s.resetAccount)
  const user = useAppStore((s) => s.user)
  const clearSession = useAppStore((s) => s.clearSession)
  const [confirm, setConfirm] = useState(false)
  const [saved, setSaved] = useState(false)
  const [saveError, setSaveError] = useState<string | null>(null)
  const [deleting, setDeleting] = useState(false)
  const [deletePassword, setDeletePassword] = useState('')
  const [deleteError, setDeleteError] = useState<string | null>(null)
  const { hash } = useLocation()

  // India form; when the US market is selected the US card below is shown instead.
  const inCfg: ChargeConfig = isUsConfig(cfg) ? DEFAULT_CHARGE_CONFIG : cfg
  const form = useForm<ChargeConfig>({ resolver: zodResolver(schema), defaultValues: inCfg, mode: 'onChange' })
  const { register, handleSubmit, formState, reset, watch } = form
  useEffect(() => reset(inCfg), [cfg, reset]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (hash) document.getElementById(hash.slice(1))?.scrollIntoView({ behavior: 'smooth' })
  }, [hash])

  const live = watch()
  let preview: { buy: number; sell: number } | null = null
  const parsed = schema.safeParse(live)
  if (parsed.success) {
    const c = parsed.data as ChargeConfig
    preview = {
      buy: computeCharges(c, { side: 'BUY', product: 'CNC', qty: 100, price: 1000 }).total,
      sell: computeCharges(c, { side: 'SELL', product: 'CNC', qty: 100, price: 1000 }).total,
    }
  }
  const err = (path: string) => {
    const e = path.split('.').reduce<unknown>((o, k) => (o as Record<string, unknown> | undefined)?.[k], formState.errors) as { message?: string } | undefined
    return e?.message
  }

  const onSubmit = handleSubmit(async (v) => {
    setSaveError(null)
    try {
      await setCfg(schema.parse(v) as ChargeConfig)
      setSaved(true)
      setTimeout(() => setSaved(false), 2000)
    } catch (e) {
      setSaveError(e instanceof Error ? e.message : String(e))
    }
  })

  const deleteAccount = async () => {
    setDeleteError(null)
    try {
      await api('/me', { method: 'DELETE', body: { password: deletePassword } })
      clearSession()
    } catch (e) {
      setDeleteError(e instanceof Error ? e.message : String(e))
    }
  }

  return (
    <div className="space-y-3">
      <PageHeader title="Settings" description="Appearance, charge rates, data sources and your account." />
      <div className="grid gap-3 xl:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
        {currentMarket() === 'US' ? (
          <UsChargesCard />
        ) : (
        <Card id="charges">
          <CardHeader title="Transaction charge rates" subtitle="Used by the order ticket, expense calculator, journal and backtests" actions={<Badge tone="warn">Estimates — verify with your broker</Badge>} />
          <form onSubmit={onSubmit}>
            <CardBody className="space-y-3">
              <Notice tone="warn">Defaults are illustrative examples, not current official rates. Brokerage, STT, exchange fees, stamp duty and GST change over time and differ by broker and segment.</Notice>
              {chargeSource && (
                <p className="text-[11.5px] text-muted-foreground">
                  In use: {chargeSource.kind === 'custom' ? <>your saved rates (“{chargeSource.name}”)</> : <>the platform default schedule “{chargeSource.name}”{chargeSource.effectiveFrom ? `, effective ${chargeSource.effectiveFrom}` : ''}</>}. The server applies these rates to every order you place.
                </p>
              )}
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                <Field label="Broker profile name" error={err('profileName')}><Input {...register('profileName')} /></Field>
                <Field label="Default exchange">
                  <Select {...register('exchange')}><option>NSE</option><option>BSE</option></Select>
                </Field>
                <Field label="Rates last reviewed" error={err('lastReviewed')}><Input {...register('lastReviewed')} /></Field>
              </div>
              {(['CNC', 'MIS'] as const).map((p) => (
                <div key={p} className="rounded-md border p-2">
                  <div className="mb-1.5 text-[11px] font-semibold">Brokerage · {p === 'CNC' ? 'Delivery (CNC)' : 'Intraday (MIS)'}</div>
                  <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                    <Field label="Mode">
                      <Select {...register(`brokerage.${p}.mode`)}>
                        <option value="zero">Zero</option>
                        <option value="flat">Flat per order</option>
                        <option value="percent">% of turnover</option>
                      </Select>
                    </Field>
                    <Field label="Flat (₹/order)" error={err(`brokerage.${p}.flat`)}><Input type="number" step="0.01" {...register(`brokerage.${p}.flat`)} /></Field>
                    <Field label="Percent (%)" error={err(`brokerage.${p}.percent`)}><Input type="number" step="0.001" {...register(`brokerage.${p}.percent`)} /></Field>
                    <Field label="Cap (₹, 0 = none)" error={err(`brokerage.${p}.cap`)}><Input type="number" step="0.01" {...register(`brokerage.${p}.cap`)} /></Field>
                  </div>
                </div>
              ))}
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                <Field label="STT delivery (% both sides)" error={err('sttDeliveryPct')}><Input type="number" step="0.001" {...register('sttDeliveryPct')} /></Field>
                <Field label="STT intraday (% sell)" error={err('sttIntradaySellPct')}><Input type="number" step="0.001" {...register('sttIntradaySellPct')} /></Field>
                <Field label="Exchange txn NSE (%)" error={err('exchangeTxnPct.NSE')}><Input type="number" step="0.00001" {...register('exchangeTxnPct.NSE')} /></Field>
                <Field label="Exchange txn BSE (%)" error={err('exchangeTxnPct.BSE')}><Input type="number" step="0.00001" {...register('exchangeTxnPct.BSE')} /></Field>
                <Field label="SEBI fee (₹ per crore)" error={err('sebiPerCrore')}><Input type="number" step="0.01" {...register('sebiPerCrore')} /></Field>
                <Field label="Stamp delivery buy (%)" error={err('stampDeliveryBuyPct')}><Input type="number" step="0.001" {...register('stampDeliveryBuyPct')} /></Field>
                <Field label="Stamp intraday buy (%)" error={err('stampIntradayBuyPct')}><Input type="number" step="0.001" {...register('stampIntradayBuyPct')} /></Field>
                <Field label="GST (%)" error={err('gstPct')}><Input type="number" step="0.1" {...register('gstPct')} /></Field>
                <Field label="DP charge (₹/scrip, delivery sell)" error={err('dpChargePerScrip')}><Input type="number" step="0.01" {...register('dpChargePerScrip')} /></Field>
              </div>
              {preview && (
                <p className="text-[11.5px] text-muted-foreground">
                  Preview — delivery, 100 shares at ₹1,000: buy charges <span className="num text-foreground">{fmtINR(preview.buy)}</span>, sell charges <span className="num text-foreground">{fmtINR(preview.sell)}</span>.
                </p>
              )}
              {saveError && <p role="alert" className="text-[11.5px] text-down">{saveError}</p>}
              <div className="flex flex-wrap justify-end gap-2">
                <Button variant="ghost" size="sm" onClick={() => reset(DEFAULT_CHARGE_CONFIG)}><RotateCcw /> Load example defaults</Button>
                {chargeSource?.kind === 'custom' && <Button variant="ghost" size="sm" onClick={() => void resetCfg()}>Use platform default</Button>}
                <Button variant="outline" size="sm" disabled={!formState.isDirty} onClick={() => reset(inCfg)}>Discard changes</Button>
                <Button type="submit" size="sm" disabled={!formState.isValid}><Save /> {saved ? 'Saved' : 'Save rates'}</Button>
              </div>
            </CardBody>
          </form>
        </Card>
        )}

        <div className="space-y-3">
          <Card>
            <CardHeader title="Appearance" />
            <CardBody className="space-y-2">
              <Segmented value={theme} onChange={setTheme} options={[{ value: 'dark', label: <span className="inline-flex items-center gap-1"><Moon className="size-3" /> Dark</span> }, { value: 'light', label: <span className="inline-flex items-center gap-1"><Sun className="size-3" /> Light</span> }]} />
            </CardBody>
          </Card>
          <Card>
            <CardHeader title="Data sources" actions={<DataSourceBadge showAsOf />} />
            <CardBody className="space-y-2 text-[12px]">
              {SOURCE_KINDS.map((s) => (
                <div key={s.kind} className="flex gap-2">
                  <DataSourceBadge kind={s.kind} className="mt-0.5 shrink-0" />
                  <span className="text-muted-foreground">{s.text}</span>
                </div>
              ))}
              <p className="border-t pt-2 text-[11px] text-muted-foreground">
                Current source: <span className="text-foreground">{DATA_SOURCE.label || DATA_SOURCE.provider}</span>. {DATA_SOURCE.note} Vendor keys stay on the server; the browser only talks to the TrdoMode API. Timestamps use the exchange's local time ({marketInfo().timezone}, {marketInfo().tzLabel}).
              </p>
            </CardBody>
          </Card>
          <Card>
            <CardHeader title="Broker connectivity" />
            <CardBody className="text-[12px] text-muted-foreground">
              Not connected. Orders are simulated by the TrdoMode server and are never sent to a broker or exchange.
            </CardBody>
          </Card>
          <Card>
            <CardHeader title="Account" />
            <CardBody className="space-y-2 text-[12px]">
              <p className="text-muted-foreground">
                Signed in as <span className="text-foreground">{user?.email}</span>. Orders, journal notes, watchlist, charge rates and risk thresholds are saved to your account on the server.
              </p>
              <div className="flex flex-wrap gap-2">
                <Button variant="outline" size="sm" onClick={() => setConfirm(true)}><RotateCcw /> Reset paper account</Button>
                <Button variant="destructive" size="sm" onClick={() => setDeleting(true)}><Trash2 /> Delete account</Button>
              </div>
            </CardBody>
          </Card>
        </div>
      </div>
      <Dialog open={confirm} onOpenChange={setConfirm}>
        <DialogContent title="Reset paper account?" description="Starts a fresh ledger with the full starting cash. Current positions, orders and journal entries will no longer be shown (they are kept in the audit history).">
          <div className="flex justify-end gap-2 p-4">
            <Button variant="outline" onClick={() => setConfirm(false)}>Cancel</Button>
            <Button variant="destructive" onClick={async () => { await resetAccount(); setConfirm(false) }}>Reset</Button>
          </div>
        </DialogContent>
      </Dialog>
      <Dialog open={deleting} onOpenChange={(o) => { setDeleting(o); setDeleteError(null); setDeletePassword('') }}>
        <DialogContent title="Delete your account?" description="Permanently deletes your account, orders, journal notes and settings. This cannot be undone.">
          <div className="space-y-3 p-4">
            <Field label="Confirm with your password" error={deleteError ?? undefined}>
              <Input type="password" autoComplete="current-password" value={deletePassword} onChange={(e) => setDeletePassword(e.target.value)} />
            </Field>
            <div className="flex justify-end gap-2">
              <Button variant="outline" onClick={() => setDeleting(false)}>Cancel</Button>
              <Button variant="destructive" disabled={!deletePassword} onClick={() => void deleteAccount()}>Delete permanently</Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  )
}
