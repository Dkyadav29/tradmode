import { useState } from 'react'
import { AlertTriangle, Clock, Loader2, Target } from 'lucide-react'
import { HORIZONS, INTRADAY_MODELS, type Horizon, type IForecast, type IModelId } from '@/lib/intraday'
import { useIntradayModel } from '@/hooks/useIntradayModel'
import { marketInfo } from '@/lib/market'
import { Badge, Card, CardBody, CardHeader, Segmented } from '@/components/ui/primitives'
import { Table, TBody, TD, TH, THead, TR } from '@/components/ui/table'
import { EmptyState, Notice } from '@/components/common'
import { cn, fmtINR, fmtPct, toneClass } from '@/lib/utils'

const wallTime = (t: number) => new Date(t * 1000).toISOString().slice(11, 16)
const wallDate = (t: number) => new Date(t * 1000).toISOString().slice(0, 10)

/** Same-day AI analysis: next 15/30/60 minutes or to the close, from 5-minute bars. */
const ALL_MODELS = INTRADAY_MODELS.map((m) => m.id)

export function IntradayAnalysis({ symbol }: { symbol: string }) {
  const [horizon, setHorizon] = useState<Horizon>(3)
  const [model, setModel] = useState<IModelId>('ensemble')
  // 5-minute history (+ live bar), refreshed each minute while open; walk-forward accuracy per stock/horizon.
  const { data, error, bars, days, open, forecasts, evals, costPct } = useIntradayModel(symbol, horizon, ALL_MODELS)
  const now = INTRADAY_MODELS.map((m) => ({ id: m.id, f: forecasts[m.id] ?? null }))

  if (error) return <Card><EmptyState icon={<AlertTriangle />} title="Intraday data unavailable" description={error} /></Card>
  if (!data) return <Card><div className="flex items-center gap-2 p-6 text-xs text-muted-foreground"><Loader2 className="size-4 animate-spin" /> Loading 5-minute history for {symbol}…</div></Card>
  if (days < 20) {
    return (
      <Card>
        <EmptyState
          title="Not enough intraday history yet"
          description={`${symbol} has ${days} day(s) of 5-minute bars. At least 20 days are needed (10 to train, 10+ to test) — with fewer, accuracy numbers are luck, not skill. The server downloads up to 60 days from the data source and keeps adding every trading day.`}
        />
      </Card>
    )
  }

  const last = bars[bars.length - 1]
  const hLabel = HORIZONS.find((h) => h.value === horizon)!.label
  const sel = evals?.find((e) => e.model === model)
  const best = sel?.confidence.filter((c) => c.n >= 30).sort((a, b) => b.hitRate - a.hitRate)[0]

  return (
    <div className="space-y-3">
      <Notice tone="warn" title="No model is 100% accurate">
        Short-term price moves are mostly random. These models are tested honestly on past days they never saw; read the accuracy and the confidence table before acting, and use stop-losses. Not investment advice.
      </Notice>
      <Card>
        <CardHeader
          icon={<Clock />}
          title={`${symbol} · same-day outlook (${hLabel})`}
          subtitle={`${open ? 'Live' : 'Market closed — from the last bar of'} ${wallDate(last.t)} ${wallTime(last.t)} ${marketInfo().tzLabel} · ${days} days of 5-minute history`}
          actions={<Segmented size="xs" value={String(horizon)} onChange={(v) => setHorizon(v === 'close' ? 'close' : (Number(v) as Horizon))} options={HORIZONS.map((h) => ({ value: String(h.value), label: h.label }))} />}
        />
        <CardBody className="overflow-x-auto">
          <Table>
            <THead>
              <TR>
                <TH>Model</TH>
                <TH>Call</TH>
                <TH className="text-right">Chance up</TH>
                <TH className="text-right">Expected move</TH>
                <TH className="text-right">Likely range (10–90%)</TH>
                <TH className="text-right">Direction right (past days)</TH>
              </TR>
            </THead>
            <TBody>
              {now.map(({ id, f }) => {
                const info = INTRADAY_MODELS.find((m) => m.id === id)!
                const ev = evals?.find((e) => e.model === id)
                return (
                  <TR key={id} className={cn('cursor-pointer', model === id && 'bg-accent/50')} onClick={() => setModel(id)}>
                    <TD className="font-medium">{info.label}</TD>
                    <TD><Call f={f} /></TD>
                    <TD className="num text-right">{f ? `${Math.round(f.probUp * 100)}%` : '—'}</TD>
                    <TD className={cn('num text-right', f && toneClass(f.median))}>{f ? `${fmtPct(f.median, 2)} (${fmtINR(f.median * last.c)})` : '—'}</TD>
                    <TD className="num text-right text-muted-foreground">{f ? `${fmtPct(f.p10, 2)} to ${fmtPct(f.p90, 2)}` : '—'}</TD>
                    <TD className="num text-right">{ev ? <>{Math.round(ev.hitRate * 100)}% <span className="text-muted-foreground">(base {Math.round(ev.baseHitRate * 100)}%)</span></> : <Loader2 className="ml-auto size-3.5 animate-spin" />}</TD>
                  </TR>
                )
              })}
            </TBody>
          </Table>
          <p className="mt-2 text-[11.5px] text-muted-foreground">{INTRADAY_MODELS.find((m) => m.id === model)!.how}</p>
        </CardBody>
      </Card>

      <Card>
        <CardHeader icon={<Target />} title={`Accuracy when confident · ${INTRADAY_MODELS.find((m) => m.id === model)!.label}`} subtitle={sel ? `Walk-forward test on the last ${sel.days} trading days (${sel.tests.toLocaleString()} 5-minute calls), each day predicted by a model trained only on earlier days` : 'Testing on past days…'} />
        <CardBody className="space-y-2">
          {!sel ? (
            <div className="flex items-center gap-2 text-xs text-muted-foreground"><Loader2 className="size-4 animate-spin" /> Training and testing…</div>
          ) : (
            <>
              <div className="overflow-x-auto">
                <Table>
                  <THead>
                    <TR>
                      <TH>Act only when the model is at least</TH>
                      <TH className="text-right">Calls</TH>
                      <TH className="text-right">Per day</TH>
                      <TH className="text-right">Direction right</TH>
                      <TH className="text-right">Avg move earned</TH>
                      <TH className="text-right">After charges</TH>
                    </TR>
                  </THead>
                  <TBody>
                    {sel.confidence.map((c) => (
                      <TR key={c.minProb}>
                        <TD>{c.minProb === 0.5 ? 'Every call' : `${Math.round(c.minProb * 100)}% sure (up or down)`}</TD>
                        <TD className="num text-right">{c.n.toLocaleString()}</TD>
                        <TD className="num text-right">{c.perDay.toFixed(1)}</TD>
                        <TD className={cn('num text-right font-semibold', c.n >= 30 ? (c.hitRate > 0.55 ? 'text-up' : c.hitRate < 0.5 ? 'text-down' : '') : 'text-muted-foreground')}>{c.n ? `${Math.round(c.hitRate * 100)}%` : '—'}{c.n > 0 && c.n < 30 && <span className="ml-1 text-[10px] font-normal">(too few)</span>}</TD>
                        <TD className={cn('num text-right', toneClass(c.avgMove))}>{c.n ? fmtPct(c.avgMove, 3) : '—'}</TD>
                        <TD className={cn('num text-right', toneClass(c.netMove))}>{c.n ? fmtPct(c.netMove, 3) : '—'}</TD>
                      </TR>
                    ))}
                  </TBody>
                </Table>
              </div>
              <p className="text-[11.5px] text-muted-foreground">
                “After charges” subtracts a round trip of {fmtPct(costPct, 3)} ({marketInfo().hasIntraday ? 'intraday' : 'cash'} charges at your settings for a ~{marketInfo().code === 'US' ? '$10,000' : '₹1 lakh'} trade).
                {best ? <> Best measured: <strong>{Math.round(best.hitRate * 100)}% right</strong> when ≥{Math.round(best.minProb * 100)}% sure, on {best.n} calls ({best.perDay.toFixed(1)}/day){best.netMove > 0 ? ', positive after charges' : ', but not profitable after charges'}.</> : ' Not enough confident calls to judge yet.'}
              </p>
              <Badge tone={sel.brier < sel.baseBrier * 0.99 ? 'up' : 'warn'}>{sel.brier < sel.baseBrier * 0.99 ? 'Beats the baseline on probability accuracy' : 'Does not beat the baseline on probability accuracy'}</Badge>
            </>
          )}
        </CardBody>
      </Card>
    </div>
  )
}

function Call({ f }: { f: IForecast | null }) {
  if (!f) return <span className="text-muted-foreground">—</span>
  const strength = Math.max(f.probUp, 1 - f.probUp)
  if (strength < 0.55) return <Badge tone="muted">No edge</Badge>
  return <Badge tone={f.probUp > 0.5 ? 'up' : 'down'}>{f.probUp > 0.5 ? 'Up' : 'Down'} · {Math.round(strength * 100)}%</Badge>
}
