import { useCallback, useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { AlertTriangle, CheckCircle2, ExternalLink, Link2, Loader2, LogIn, Power, RefreshCw, ShieldAlert, Trash2, Unplug } from 'lucide-react'
import { api } from '@/api/client'
import { Badge, Card, CardBody, CardHeader, Field, Input, Segmented } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent } from '@/components/ui/overlays'
import { Table, TBody, TD, TH, THead, TR } from '@/components/ui/table'
import { EmptyState, LoadingState, Notice, PageHeader } from '@/components/common'
import { MARKETS, type MarketCode } from '@/lib/market'
import { cn, fmtDateTimeIST } from '@/lib/utils'

export interface BrokerField { key: string; label: string; secret: boolean; help: string; required: boolean }
export interface BrokerCatalogItem { id: string; name: string; market: MarketCode; auth: 'oauth' | 'keys'; docsUrl: string; pricing: string; hasPaper: boolean; setupSteps: string[]; fields: BrokerField[]; redirectUri: string | null }
interface Row { symbol: string; qty: number; avgPrice: number; ltp: number | null; pnl: number | null; product?: string }
interface BrokerOrderRow { id: string; symbol: string; side: string; type: string; qty: number; filledQty: number; price: number | null; status: string; time: string | null }
export interface Connection {
  id: number; broker: string; brokerName: string; market: MarketCode; auth: 'oauth' | 'keys'; status: 'PENDING' | 'CONNECTED' | 'EXPIRED' | 'ERROR'
  environment: 'live' | 'paper'; accountId: string; accountName: string; liveTrading: boolean; maxOrderValue: number; maxOrdersPerDay: number; liveOrdersToday: number
  lastSyncAt: string | null; lastError: string; savedFields: string[]
  snapshot: { funds?: { currency: string; cash: number; available: number; equity: number }; holdings?: Row[]; positions?: Row[]; orders?: BrokerOrderRow[] }
  liveOrders: { id: number; brokerOrderId: string; symbol: string; side: string; orderType: string; qty: number; status: string; message: string; createdAt: string }[]
}

const money = (v: number | null | undefined, market: MarketCode) =>
  v === null || v === undefined || !Number.isFinite(v) ? '—' : new Intl.NumberFormat(MARKETS[market].locale, { style: 'currency', currency: MARKETS[market].currency, maximumFractionDigits: 2 }).format(v)

const STATUS: Record<Connection['status'], { tone: 'up' | 'warn' | 'down' | 'muted'; text: string }> = {
  CONNECTED: { tone: 'up', text: 'Connected' }, PENDING: { tone: 'warn', text: 'Waiting for broker login' }, EXPIRED: { tone: 'warn', text: 'Session expired' }, ERROR: { tone: 'down', text: 'Error' },
}

