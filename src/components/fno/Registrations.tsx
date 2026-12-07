import { useState } from 'react'
import { Link } from 'react-router-dom'
import { Pencil, Save, ServerCog } from 'lucide-react'
import { Badge, Card, CardBody, CardHeader, Field, Input, Select } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { Notice } from '@/components/common'
import { Table, TBody, TD, TH, THead, TR } from '@/components/ui/table'
import { fnoApi, type FnoHosting, type FnoRegistration, type FnoRegistrationInput, type FnoRegistrationStatus } from '@/api/fno'
import { ErrorLine, Help, Toggle, useAction, useLoader, when } from './shared'

interface Form { connectionId: string; algoId: string; strategyName: string; hosting: FnoHosting; staticIp: string; ipWhitelisted: boolean; oauth2faTested: boolean; exchangeRegistered: boolean; status: FnoRegistrationStatus; note: string }
const EMPTY: Form = { connectionId: '', algoId: '', strategyName: '', hosting: 'broker_integrated', staticIp: '', ipWhitelisted: false, oauth2faTested: false, exchangeRegistered: false, status: 'INACTIVE', note: '' }

const HOSTING: Record<FnoHosting, string> = { broker_hosted: 'Broker-hosted environment', broker_integrated: 'Third-party environment integrated with the broker', independent_vps: 'Independent VPS / cloud (NOT compliant)' }
const STATUS_TONE: Record<FnoRegistrationStatus, 'up' | 'muted' | 'down'> = { ACTIVE: 'up', INACTIVE: 'muted', SUSPENDED: 'down' }

