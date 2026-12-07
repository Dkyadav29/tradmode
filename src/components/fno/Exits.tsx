import { useState } from 'react'
import { DoorOpen, Play } from 'lucide-react'
import { Badge, Card, CardBody, CardHeader, Field, Input, Textarea } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { LoadingState, Notice } from '@/components/common'
import { Table, TBody, TD, TH, THead, TR } from '@/components/ui/table'
import { fnoApi, type FnoExitPlan } from '@/api/fno'
import { ErrorLine, Help, JsonBlock, Toggle, fmtN, num, useAction, useLoader, when } from './shared'

const STATUS_TONE: Record<FnoExitPlan['status'], 'up' | 'warn' | 'muted'> = { OPEN: 'up', CLOSING: 'warn', CLOSED: 'muted' }

function parsePrices(text: string): { prices: Record<string, number>; bad: string[] } {
  const prices: Record<string, number> = {}
  const bad: string[] = []
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim()
    if (!line) continue
    const m = line.match(/^([A-Za-z0-9&_-]+)\s*[=,:\s]\s*([0-9.]+)$/)
    if (!m) {
      bad.push(line)
      continue
    }
    prices[m[1].toUpperCase()] = Number(m[2])
  }
  return { prices, bad }
}

export function Exits({ reloadStatus }: { reloadStatus: () => Promise<void> }) {
  const { data, error, loading, reload } = useLoader(() => fnoApi.exits())
  const act = useAction()
  const [showClosed, setShowClosed] = useState(false)
  const [panel, setPanel] = useState<{ id: number; kind: 'tighten' | 'close' | 'mark' } | null>(null)
  const [f, setF] = useState({ stop: '', target: '', reason: 'MANUAL', dryRun: true, fillPrice: '' })
  const [sweepText, setSweepText] = useState('')
  const [sweepDry, setSweepDry] = useState(true)
  const [sweepOut, setSweepOut] = useState<Record<string, unknown>[] | null>(null)

  const refresh = async () => {
    await reload()
    await reloadStatus()
  }
  const plans = (data ?? []).filter((p) => showClosed || p.status !== 'CLOSED')
  const open = (id: number, kind: 'tighten' | 'close' | 'mark', p: FnoExitPlan) => {
    setPanel(panel?.id === id && panel.kind === kind ? null : { id, kind })
    setF({ stop: String(p.stop), target: p.target === null ? '' : String(p.target), reason: 'MANUAL', dryRun: true, fillPrice: '' })
  }

  const tighten = async (p: FnoExitPlan) => {
    const stop = num(f.stop), target = num(f.target)
    const r = await act.run(() => fnoApi.exitTighten(p.id, stop, target), `Plan #${p.id} tightened`)
    if (r) {
      setPanel(null)
      await refresh()
    }
  }
  const close = async (p: FnoExitPlan) => {
    if (!f.dryRun && !window.confirm(`Send a LIVE exit order for ${p.symbol} (${p.side === 'BUY' ? 'SELL' : 'BUY'} ${p.filledQty})? It goes through the gateway like any order.`)) return
    const r = await act.run(() => fnoApi.exitClose(p.id, f.reason.trim() || 'MANUAL', f.dryRun), f.dryRun ? 'Dry-run exit constructed' : 'Exit submitted')
    if (r) {
      setSweepOut([r])
      setPanel(null)
      await refresh()
    }
  }
  const mark = async (p: FnoExitPlan) => {
    if (!window.confirm(`Mark plan #${p.id} as closed at ${f.fillPrice || 'unknown price'}? Use this only after confirming the fill with the broker.`)) return
    const r = await act.run(() => fnoApi.exitMarkClosed(p.id, num(f.fillPrice)), `Plan #${p.id} marked closed`)
    if (r) {
      setPanel(null)
      await refresh()
    }
  }
  const sweep = async () => {
    const { prices, bad } = parsePrices(sweepText)
    if (bad.length) {
      act.setError(`Could not read: ${bad.slice(0, 3).join(' | ')}`)
      return
    }
    if (!sweepDry && !window.confirm('Run the exit sweep LIVE? Every plan whose stop, target, time stop or expiry force-close has triggered gets a real exit order.')) return
    const r = await act.run(() => fnoApi.exitSweep(prices, sweepDry), `Sweep done (${sweepDry ? 'dry run' : 'live'})`)
    if (r) {
      setSweepOut(r.results)
      await refresh()
    }
  }

  if (loading && !data) return <LoadingState label="Loading exit plans" rows={5} />
  if (!data) return <ErrorLine error={error ?? 'Exit plans unavailable'} />

  return (
    <div className="space-y-3">
      <Notice tone="info" title="BRD §5 — exits are fixed at entry">
        Each released order gets an exit plan with its stop, target, time stop and, for short option legs, the expiry force-close. Stops and targets can only be tightened. The sweep evaluates every open plan against the prices you give it; in production it runs from the scheduler every minute (manage.py fno_exit_sweep). A manual close goes through the same gateway and is refused while the kill switch is triggered.
      </Notice>
      <ErrorLine error={act.error} ok={act.ok} />

      <Card>
        <CardHeader title={`Exit plans (${plans.length})`} icon={<DoorOpen />} actions={<Toggle checked={showClosed} onChange={setShowClosed} label="Show closed" />} />
        <div className="overflow-x-auto">
          <Table>
            <THead><TR><TH>#</TH><TH>Order ref</TH><TH>Symbol</TH><TH>Side</TH><TH className="text-right">Qty</TH><TH className="text-right">Entry</TH><TH className="text-right">Stop</TH><TH className="text-right">Target</TH><TH>Time stop</TH><TH>Expiry close</TH><TH>Status</TH><TH /></TR></THead>
            <TBody>
              {plans.map((p) => (
                <TR key={p.id}>
                  <TD className="num">{p.id}</TD>
                  <TD className="font-mono text-[11px]">{p.orderRef}</TD>
                  <TD className="font-mono">{p.symbol}</TD>
                  <TD><Badge tone={p.side === 'BUY' ? 'up' : 'down'}>{p.side}</Badge></TD>
                  <TD className="num text-right">{p.filledQty}</TD>
                  <TD className="num text-right">{fmtN(p.entryPrice)}</TD>
                  <TD className="num text-right">{fmtN(p.stop)}</TD>
                  <TD className="num text-right">{p.target === null ? '—' : fmtN(p.target)}</TD>
                  <TD className="text-[11px]">{when(p.maxHoldUntil)}</TD>
                  <TD className="text-[11px]">{p.expiryForceCloseAt ? when(p.expiryForceCloseAt) : '—'}</TD>
                  <TD><Badge tone={STATUS_TONE[p.status]}>{p.status}</Badge>{p.closeReason && <span className="ml-1 text-[10.5px] text-muted-foreground">{p.closeReason}</span>}</TD>
                  <TD>
                    {p.status !== 'CLOSED' && (
                      <div className="flex gap-1">
                        <Button size="xs" variant="outline" onClick={() => open(p.id, 'tighten', p)}>Tighten</Button>
                        <Button size="xs" variant="outline" onClick={() => open(p.id, 'close', p)}>Close</Button>
                        <Button size="xs" variant="ghost" onClick={() => open(p.id, 'mark', p)}>Mark closed</Button>
                      </div>
                    )}
                  </TD>
                </TR>
              ))}
              {plans.length === 0 && <TR><TD colSpan={12} className="py-4 text-center text-muted-foreground">No {showClosed ? '' : 'open '}exit plans.</TD></TR>}
            </TBody>
          </Table>
        </div>
        {panel && (() => {
          const p = data.find((x) => x.id === panel.id)
          if (!p) return null
          return (
            <CardBody className="border-t">
              {panel.kind === 'tighten' && (
                <div className="flex flex-wrap items-end gap-2">
                  <Field label={`New stop (current ${fmtN(p.stop)})`}><Input type="number" step="0.05" value={f.stop} onChange={(e) => setF({ ...f, stop: e.target.value })} className="w-36" /></Field>
                  <Field label={`New target (current ${p.target === null ? '—' : fmtN(p.target)})`}><Input type="number" step="0.05" value={f.target} onChange={(e) => setF({ ...f, target: e.target.value })} className="w-36" /></Field>
                  <Button size="sm" disabled={act.busy} onClick={() => void tighten(p)}>Apply</Button>
                  <Help>Widening is refused by the server; the adjustment is logged on the plan.</Help>
                </div>
              )}
              {panel.kind === 'close' && (
                <div className="flex flex-wrap items-end gap-2">
                  <Field label="Reason"><Input value={f.reason} onChange={(e) => setF({ ...f, reason: e.target.value })} className="w-48" /></Field>
                  <Toggle checked={f.dryRun} onChange={(v) => setF({ ...f, dryRun: v })} label="Dry run (construct only)" />
                  <Button size="sm" variant={f.dryRun ? 'secondary' : 'destructive'} disabled={act.busy} onClick={() => void close(p)}>{f.dryRun ? 'Construct exit' : 'Send exit order'}</Button>
                </div>
              )}
              {panel.kind === 'mark' && (
                <div className="flex flex-wrap items-end gap-2">
                  <Field label="Fill price (from the broker)"><Input type="number" step="0.05" value={f.fillPrice} onChange={(e) => setF({ ...f, fillPrice: e.target.value })} className="w-36" /></Field>
                  <Button size="sm" variant="outline" disabled={act.busy} onClick={() => void mark(p)}>Mark closed</Button>
                  <Help>Records the close without sending anything, for exits done at the broker terminal.</Help>
                </div>
              )}
            </CardBody>
          )
        })()}
      </Card>

      <div className="grid gap-3 lg:grid-cols-2">
        <Card>
          <CardHeader title="Exit sweep" icon={<Play />} subtitle="Evaluate every open plan against these prices: stop, target, time stop, expiry force-close." />
          <CardBody className="space-y-2">
            <Textarea value={sweepText} onChange={(e) => setSweepText(e.target.value)} placeholder={'One per line: SYMBOL price\nNIFTY26JAN24000CE 182.5'} className="min-h-[96px] font-mono text-[12px]" />
            <div className="flex flex-wrap items-center gap-3">
              <Toggle checked={sweepDry} onChange={setSweepDry} label="Dry run" />
              <Button size="sm" variant={sweepDry ? 'secondary' : 'destructive'} disabled={act.busy || !sweepText.trim()} onClick={() => void sweep()}><Play /> Run sweep</Button>
            </div>
          </CardBody>
        </Card>
        <Card>
          <CardHeader title="Last result" />
          <CardBody>{sweepOut ? <JsonBlock value={sweepOut} /> : <Help>Nothing run yet.</Help>}</CardBody>
        </Card>
      </div>
    </div>
  )
}