export default function Brokers() {
  const [params, setParams] = useSearchParams()
  const [catalog, setCatalog] = useState<BrokerCatalogItem[] | null>(null)
  const [ackPhrase, setAckPhrase] = useState('PLACE REAL ORDERS')
  const [conns, setConns] = useState<Connection[] | null>(null)
  const [adding, setAdding] = useState<BrokerCatalogItem | null>(null)
  const [banner, setBanner] = useState<{ ok: boolean; text: string } | null>(null)

  const load = useCallback(async () => {
    const [cat, list] = await Promise.all([api<{ brokers: BrokerCatalogItem[]; ackPhrase: string }>('/brokers/catalog'), api<Connection[]>('/brokers')])
    setCatalog(cat.brokers)
    setAckPhrase(cat.ackPhrase)
    setConns(list)
  }, [])

  useEffect(() => {
    void load()
    const ok = params.get('connected')
    const err = params.get('error')
    if (ok || err) {
      setBanner(ok ? { ok: true, text: `${ok[0].toUpperCase()}${ok.slice(1)} account connected.` } : { ok: false, text: err ?? '' })
      setParams({}, { replace: true })
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const upsert = (c: Connection) => setConns((cs) => (cs ? [...cs.filter((x) => x.id !== c.id), c].sort((a, b) => a.id - b.id) : [c]))

  if (!catalog || !conns) return <LoadingState label="Loading broker accounts" rows={6} />
  const connectedIds = new Set(conns.map((c) => c.broker))

  return (
    <div className="space-y-3">
      <PageHeader title="Broker Accounts" description="Connect your own trading account to see its funds, holdings and orders here — and, only if you turn it on, send real orders." badges={<Badge tone="primary"><Link2 /> {conns.length} connected</Badge>} />
      {banner && <Notice tone={banner.ok ? 'info' : 'warn'} title={banner.ok ? 'Done' : 'Connection failed'}>{banner.text}</Notice>}
      <Notice tone="info" title="How it works">
        You use your own broker account and your own API keys. Keys are stored encrypted on the TrdoMode server and are never shown again or sent to the browser. A new connection is <strong>read-only</strong>: real orders stay off until you turn them on, with a value limit, a daily limit and an instant off switch.
      </Notice>

      {conns.length > 0 && (
        <div className="space-y-3">
          {conns.map((c) => <ConnectionCard key={c.id} c={c} ackPhrase={ackPhrase} onChange={upsert} onRemoved={() => setConns((cs) => cs?.filter((x) => x.id !== c.id) ?? [])} />)}
        </div>
      )}

      <Card>
        <CardHeader title="Add a broker" subtitle="Supported brokers by market" />
        <CardBody className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
          {catalog.map((b) => (
            <div key={b.id} className="flex flex-col rounded-md border p-3">
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold">{b.name}</span>
                <Badge tone="outline">{b.market === 'IN' ? 'India' : 'US'}</Badge>
              </div>
              <p className="mt-1 flex-1 text-[11.5px] text-muted-foreground">{b.pricing}</p>
              <div className="mt-1 text-[11px] text-muted-foreground">{b.auth === 'oauth' ? 'Log in with your broker (API key + secret)' : 'API key / token'}{b.hasPaper ? ' · free paper environment' : ''}</div>
              <div className="mt-2 flex gap-2">
                <Button size="sm" variant={connectedIds.has(b.id) ? 'outline' : 'default'} onClick={() => setAdding(b)}>{connectedIds.has(b.id) ? 'Update keys' : 'Connect'}</Button>
                <Button size="sm" variant="ghost" asChild><a href={b.docsUrl} target="_blank" rel="noreferrer noopener">Docs <ExternalLink /></a></Button>
              </div>
            </div>
          ))}
        </CardBody>
      </Card>

      <ConnectDialog broker={adding} existing={conns.find((c) => c.broker === adding?.id) ?? null} onClose={() => setAdding(null)} onConnected={(c) => { upsert(c); setAdding(null); setBanner({ ok: true, text: `${c.brokerName} connected.` }) }} />
    </div>
  )
}

function ConnectDialog({ broker, existing, onClose, onConnected }: { broker: BrokerCatalogItem | null; existing: Connection | null; onClose: () => void; onConnected: (c: Connection) => void }) {
  const [values, setValues] = useState<Record<string, string>>({})
  const [env, setEnv] = useState<'paper' | 'live'>('paper')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    setValues({})
    setError(null)
    setEnv(existing?.environment ?? 'paper')
  }, [broker, existing])
  if (!broker) return null
  const saved = new Set(existing?.savedFields ?? [])

  const submit = async () => {
    setBusy(true)
    setError(null)
    try {
      const r = await api<Connection & { loginUrl?: string }>('/brokers', { method: 'POST', body: { broker: broker.id, environment: env, credentials: values } })
      if (r.loginUrl) {
        window.location.href = r.loginUrl // continue on the broker's login page; it redirects back here
        return
      }
      onConnected(r)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={!!broker} onOpenChange={(o) => !o && onClose()}>
      <DialogContent title={`Connect ${broker.name}`} description={`${MARKETS[broker.market].name} · ${broker.pricing}`}>
        <div className="space-y-3 p-4">
          <ol className="list-decimal space-y-1 pl-4 text-[12px] text-muted-foreground">
            {broker.setupSteps.map((s) => <li key={s}>{s}</li>)}
          </ol>
          {broker.redirectUri && (
            <Field label="Redirect URL to register with the broker">
              <Input readOnly value={broker.redirectUri} onFocus={(e) => e.currentTarget.select()} />
            </Field>
          )}
          {broker.hasPaper && (
            <Field label="Environment">
              <Segmented value={env} onChange={setEnv} options={[{ value: 'paper', label: 'Paper (no real money)' }, { value: 'live', label: 'Live account' }]} />
            </Field>
          )}
          {broker.fields.map((f) => (
            <Field key={f.key} label={f.label} hint={saved.has(f.key) ? 'Saved — leave blank to keep' : f.help}>
              <Input type={f.secret ? 'password' : 'text'} autoComplete="off" value={values[f.key] ?? ''} placeholder={saved.has(f.key) ? '••••••••' : ''} onChange={(e) => setValues({ ...values, [f.key]: e.target.value })} />
            </Field>
          ))}
          {error && <div role="alert" className="rounded-md border border-down/40 bg-down-soft px-3 py-2 text-xs">{error}</div>}
          <div className="flex justify-end gap-2">
            <Button variant="outline" onClick={onClose}>Cancel</Button>
            <Button disabled={busy} onClick={() => void submit()}>
              {busy ? <Loader2 className="animate-spin" /> : broker.auth === 'oauth' ? <LogIn /> : <Link2 />}
              {broker.auth === 'oauth' ? `Save & log in with ${broker.name.split(' ')[0]}` : 'Connect'}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  )
}

function ConnectionCard({ c, ackPhrase, onChange, onRemoved }: { c: Connection; ackPhrase: string; onChange: (c: Connection) => void; onRemoved: () => void }) {
  const [tab, setTab] = useState<'holdings' | 'positions' | 'orders' | 'live'>('holdings')
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [enabling, setEnabling] = useState(false)
  const [confirmRemove, setConfirmRemove] = useState(false)
  const st = STATUS[c.status]
  const funds = c.snapshot.funds

  const run = async (label: string, fn: () => Promise<void>) => {
    setBusy(label)
    setError(null)
    try {
      await fn()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(null)
    }
  }
  const sync = () => run('sync', async () => onChange(await api<Connection>(`/brokers/${c.id}/sync`, { method: 'POST' })))
  const relogin = () => run('login', async () => { window.location.href = (await api<{ url: string }>(`/brokers/${c.id}/login`)).url })
  const killSwitch = () => run('off', async () => onChange(await api<Connection>(`/brokers/${c.id}/live`, { method: 'POST', body: { enabled: false } })))
  const remove = () => run('remove', async () => { await api(`/brokers/${c.id}`, { method: 'DELETE' }); onRemoved() })
  const cancelLive = (id: string) => run('cancel', async () => { await api(`/brokers/${c.id}/orders/${encodeURIComponent(id)}`, { method: 'DELETE' }); onChange(await api<Connection>(`/brokers/${c.id}`)) })

  const rows: Row[] = (tab === 'holdings' ? c.snapshot.holdings : c.snapshot.positions) ?? []
  return (
    <Card className={cn(c.liveTrading && 'border-down/50')}>
      <CardHeader
        title={<span className="inline-flex flex-wrap items-center gap-2">{c.brokerName} <Badge tone="outline">{c.market === 'IN' ? 'India' : 'US'}</Badge> <Badge tone={c.environment === 'paper' ? 'primary' : 'warn'}>{c.environment === 'paper' ? 'Paper environment' : 'Live account'}</Badge> <Badge tone={st.tone}>{st.text}</Badge> {c.liveTrading && <Badge tone="down"><ShieldAlert /> Live orders ON</Badge>}</span>}
        subtitle={`${c.accountName || 'Account'}${c.accountId ? ` · ${c.accountId}` : ''}${c.lastSyncAt ? ` · synced ${fmtDateTimeIST(c.lastSyncAt)}` : ''}`}
        actions={
          <div className="flex flex-wrap gap-1">
            {c.auth === 'oauth' && c.status !== 'CONNECTED' && <Button size="xs" onClick={() => void relogin()}><LogIn /> Log in again</Button>}
            <Button size="xs" variant="outline" disabled={!!busy || c.status === 'PENDING'} onClick={() => void sync()}>{busy === 'sync' ? <Loader2 className="animate-spin" /> : <RefreshCw />} Sync</Button>
            <Button size="xs" variant="ghost" onClick={() => setConfirmRemove(true)}><Unplug /> Disconnect</Button>
          </div>
        }
      />
      <CardBody className="space-y-3">
        {c.lastError && <Notice tone="warn" title="Last error">{c.lastError}</Notice>}
        {error && <div role="alert" className="rounded-md border border-down/40 bg-down-soft px-3 py-2 text-xs">{error}</div>}
        {funds && (
          <div className="grid grid-cols-3 gap-2 text-[12px]">
            <div><div className="text-muted-foreground">Cash</div><div className="num font-semibold">{money(funds.cash, c.market)}</div></div>
            <div><div className="text-muted-foreground">Available to trade</div><div className="num font-semibold">{money(funds.available, c.market)}</div></div>
            <div><div className="text-muted-foreground">Account value</div><div className="num font-semibold">{money(funds.equity, c.market)}</div></div>
          </div>
        )}
        <Segmented size="xs" value={tab} onChange={setTab} options={[
          { value: 'holdings', label: `Holdings (${c.snapshot.holdings?.length ?? 0})` }, { value: 'positions', label: `Positions (${c.snapshot.positions?.length ?? 0})` },
          { value: 'orders', label: `Broker orders (${c.snapshot.orders?.length ?? 0})` }, { value: 'live', label: 'Live trading' },
        ]} />
        {(tab === 'holdings' || tab === 'positions') && (rows.length === 0 ? <EmptyState title={`No ${tab}`} description="Sync to refresh from the broker." className="py-4" /> : (
          <div className="overflow-x-auto"><Table><THead><TR><TH>Symbol</TH>{tab === 'positions' && <TH>Product</TH>}<TH className="text-right">Qty</TH><TH className="text-right">Avg price</TH><TH className="text-right">Last</TH><TH className="text-right">P&amp;L</TH></TR></THead>
            <TBody>{rows.map((r, i) => (
              <TR key={`${r.symbol}-${i}`}><TD className="font-medium">{r.symbol}</TD>{tab === 'positions' && <TD>{r.product}</TD>}<TD className="num text-right">{r.qty}</TD><TD className="num text-right">{money(r.avgPrice, c.market)}</TD><TD className="num text-right">{money(r.ltp, c.market)}</TD><TD className={cn('num text-right', (r.pnl ?? 0) > 0 ? 'text-up' : (r.pnl ?? 0) < 0 ? 'text-down' : '')}>{money(r.pnl, c.market)}</TD></TR>
            ))}</TBody></Table></div>
        ))}
        {tab === 'orders' && ((c.snapshot.orders ?? []).length === 0 ? <EmptyState title="No broker orders today" className="py-4" /> : (
          <div className="overflow-x-auto"><Table><THead><TR><TH>Time</TH><TH>Symbol</TH><TH>Side</TH><TH>Type</TH><TH className="text-right">Qty</TH><TH className="text-right">Filled</TH><TH className="text-right">Price</TH><TH>Status</TH></TR></THead>
            <TBody>{(c.snapshot.orders ?? []).map((o) => (
              <TR key={o.id}><TD className="text-[11px] text-muted-foreground">{o.time ? String(o.time).replace('T', ' ').slice(0, 16) : '—'}</TD><TD className="font-medium">{o.symbol}</TD><TD>{o.side}</TD><TD>{o.type}</TD><TD className="num text-right">{o.qty}</TD><TD className="num text-right">{o.filledQty}</TD><TD className="num text-right">{money(o.price, c.market)}</TD><TD>{o.status}</TD></TR>
            ))}</TBody></Table></div>
        ))}
        {tab === 'live' && (
          <div className="space-y-3">
            {c.liveTrading ? (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-down/50 bg-down-soft p-3 text-[12px]">
                <div>
                  <div className="font-semibold">Real orders are ON for this account</div>
                  <div className="text-muted-foreground">Limit {money(c.maxOrderValue, c.market)} per order · {c.liveOrdersToday}/{c.maxOrdersPerDay} orders today. Choose this broker under “Send to” in the order confirmation.</div>
                </div>
                <Button variant="destructive" size="sm" disabled={busy === 'off'} onClick={() => void killSwitch()}><Power /> Turn off live orders</Button>
              </div>
            ) : (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border p-3 text-[12px]">
                <div>
                  <div className="font-semibold">Read-only</div>
                  <div className="text-muted-foreground">Funds, holdings and orders sync here; nothing is sent to {c.brokerName}.</div>
                </div>
                <Button size="sm" variant="outline" disabled={c.status !== 'CONNECTED'} onClick={() => setEnabling(true)}><ShieldAlert /> Enable live orders…</Button>
              </div>
            )}
            {c.liveOrders.length > 0 && (
              <div className="overflow-x-auto"><Table><THead><TR><TH>Sent</TH><TH>Symbol</TH><TH>Side</TH><TH>Type</TH><TH className="text-right">Qty</TH><TH>Status</TH><TH>Broker order</TH><TH /></TR></THead>
                <TBody>{c.liveOrders.map((o) => (
                  <TR key={o.id}><TD className="text-[11px] text-muted-foreground">{fmtDateTimeIST(o.createdAt)}</TD><TD className="font-medium">{o.symbol}</TD><TD>{o.side}</TD><TD>{o.orderType}</TD><TD className="num text-right">{o.qty}</TD>
                    <TD title={o.message}><Badge tone={o.status === 'REJECTED' ? 'down' : 'muted'}>{o.status}</Badge></TD><TD className="text-[11px]">{o.brokerOrderId || '—'}</TD>
                    <TD>{o.brokerOrderId && !['REJECTED', 'CANCEL_REQUESTED', 'FILLED'].includes(o.status) && <Button size="xs" variant="ghost" onClick={() => void cancelLive(o.brokerOrderId)}>Cancel</Button>}</TD></TR>
                ))}</TBody></Table></div>
            )}
          </div>
        )}
      </CardBody>
      <EnableLiveDialog open={enabling} c={c} ackPhrase={ackPhrase} onClose={() => setEnabling(false)} onDone={(x) => { onChange(x); setEnabling(false) }} />
      <Dialog open={confirmRemove} onOpenChange={setConfirmRemove}>
        <DialogContent title={`Disconnect ${c.brokerName}?`} description="Deletes the stored keys and session from TrdoMode. Your broker account itself is not affected.">
          <div className="flex justify-end gap-2 p-4">
            <Button variant="outline" onClick={() => setConfirmRemove(false)}>Cancel</Button>
            <Button variant="destructive" onClick={() => void remove()}><Trash2 /> Disconnect</Button>
          </div>
        </DialogContent>
      </Dialog>
    </Card>
  )
}

function EnableLiveDialog({ open, c, ackPhrase, onClose, onDone }: { open: boolean; c: Connection; ackPhrase: string; onClose: () => void; onDone: (c: Connection) => void }) {
  const [password, setPassword] = useState('')
  const [ack, setAck] = useState('')
  const [maxValue, setMaxValue] = useState(c.market === 'US' ? 1000 : 50000)
  const [perDay, setPerDay] = useState(10)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    if (open) { setPassword(''); setAck(''); setError(null) }
  }, [open])

  const submit = async () => {
    setBusy(true)
    setError(null)
    try {
      onDone(await api<Connection>(`/brokers/${c.id}/live`, { method: 'POST', body: { enabled: true, password, acknowledgement: ack, maxOrderValue: maxValue, maxOrdersPerDay: perDay } }))
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent title="Enable real orders" description={`Orders you confirm will be sent to ${c.brokerName} (${c.environment === 'paper' ? 'paper environment' : 'LIVE account — real money'}).`}>
        <div className="space-y-3 p-4">
          <Notice tone="warn" title="Read before enabling">
            Real orders can lose real money and cannot be undone once filled. TrdoMode does not give investment advice. In India, broker API orders fall under SEBI's retail algo framework (registered app, static IP whitelisting, daily login) — check your broker's requirements. You can turn this off at any time with one click.
          </Notice>
          <div className="grid grid-cols-2 gap-2">
            <Field label={`Max value per order (${MARKETS[c.market].currencySymbol})`}><Input type="number" min={1} value={maxValue} onChange={(e) => setMaxValue(Number(e.target.value))} /></Field>
            <Field label="Max live orders per day"><Input type="number" min={1} max={200} value={perDay} onChange={(e) => setPerDay(Number(e.target.value))} /></Field>
          </div>
          <Field label="Your TrdoMode password"><Input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} /></Field>
          <Field label={`Type “${ackPhrase}” to confirm`}><Input value={ack} onChange={(e) => setAck(e.target.value)} /></Field>
          {error && <div role="alert" className="flex gap-1.5 rounded-md border border-down/40 bg-down-soft px-3 py-2 text-xs"><AlertTriangle className="size-3.5 shrink-0" />{error}</div>}
          <div className="flex justify-end gap-2">
            <Button variant="outline" onClick={onClose}>Cancel</Button>
            <Button variant="destructive" disabled={busy || !password || ack.trim().toUpperCase() !== ackPhrase || maxValue <= 0} onClick={() => void submit()}>
              {busy ? <Loader2 className="animate-spin" /> : <CheckCircle2 />} Enable live orders
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  )
}