export function Registrations({ registrations, reload }: { registrations: FnoRegistration[]; reload: () => Promise<void> }) {
  const conns = useLoader(fnoApi.connections)
  const act = useAction()
  const [form, setForm] = useState<Form>(EMPTY)
  const set = <K extends keyof Form>(k: K, v: Form[K]) => setForm((f) => ({ ...f, [k]: v }))
  const indian = (conns.data ?? []).filter((c) => c.market === 'IN')
  const ipOk = form.staticIp.trim() === '' || /^(\d{1,3}\.){3}\d{1,3}$|^[0-9a-f:]+$/i.test(form.staticIp.trim())
  const canSave = form.connectionId && form.algoId.trim() && form.strategyName.trim() && ipOk && !(form.ipWhitelisted && !form.staticIp.trim())

  const save = async () => {
    const body: FnoRegistrationInput = {
      connectionId: Number(form.connectionId), algoId: form.algoId.trim(), strategyName: form.strategyName.trim(), hosting: form.hosting, staticIp: form.staticIp.trim() || null,
      ipWhitelisted: form.ipWhitelisted, oauth2faTested: form.oauth2faTested, exchangeRegistered: form.exchangeRegistered, status: form.status, note: form.note.trim(),
    }
    const r = await act.run(() => fnoApi.saveRegistration(body), `Saved registration ${body.algoId}`)
    if (r) {
      setForm(EMPTY)
      await reload()
    }
  }

  const edit = (r: FnoRegistration) => setForm({ connectionId: String(r.connectionId), algoId: r.algoId, strategyName: r.strategyName, hosting: r.hosting, staticIp: r.staticIp ?? '', ipWhitelisted: !!r.ipWhitelistedAt, oauth2faTested: !!r.oauth2faTestedAt, exchangeRegistered: r.exchangeRegistered, status: r.status, note: r.note })

  return (
    <div className="space-y-3">
      <Notice tone="info" title="BRD §1 — regulatory baseline, checked by the order gateway on every order">
        V09 refuses an order without an active exchange Algo ID, S13 refuses an independent VPS, and V10 refuses an order when the static IP is not whitelisted or the broker session was not opened today with OAuth + 2FA. Nothing below changes the broker login itself; connect the account under <Link to="/brokers" className="text-primary underline">Broker Accounts</Link> first.
      </Notice>

      <Card>
        <CardHeader title="Algo registrations" icon={<ServerCog />} subtitle="One row per exchange Algo ID per broker connection. Every order carries the Algo ID as its tag." />
        <div className="overflow-x-auto">
          <Table>
            <THead><TR><TH>Algo ID</TH><TH>Strategy</TH><TH>Broker</TH><TH>Hosting</TH><TH>Static IP</TH><TH>2FA tested</TH><TH>Exchange</TH><TH>Status</TH><TH>Kill switch</TH><TH /></TR></THead>
            <TBody>
              {registrations.map((r) => (
                <TR key={r.id}>
                  <TD className="font-mono">{r.algoId}</TD>
                  <TD>{r.strategyName}</TD>
                  <TD>{r.broker} <Badge tone={r.brokerStatus === 'CONNECTED' ? 'up' : 'warn'}>{r.brokerStatus}</Badge></TD>
                  <TD><Badge tone={r.hosting === 'independent_vps' ? 'down' : 'muted'}>{r.hosting}</Badge></TD>
                  <TD className="font-mono">{r.staticIp ?? '—'}{r.staticIp ? <span className="ml-1 text-[10px] text-muted-foreground">{r.ipWhitelistedAt ? `whitelisted ${when(r.ipWhitelistedAt)}` : 'not whitelisted'}</span> : null}</TD>
                  <TD>{r.oauth2faTestedAt ? <Badge tone="up">{when(r.oauth2faTestedAt)}</Badge> : <Badge tone="down">no</Badge>}</TD>
                  <TD>{r.exchangeRegistered ? <Badge tone="up">registered</Badge> : <Badge tone="down">pending</Badge>}</TD>
                  <TD><Badge tone={STATUS_TONE[r.status]}>{r.status}</Badge></TD>
                  <TD>{r.killSwitch?.triggered ? <Badge tone="down">TRIGGERED</Badge> : <Badge tone="up">armed</Badge>}</TD>
                  <TD><Button size="xs" variant="ghost" onClick={() => edit(r)}><Pencil /> Edit</Button></TD>
                </TR>
              ))}
              {registrations.length === 0 && <TR><TD colSpan={10} className="py-4 text-center text-muted-foreground">No registrations yet. Fill in the form below once the exchange has issued the Algo ID.</TD></TR>}
            </TBody>
          </Table>
        </div>
      </Card>

      <Card>
        <CardHeader title={form.connectionId && registrations.some((r) => String(r.connectionId) === form.connectionId && r.algoId === form.algoId) ? `Edit ${form.algoId}` : 'New registration'} icon={<Save />} subtitle="Saving the same connection + Algo ID again updates that row." />
        <CardBody className="space-y-3">
          {conns.error && <ErrorLine error={conns.error} />}
          {!conns.loading && indian.length === 0 && <Notice tone="warn">You have no Indian broker connection. Connect Zerodha, Upstox or Dhan under Broker Accounts first; the registration is attached to that connection.</Notice>}
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            <Field label="Broker connection">
              <Select value={form.connectionId} onChange={(e) => set('connectionId', e.target.value)}>
                <option value="">Select…</option>
                {indian.map((c) => <option key={c.id} value={c.id}>{c.brokerName} · {c.accountId || c.environment} · {c.status}{c.liveTrading ? ' · live orders ON' : ''}</option>)}
                {form.connectionId && !indian.some((c) => String(c.id) === form.connectionId) && <option value={form.connectionId}>connection #{form.connectionId}</option>}
              </Select>
            </Field>
            <Field label="Exchange Algo ID"><Input value={form.algoId} onChange={(e) => set('algoId', e.target.value)} placeholder="As issued by NSE via the broker" maxLength={40} /></Field>
            <Field label="Strategy name"><Input value={form.strategyName} onChange={(e) => set('strategyName', e.target.value)} placeholder="What the Algo ID was registered for" maxLength={120} /></Field>
            <Field label="Hosting">
              <Select value={form.hosting} onChange={(e) => set('hosting', e.target.value as FnoHosting)}>
                {(Object.keys(HOSTING) as FnoHosting[]).map((h) => <option key={h} value={h}>{HOSTING[h]}</option>)}
              </Select>
            </Field>
            <Field label="Static IP" error={ipOk ? undefined : 'Not a valid IP address'}><Input value={form.staticIp} onChange={(e) => set('staticIp', e.target.value)} placeholder="Egress IP whitelisted at the broker" className="font-mono" /></Field>
            <Field label="Status">
              <Select value={form.status} onChange={(e) => set('status', e.target.value as FnoRegistrationStatus)}>
                <option value="INACTIVE">INACTIVE (orders refused, V09)</option>
                <option value="ACTIVE">ACTIVE</option>
                <option value="SUSPENDED">SUSPENDED</option>
              </Select>
            </Field>
            <Field label="Note" className="sm:col-span-2 lg:col-span-3"><Input value={form.note} onChange={(e) => set('note', e.target.value)} placeholder="Broker ticket, approval reference…" maxLength={300} /></Field>
          </div>
          <div className="flex flex-wrap gap-4">
            <Toggle id="reg-ip" checked={form.ipWhitelisted} onChange={(v) => set('ipWhitelisted', v)} label="Static IP whitelisted at the broker" />
            <Toggle id="reg-2fa" checked={form.oauth2faTested} onChange={(v) => set('oauth2faTested', v)} label="OAuth + 2FA daily login tested" />
            <Toggle id="reg-exch" checked={form.exchangeRegistered} onChange={(v) => set('exchangeRegistered', v)} label="Algo registered with the exchange" />
          </div>
          {form.hosting === 'independent_vps' && <Notice tone="warn">An independent VPS is outside the SEBI retail algo framework. The gateway refuses every order from this registration (S13); use it only to document a non-compliant setup you are migrating away from.</Notice>}
          {form.ipWhitelisted && !form.staticIp.trim() && <ErrorLine error="Enter the static IP before marking it whitelisted." />}
          <div className="flex flex-wrap items-center gap-2">
            <Button onClick={() => void save()} disabled={act.busy || !canSave}><Save /> Save registration</Button>
            <Button variant="ghost" onClick={() => setForm(EMPTY)} disabled={act.busy}>Clear</Button>
            <Help>The first save also arms a per-registration kill switch next to the global one.</Help>
          </div>
          <ErrorLine error={act.error} ok={act.ok} />
        </CardBody>
      </Card>
    </div>
  )
}
