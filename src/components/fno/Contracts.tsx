import { useRef, useState } from 'react'
import { CalendarDays, Database, Search, Trash2, Upload } from 'lucide-react'
import { Badge, Card, CardBody, CardHeader, Field, Input, Select } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { Notice } from '@/components/common'
import { Table, TBody, TD, TH, THead, TR } from '@/components/ui/table'
import { fnoApi, type FnoContractsPage, type FnoEventInput, type FnoLoadResult, type FnoStatus } from '@/api/fno'
import { ErrorLine, Help, Toggle, fmtN, num, useAction, useLoader, when } from './shared'

const CHUNK_LINES = 1500
const EVENT_KINDS = ['RBI', 'BUDGET', 'FED', 'MACRO', 'OTHER']

export function Contracts({ status, reloadStatus }: { status: FnoStatus; reloadStatus: () => Promise<void> }) {
  const act = useAction()
  const [q, setQ] = useState({ underlying: '', type: '' })
  const [page, setPage] = useState<FnoContractsPage | null>(null)
  const [progress, setProgress] = useState<{ done: number; total: number; result: FnoLoadResult } | null>(null)
  const fileRef = useRef<HTMLInputElement>(null)
  const events = useLoader(fnoApi.events)
  const [ev, setEv] = useState<{ date: string; name: string; kind: string; weight: string; before: string; sessionOf: boolean }>({ date: '', name: '', kind: 'MACRO', weight: '0.25', before: '1', sessionOf: true })

  const search = async () => {
    const r = await act.run(() => fnoApi.contracts({ underlying: q.underlying.trim() || undefined, type: q.type || undefined, limit: 300 }))
    if (r) setPage(r)
  }

  const onFile = async (file: File) => {
    const text = await file.text()
    const lines = text.split(/\r?\n/).filter((l) => l.trim())
    if (lines.length < 2) {
      act.setError('The file has no data rows.')
      return
    }
    const header = lines[0]
    const body = lines.slice(1)
    const total = Math.ceil(body.length / CHUNK_LINES)
    const agg: FnoLoadResult = { created: 0, updated: 0, skipped: 0 }
    setProgress({ done: 0, total, result: { ...agg } })
    const r = await act.run(async () => {
      for (let i = 0; i < total; i++) {
        const chunk = [header, ...body.slice(i * CHUNK_LINES, (i + 1) * CHUNK_LINES)].join('\n')
        const res = await fnoApi.loadContractsCsv(chunk, 'kite')
        agg.created += res.created
        agg.updated += res.updated
        agg.skipped += res.skipped
        setProgress({ done: i + 1, total, result: { ...agg } })
      }
      return agg
    }, `Contract master loaded: ${agg.created} new, ${agg.updated} updated, ${agg.skipped} skipped (non-F&O or malformed rows)`)
    if (fileRef.current) fileRef.current.value = ''
    if (r) await reloadStatus()
  }

  const seed = async () => {
    const r = await act.run(fnoApi.seedLotRevisions, 'Lot revisions seeded from NSE circular FAOP70616')
    if (r) await reloadStatus()
  }

  const saveEvent = async () => {
    const weight = num(ev.weight), before = num(ev.before)
    if (!ev.date || !ev.name.trim() || weight === null || before === null) {
      act.setError('Date, name, weight and blackout sessions are required.')
      return
    }
    const body: FnoEventInput = { date: ev.date, name: ev.name.trim(), kind: ev.kind, weight, blackoutSessionsBefore: Math.round(before), blackoutSessionOf: ev.sessionOf }
    const r = await act.run(() => fnoApi.saveEvent(body), `Event ${body.name} saved`)
    if (r) {
      setEv({ ...ev, name: '' })
      await events.reload()
    }
  }
  const deleteEvent = async (id: number, name: string) => {
    if (!window.confirm(`Delete event ${name}?`)) return
    const r = await act.run(() => fnoApi.deleteEvent(id), `Deleted ${name}`)
    if (r) await events.reload()
  }

  const fs = page?.frontSeries

  return (
    <div className="space-y-3">
      <Notice tone="info" title="BRD §2 — the contract master is the only source of lot sizes">
        Lot sizes are read from the master when an order is constructed and re-checked at the gateway (V06). Orders are limited to the front week / front month (S04). The index lot table from NSE circular FAOP70616 (effective from the January 2026 series) is seeded separately and used to flag a stale master. Load the broker's instruments CSV (Kite format) here or with manage.py fno_load_contracts.
      </Notice>
      <ErrorLine error={act.error} ok={act.ok} />

      <div className="grid gap-3 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader title={`Contract master · ${fmtN(status.contracts.count, 0)} active contracts`} icon={<Database />} subtitle={status.contracts.underlyings.length ? status.contracts.underlyings.join(', ') : 'Nothing loaded yet'}
            actions={
              <>
                <input ref={fileRef} type="file" accept=".csv,text/csv" className="hidden" onChange={(e) => { const file = e.target.files?.[0]; if (file) void onFile(file) }} />
                <Button size="sm" variant="outline" disabled={act.busy} onClick={() => fileRef.current?.click()}><Upload /> Load instruments CSV</Button>
              </>
            } />
          <CardBody className="space-y-3">
            {progress && <Help>Uploading chunk {progress.done} of {progress.total} · {progress.result.created} new · {progress.result.updated} updated · {progress.result.skipped} skipped</Help>}
            <div className="flex flex-wrap items-end gap-2">
              <Field label="Underlying"><Input value={q.underlying} onChange={(e) => setQ({ ...q, underlying: e.target.value.toUpperCase() })} placeholder="NIFTY" className="w-40" list="fno-contract-underlyings" /></Field>
              <datalist id="fno-contract-underlyings">{status.contracts.underlyings.map((u) => <option key={u} value={u} />)}</datalist>
              <Field label="Type"><Select value={q.type} onChange={(e) => setQ({ ...q, type: e.target.value })} className="w-28"><option value="">any</option><option>FUT</option><option>CE</option><option>PE</option></Select></Field>
              <Button size="sm" onClick={() => void search()} disabled={act.busy}><Search /> Search</Button>
            </div>
            {fs && (
              <Help>
                Front series for {q.underlying} {q.type}: {Object.entries(fs).map(([k, v]) => `${k} = ${Array.isArray(v) ? v.join(', ') : v ?? '—'}`).join(' · ')}
              </Help>
            )}
            {page && (
              <div className="max-h-[420px] overflow-auto">
                <Table>
                  <THead><TR><TH>Symbol</TH><TH>Type</TH><TH>Expiry</TH><TH className="text-right">Strike</TH><TH className="text-right">Lot</TH><TH className="text-right">Circular lot</TH><TH>Loaded</TH></TR></THead>
                  <TBody>
                    {page.results.map((c) => (
                      <TR key={c.symbol}>
                        <TD className="font-mono">{c.symbol}</TD>
                        <TD>{c.type}</TD>
                        <TD>{c.expiry}</TD>
                        <TD className="num text-right">{c.strike ? fmtN(c.strike) : '—'}</TD>
                        <TD className="num text-right">{c.lotSize}</TD>
                        <TD className="num text-right">{c.circularLot === null ? '—' : c.circularLot === c.lotSize ? <span className="text-up">{c.circularLot}</span> : <Badge tone="down" title="Master disagrees with the NSE circular; orders on this contract are refused (V06)">{c.circularLot}</Badge>}</TD>
                        <TD className="text-[11px] text-muted-foreground">{when(c.loadedAt)} · {c.source}</TD>
                      </TR>
                    ))}
                    {page.results.length === 0 && <TR><TD colSpan={7} className="py-4 text-center text-muted-foreground">No active contracts match.</TD></TR>}
                  </TBody>
                </Table>
                {page.count > page.results.length && <Help className="p-2">Showing {page.results.length} of {page.count}; narrow the filter.</Help>}
              </div>
            )}
          </CardBody>
        </Card>

        <Card className="self-start">
          <CardHeader title="Index lot sizes (NSE circular)" subtitle="Used to detect a stale master" actions={<Button size="xs" variant="outline" disabled={act.busy} onClick={() => void seed()}>Seed lot revisions</Button>} />
          <Table>
            <THead><TR><TH>Underlying</TH><TH className="text-right">Lot</TH><TH>From</TH></TR></THead>
            <TBody>
              {status.contracts.lotRevisions.map((r) => <TR key={`${r.underlying}-${r.effectiveFrom}`}><TD>{r.underlying}</TD><TD className="num text-right">{r.lotSize}</TD><TD>{r.effectiveFrom}</TD></TR>)}
              {status.contracts.lotRevisions.length === 0 && <TR><TD colSpan={3} className="text-muted-foreground">Not seeded.</TD></TR>}
            </TBody>
          </Table>
        </Card>
      </div>

      <Card>
        <CardHeader title="Event calendar" icon={<CalendarDays />} subtitle={`Blackout before binary events; VIX is scaled by (1 + weight) in the ${status.config.event_vix_sessions} sessions before each.${events.data?.todayBlackout ? ` Today is a blackout session: ${events.data.todayBlackout}.` : ''}`} />
        <CardBody className="space-y-3">
          <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-6">
            <Field label="Date"><Input type="date" value={ev.date} onChange={(e) => setEv({ ...ev, date: e.target.value })} /></Field>
            <Field label="Name" className="lg:col-span-2"><Input value={ev.name} onChange={(e) => setEv({ ...ev, name: e.target.value })} placeholder="RBI MPC decision" /></Field>
            <Field label="Kind"><Select value={ev.kind} onChange={(e) => setEv({ ...ev, kind: e.target.value })}>{EVENT_KINDS.map((k) => <option key={k}>{k}</option>)}</Select></Field>
            <Field label="Weight" hint="VIX × (1 + w)"><Input type="number" step="0.05" min={0} max={5} value={ev.weight} onChange={(e) => setEv({ ...ev, weight: e.target.value })} /></Field>
            <Field label="Blackout sessions before"><Input type="number" step="1" min={0} max={5} value={ev.before} onChange={(e) => setEv({ ...ev, before: e.target.value })} /></Field>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <Toggle checked={ev.sessionOf} onChange={(v) => setEv({ ...ev, sessionOf: v })} label="Blackout on the event session itself" />
            <Button size="sm" onClick={() => void saveEvent()} disabled={act.busy}>Save event</Button>
          </div>
          {events.error && <ErrorLine error={events.error} />}
          <Table>
            <THead><TR><TH>Date</TH><TH>Event</TH><TH>Kind</TH><TH className="text-right">Weight</TH><TH>Blackout</TH><TH /></TR></THead>
            <TBody>
              {(events.data?.events ?? []).map((e) => (
                <TR key={e.id}>
                  <TD>{e.date}</TD>
                  <TD>{e.name}</TD>
                  <TD><Badge tone="muted">{e.kind}</Badge></TD>
                  <TD className="num text-right">{e.weight}</TD>
                  <TD className="text-[11px]">{e.blackoutSessionsBefore} session(s) before{e.blackoutSessionOf ? ' + event day' : ''}</TD>
                  <TD><Button size="icon-sm" variant="ghost" aria-label={`Delete ${e.name}`} onClick={() => void deleteEvent(e.id, e.name)}><Trash2 /></Button></TD>
                </TR>
              ))}
              {(events.data?.events ?? []).length === 0 && <TR><TD colSpan={6} className="py-3 text-center text-muted-foreground">No events from this month onward. Without a calendar, step 3 cannot see binary events.</TD></TR>}
            </TBody>
          </Table>
        </CardBody>
      </Card>
    </div>
  )
}
