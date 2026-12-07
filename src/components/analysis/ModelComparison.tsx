import { useEffect, useMemo, useState } from 'react'
import { Cpu, Loader2 } from 'lucide-react'
import { MODELS, evaluate, forecast, type Evaluation, type Forecast, type ModelId } from '@/lib/models'
import { Badge, Card, CardBody, CardHeader } from '@/components/ui/primitives'
import { Table, TBody, TD, TH, THead, TR } from '@/components/ui/table'
import { Notice } from '@/components/common'
import { cn, fmtPct, toneClass } from '@/lib/utils'

interface Row {
  id: ModelId
  f: Forecast | null
  e: Evaluation | null
}

const pct = (v: number | null | undefined, d = 1) => (v === null || v === undefined ? '—' : fmtPct(v, d))

/** Verdict from the walk-forward test: probabilistic accuracy (Brier) vs the base rate. */
function verdict(e: Evaluation | null, id: ModelId) {
  if (id === 'base-rate') return { tone: 'muted' as const, text: 'Baseline' }
  if (!e || e.tests < 15) return { tone: 'muted' as const, text: 'Too few tests' }
  if (e.brier < e.baseBrier * 0.98) return { tone: 'up' as const, text: 'Beats baseline' }
  if (e.brier <= e.baseBrier * 1.02) return { tone: 'warn' as const, text: 'Same as baseline' }
  return { tone: 'down' as const, text: 'Worse than baseline' }
}

/**
 * Several model types estimate the H-session outcome for the same setup, each scored by
 * a walk-forward test on this stock's own history.
 */
export function ModelComparison({ symbol, benchmark, featureIdx, holding }: { symbol: string; benchmark: string; featureIdx: number; holding: number }) {
  const [selected, setSelected] = useState<ModelId>('ensemble')
  const [rows, setRows] = useState<Row[] | null>(null)
  const key = `${symbol}|${benchmark}|${featureIdx}|${holding}`

  useEffect(() => {
    setRows(null)
    // Defer the training/testing work so the page paints first.
    const t = setTimeout(() => {
      setRows(MODELS.map((m) => ({ id: m.id, f: forecast(m.id, symbol, benchmark, featureIdx, holding), e: evaluate(m.id, symbol, benchmark, featureIdx, holding) })))
    }, 60)
    return () => clearTimeout(t)
  }, [key]) // eslint-disable-line react-hooks/exhaustive-deps

  const info = MODELS.find((m) => m.id === selected)!
  const sel = rows?.find((r) => r.id === selected)
  const winners = useMemo(() => (rows ?? []).filter((r) => verdict(r.e, r.id).tone === 'up').map((r) => MODELS.find((m) => m.id === r.id)!.label), [rows])

  return (
    <Card>
      <CardHeader
        icon={<Cpu />}
        title="AI model types"
        subtitle={`${MODELS.length} models estimate the next ${holding} sessions for ${symbol}; each is tested walk-forward on this stock's own history`}
      />
      <CardBody className="space-y-3">
        {!rows ? (
          <div className="flex items-center gap-2 py-6 text-xs text-muted-foreground"><Loader2 className="size-4 animate-spin" /> Training and testing models on {symbol}'s history…</div>
        ) : (
          <>
            <div className="overflow-x-auto">
              <Table>
                <THead>
                  <TR>
                    <TH>Model</TH>
                    <TH className="text-right">Median</TH>
                    <TH className="text-right">Likely range (10–90%)</TH>
                    <TH className="text-right">Chance up</TH>
                    <TH className="text-right" title="Share of past test dates where the model got the direction right (baseline in brackets)">Direction right</TH>
                    <TH className="text-right" title="Share of actual outcomes that fell inside the model's 10–90% range (target about 80%)">Range held</TH>
                    <TH>Walk-forward verdict</TH>
                  </TR>
                </THead>
                <TBody>
                  {rows.map(({ id, f, e }) => {
                    const m = MODELS.find((x) => x.id === id)!
                    const v = verdict(e, id)
                    return (
                      <TR key={id} className={cn('cursor-pointer', selected === id && 'bg-accent/50')} onClick={() => setSelected(id)}>
                        <TD>
                          <div className="font-medium">{m.label}</div>
                          <div className="text-[10px] text-muted-foreground">{m.kind}</div>
                        </TD>
                        <TD className={cn('num text-right', f?.median !== null && f?.median !== undefined && toneClass(f.median))}>{pct(f?.median)}</TD>
                        <TD className="num text-right text-muted-foreground">{f ? `${pct(f.p10)} to ${pct(f.p90)}` : '—'}</TD>
                        <TD className="num text-right">{f ? `${Math.round(f.probUp * 100)}%` : '—'}</TD>
                        <TD className="num text-right">{e ? <>{Math.round(e.hitRate * 100)}% <span className="text-muted-foreground">({Math.round(e.baseHitRate * 100)}%)</span></> : '—'}</TD>
                        <TD className="num text-right">{e ? `${Math.round(e.coverage * 100)}%` : '—'}</TD>
                        <TD><Badge tone={v.tone}>{v.text}</Badge></TD>
                      </TR>
                    )
                  })}
                </TBody>
              </Table>
            </div>
            <div className="rounded-md border p-3 text-[12px]">
              <div className="mb-1 flex flex-wrap items-center gap-2">
                <span className="font-semibold">{info.label}</span>
                <Badge tone="ai">{info.kind}</Badge>
                {sel?.e && <span className="text-[11px] text-muted-foreground">tested on {sel.e.tests} past dates · trained on {sel.f?.n ?? 0} sessions</span>}
              </div>
              <p className="text-muted-foreground">{info.how}</p>
            </div>
            <Notice tone={winners.length ? 'info' : 'warn'} title={winners.length ? `Beat the baseline for ${symbol} at ${holding} sessions: ${winners.join(', ')}` : `No model beat the simple baseline for ${symbol} at ${holding} sessions`}>
              Verdicts compare each model's probability accuracy (Brier score) with the stock's unconditional base rate over the same past test dates. Short-term stock returns are mostly noise, so failing to beat the baseline is common and is shown as it is. These are historical estimates, not predictions or advice.
            </Notice>
          </>
        )}
      </CardBody>
    </Card>
  )
}
