import { useEffect, useMemo, useState } from 'react'
import { ArrowDownRight, ArrowUpRight, Loader2, PauseCircle, Zap } from 'lucide-react'
import { HORIZONS, type Horizon } from '@/lib/intraday'
import { useIntradayModel } from '@/hooks/useIntradayModel'
import { Input, Segmented } from '@/components/ui/primitives'
import { Stat } from '@/components/common'
import type { ChartPriceLine } from './StockChart'
import { cn, fmtINR, fmtNum, fmtPct } from '@/lib/utils'
import { marketInfo, toTick } from '@/lib/market'
import { Button } from '@/components/ui/button'
import type { TicketPreset } from '@/components/trading/TradeSetupCard'

/** 95% Wilson interval for a hit rate. */
function wilson(hit: number, n: number) {
  if (!n) return [0, 1]
  const z = 1.96
  const d = 1 + (z * z) / n
  const c = (hit + (z * z) / (2 * n)) / d
  const h = (z * Math.sqrt((hit * (1 - hit)) / n + (z * z) / (4 * n * n))) / d
  return [Math.max(0, c - h), Math.min(1, c + h)]
}

/**
 * Live intraday "next move" for the Manual Trading chart: the Ensemble model's call for the next
 * 15/30/60 minutes, shown as a trade only at a confidence level that was profitable after charges
 * in the walk-forward test, with the expected profit for the user's trade size and the likely
 * price range drawn on the chart.
 */
