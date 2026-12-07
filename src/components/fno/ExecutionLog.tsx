import { Fragment, useState } from 'react'
import { ChevronDown, ChevronRight, Link2, ScrollText } from 'lucide-react'
import { Badge, Card, CardBody, CardHeader, Field, Input, Select } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { LoadingState } from '@/components/common'
import { Table, TBody, TD, TH, THead, TR } from '@/components/ui/table'
import { fnoApi, type FnoChainCheck, type FnoVeto } from '@/api/fno'
import { ErrorLine, Help, JsonBlock, Pairs, STAGE_TONE, useAction, useLoader, when } from './shared'

const STAGES = ['SIGNAL', 'SHADOW', 'VETO', 'RELEASED', 'ACK', 'REJECTED', 'FILL', 'CANCELLED', 'EXIT', 'KILL']

export function ExecutionLog({ vetoes }: { vetoes: FnoVeto[] }) {
  const [filters, setFilters] = useState({ stage: '', veto: '', orderRef: '', limit: '100' })
  const [applied, setApplied] = useState(filters)
  const { data, error, loading, reload } = useLoader(() => fnoApi.records({ limit: Number(applied.limit) || 100, stage: applied.stage || undefined, veto: applied.veto || undefined, orderRef: applied.orderRef.trim() || undefined }), [applied])
  const [open, setOpen] = useState<number | null>(null)
  const [chain, setChain] = useState<FnoChainCheck | null>(null)
  const act = useAction()

  const verify = async () => {
    const r = await act.run(fnoApi.verifyChain)
    if (r) setChain(r)
  }

  return (
    <div className="space-y-3">
      <Card>
        <CardHeader title="Execution log" icon={<ScrollText />} subtitle="Append-only and hash-chained (BRD §1.4): signal timestamp, model version, feature hash, parameters, acknowledgement, fill and every rejection with its veto code."
          actions={
            <>
              <Button size="sm" variant="outline" disabled={act.busy} onClick={() => void verify()}><Link2 /> Verify hash chain</Button>
              {chain && <Badge tone={chain.ok ? 'up' : 'down'}>{chain.ok ? `intact · ${chain.checked} records` : `BROKEN at #${chain.brokenAt}`}</Badge>}
            </>
          } />
        <CardBody className="flex flex-wrap items-end gap-2">
          <Field label="Stage"><Select value={filters.stage} onChange={(e) => setFilters({ ...filters, stage: e.target.value })} className="w-36"><option value="">any</option>{STAGES.map((s) => <option key={s}>{s}</option>)}</Select></Field>
          <Field label="Veto code"><Select value={filters.veto} onChange={(e) => setFilters({ ...filters, veto: e.target.value })} className="w-56"><option value="">any</option>{vetoes.map((v) => <option key={v.code} value={v.code}>{v.code}</option>)}</Select></Field>
          <Field label="Order ref"><Input value={filters.orderRef} onChange={(e) => setFilters({ ...filters, orderRef: e.target.value })} placeholder="fo_…" className="w-56 font-mono" /></Field>
          <Field label="Rows"><Select value={filters.limit} onChange={(e) => setFilters({ ...filters, limit: e.target.value })} className="w-24">{['50', '100', '250', '500', '1000'].map((n) => <option key={n}>{n}</option>)}</Select></Field>
          <Button size="sm" onClick={() => setApplied(filters)}>Apply</Button>
          <Button size="sm" variant="ghost" onClick={() => { const f = { stage: '', veto: '', orderRef: '', limit: '100' }; setFilters(f); setApplied(f) }}>Clear</Button>
          <Button size="sm" variant="ghost" onClick={() => void reload()}>Refresh</Button>
          {data && <Help>{data.count.toLocaleString('en-IN')} matching record(s){applied.orderRef ? ', oldest first for this order' : ', newest first'}.</Help>}
        </CardBody>
        <ErrorLine error={error ?? act.error} className="mx-3 mb-3" />
        {loading && !data && <LoadingState label="Loading records" rows={5} />}
        {data && (
          <div className="overflow-x-auto">
            <Table>
              <THead><TR><TH /><TH>Time (IST)</TH><TH>Order ref</TH><TH>Stage</TH><TH>Symbol</TH><TH>Veto</TH><TH>Reason</TH><TH>Model</TH><TH>Algo</TH><TH className="text-right">Phase</TH></TR></THead>
              <TBody>
                {data.results.map((r) => (
                  <Fragment key={r.id}>
                    <TR className="cursor-pointer" onClick={() => setOpen(open === r.id ? null : r.id)}>
                      <TD className="w-6 text-muted-foreground">{open === r.id ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />}</TD>
                      <TD>{when(r.ts)}</TD>
                      <TD className="font-mono text-[11px]">{r.orderRef}</TD>
                      <TD><Badge tone={STAGE_TONE[r.stage] ?? 'muted'}>{r.stage}</Badge></TD>
                      <TD className="font-mono">{r.symbol}</TD>
                      <TD className="font-mono">{r.vetoCode}</TD>
                      <TD className="max-w-md truncate whitespace-normal" title={r.reason}>{r.reason}</TD>
                      <TD>{r.modelVersion}{r.rolloutStage ? <span className="ml-1 text-[10px] text-muted-foreground">{r.rolloutStage}</span> : null}</TD>
                      <TD className="font-mono text-[11px]">{r.algoId}</TD>
                      <TD className="num text-right">{r.phase}</TD>
                    </TR>
                    {open === r.id && (
                      <TR>
                        <TD colSpan={10} className="whitespace-normal bg-muted/30">
                          <div className="grid gap-3 py-1 lg:grid-cols-3">
                            <Pairs items={[
                              ['Record', `#${r.id}`],
                              ['Signal time', r.signalTs ? when(r.signalTs) : '—'],
                              ['Feature hash', <span className="break-all font-mono text-[10.5px]">{r.featureHash || '—'}</span>],
                              ['Fill', r.fillPrice === null ? '—' : `${r.filledQty ?? '?'} @ ${r.fillPrice}`],
                              ['Hash', <span className="break-all font-mono text-[10.5px]">{r.hash}</span>],
                              ['Previous', <span className="break-all font-mono text-[10.5px]">{r.prevHash || '(genesis)'}</span>],
                            ]} />
                            <div><Help className="mb-1">Order as sent / constructed</Help><JsonBlock value={r.order} className="max-h-48" /></div>
                            <div><Help className="mb-1">{Object.keys(r.brokerAck ?? {}).length ? 'Broker acknowledgement' : 'Stage data'}</Help><JsonBlock value={Object.keys(r.brokerAck ?? {}).length ? r.brokerAck : r.data} className="max-h-48" /></div>
                          </div>
                        </TD>
                      </TR>
                    )}
                  </Fragment>
                ))}
                {data.results.length === 0 && <TR><TD colSpan={10} className="py-4 text-center text-muted-foreground">No execution records match.</TD></TR>}
              </TBody>
            </Table>
          </div>
        )}
      </Card>
    </div>
  )
}