export function NextMovePanel({ symbol, onLines, onUse }: { symbol: string; onLines: (l: ChartPriceLine[]) => void; onUse?: (p: TicketPreset) => void }) {
  const [horizon, setHorizon] = useState<Horizon>(3)
  const [amount, setAmount] = useState<string>(marketInfo().code === 'US' ? '10000' : '100000')
  const value = Math.max(0, Number(amount) || 0)
  const m = useIntradayModel(symbol, horizon, ['ensemble'], value || undefined)
  const f = m.forecasts.ensemble
  const ev = m.evals?.[0]
  const hLabel = HORIZONS.find((h) => h.value === horizon)!.label

  const lo = f ? m.price * (1 + f.p10) : 0
  const hi = f ? m.price * (1 + f.p90) : 0
  const mid = f ? m.price * (1 + f.median) : 0
  // Intraday trade levels for a BUY: target halfway between the likely and the 80% high, stop at the 80% low.
  const target = f ? toTick(m.price * (1 + (Math.max(f.median, 0) + f.p90) / 2)) : 0
  const stop = f ? toTick(lo) : 0
  const qty = m.price ? Math.floor(value / m.price) : 0

  // Lowest confidence level that was right more often than not AND profitable after charges on 30+ past calls.
  const proven = useMemo(() => ev?.confidence.filter((c) => c.minProb > 0.5 && c.n >= 30 && c.hitRate > 0.5 && c.netMove > 0).sort((a, b) => a.minProb - b.minProb)[0], [ev])
  const conf = f ? Math.max(f.probUp, 1 - f.probUp) : 0
  const up = !!f && f.probUp >= 0.5
  const isBuy = !!ev && !!f && !!proven && conf >= proven.minProb && up

  const linesKey = f ? `${isBuy}|${lo.toFixed(2)}|${mid.toFixed(2)}|${hi.toFixed(2)}|${target}|${stop}` : ''
  useEffect(() => {
    if (!f) return onLines([])
    onLines(isBuy ? [
      { price: target, title: `Target (${hLabel})`, tone: 'up' },
      { price: mid, title: 'Likely', tone: 'ai', dashed: true },
      { price: stop, title: 'Stop-loss', tone: 'down' },
    ] : [
      { price: hi, title: `${hLabel} high`, tone: 'ai', dashed: true },
      { price: mid, title: `${hLabel} likely`, tone: 'ai' },
      { price: lo, title: `${hLabel} low`, tone: 'ai', dashed: true },
    ])
  }, [linesKey]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => onLines([]), [symbol]) // eslint-disable-line react-hooks/exhaustive-deps

  if (m.error) return <p className="text-[11px] text-muted-foreground">Next-move model unavailable: {m.error}</p>
  if (!m.data) return <p className="flex items-center gap-1 text-[11px] text-muted-foreground"><Loader2 className="size-3 animate-spin" /> Loading 5-minute history…</p>
  if (m.days < 20) return <p className="text-[11px] text-muted-foreground">Next move: {symbol} has only {m.days} day(s) of 5-minute history; 20 are needed for an honest test.</p>

  let action: 'BUY' | 'DOWN' | 'NONE' = 'NONE'
  let why = ''
  if (!ev) why = 'Testing the model on past days…'
  else if (!f) why = 'No forecast for the current bar.'
  else if (!proven) why = `In the last ${ev.days} days no confidence level was profitable after charges on ${symbol}. The model's calls here are a coin flip — no trade.`
  else if (conf < proven.minProb) why = `The model is only ${Math.round(conf * 100)}% sure now. On ${symbol} it has made money only when at least ${Math.round(proven.minProb * 100)}% sure — no trade.`
  else action = up ? 'BUY' : 'DOWN'

  const [ciLo, ciHi] = proven ? wilson(proven.hitRate, proven.n) : [0, 0]
  const expected = proven ? value * proven.netMove : 0
  const tone = action === 'BUY' ? 'border-up/40 bg-up/10 text-up' : action === 'DOWN' ? 'border-down/40 bg-down/10 text-down' : 'border-border bg-muted/40 text-muted-foreground'
  const Icon = action === 'BUY' ? ArrowUpRight : action === 'DOWN' ? ArrowDownRight : PauseCircle

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2 text-[11px]">
        <span className="flex items-center gap-1 font-medium"><Zap className="size-3.5 text-ai" /> Next move (intraday)</span>
        <Segmented size="xs" value={String(horizon)} onChange={(v) => setHorizon(v === 'close' ? 'close' : (Number(v) as Horizon))} options={HORIZONS.map((h) => ({ value: String(h.value), label: h.label }))} />
        <label className="ml-auto flex items-center gap-1 text-muted-foreground">
          Trade size {marketInfo().code === 'US' ? '$' : '₹'}
          <Input className="h-6 w-24 text-[12px]" inputMode="numeric" value={amount} onChange={(e) => setAmount(e.target.value.replace(/[^\d]/g, ''))} />
        </label>
        {!ev && <span className="flex items-center gap-1 text-muted-foreground"><Loader2 className="size-3 animate-spin" /> testing on past days…</span>}
      </div>

      <div className={cn('flex items-start gap-2 rounded-md border px-3 py-2', tone)}>
        <Icon className="mt-0.5 size-5 shrink-0" />
        <div className="min-w-0 text-[12px] leading-snug text-foreground">
          <div className="text-[14px] font-bold">
            {action === 'BUY' ? `BUY — likely up in the next ${hLabel}` : action === 'DOWN' ? `DOWN expected in the next ${hLabel} — don't buy; exit if you hold` : 'NO TRADE right now'}
          </div>
          {action === 'NONE' ? <div>{why}</div> : (
            <div>
              Model is {Math.round(conf * 100)}% sure. At this confidence it was right <strong>{Math.round(proven!.hitRate * 100)}%</strong> of {proven!.n} past calls
              (true rate likely {Math.round(ciLo * 100)}–{Math.round(ciHi * 100)}%), about {proven!.perDay.toFixed(1)} signals a day.
              {action === 'DOWN' && ' Short selling is not simulated, so this is a warning, not a trade.'}
            </div>
          )}
        </div>
      </div>

      {f && action === 'BUY' && (
        <div className="space-y-2 rounded-md border border-up/30 p-2">
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <Stat label="Entry (now)" value={fmtNum(m.price)} sub={`${qty} shares · intraday (MIS)`} />
            <Stat label={`Target (${hLabel})`} value={fmtNum(target)} sub={`${fmtPct(target / m.price - 1, 2)} · ${fmtINR((target - m.price) * qty - value * m.costPct)} after charges`} tone={1} />
            <Stat label="Stop-loss" value={fmtNum(stop)} sub={`${fmtPct(stop / m.price - 1, 2)} · ${fmtINR((stop - m.price) * qty - value * m.costPct)} after charges`} tone={-1} />
            <Stat label="Reward : risk" value={stop < m.price ? `${((target - m.price) / (m.price - stop)).toFixed(2)} : 1` : '—'} sub={`exit at ${horizon === 'close' ? '15:20 square-off' : `the end of ${hLabel}`} if neither is hit`} />
          </div>
          {onUse && qty > 0 && (
            <Button variant="buy" size="sm" className="w-full" onClick={() => onUse({ id: Date.now(), side: 'BUY', qty, stopLoss: stop, target, product: 'MIS', note: `Next move ${hLabel}: BUY ${Math.round(conf * 100)}% sure; target ${target}, stop ${stop}` })}>
              Fill order ticket (BUY {qty} intraday)
            </Button>
          )}
          <p className="text-[10.5px] text-muted-foreground">Target and stop are a plan drawn on the chart. The app does not sell automatically at them: place a Sell · SL order at the stop after buying.</p>
        </div>
      )}

      {f && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <Stat label={`Likely range in ${hLabel} (80%)`} value={`${fmtNum(lo)} – ${fmtNum(hi)}`} sub={`${fmtPct(f.p10, 2)} to ${fmtPct(f.p90, 2)} · drawn on chart`} />
          <Stat label="Chance of a rise" value={`${Math.round(f.probUp * 100)}%`} sub={`middle ${fmtNum(mid)} (${fmtPct(f.median, 2)})`} />
          <Stat
            label={`Expected profit per trade (${value ? fmtINR(value, true) : '—'})`}
            value={proven ? fmtINR(expected) : '—'}
            tone={proven ? expected : undefined}
            sub={proven ? `avg of past ≥${Math.round(proven.minProb * 100)}% calls, after ${fmtINR(value * m.costPct)} charges` : 'no profitable setting found'}
          />
          <Stat
            label="One trade can end between"
            value={value ? `${fmtINR(value * (f.p10 - m.costPct))} to ${fmtINR(value * (f.p90 - m.costPct))}` : '—'}
            sub="80% range after charges (BUY side)"
          />
        </div>
      )}
      <p className="text-[10.5px] leading-snug text-muted-foreground">
        Ensemble of logistic, k-NN and ridge models on 5-minute bars, re-tested on the last {ev?.days ?? '…'} days it never trained on.
        "Expected profit" is an average: single trades win or lose, and about {proven ? Math.round((1 - proven.hitRate) * 10) : 5} in 10 lose even when the model is confident.
        Slippage is not included and can remove a 0.1% edge. No model predicts the next move accurately — use a stop-loss. Not investment advice.
      </p>
    </div>
  )
}
