import { useEffect, useState } from 'react'
import { Loader2, TrendingUp } from 'lucide-react'
import { forecastCone, type ForecastCone } from '@/lib/models'
import { benchmarkSymbol, getDaily } from '@/data/provider'
import { Segmented } from '@/components/ui/primitives'
import { Stat } from '@/components/common'
import { fmtNum, fmtPct } from '@/lib/utils'
import { useAppStore } from '@/store/useAppStore'
import type { ForecastPoint } from './StockChart'

type Horizon = '0' | '5' | '10' | '20' | '60'
const HORIZONS: { value: Horizon; label: string }[] = [
  { value: '0', label: 'Off' },
  { value: '5', label: '5D' },
  { value: '10', label: '10D' },
  { value: '20', label: '20D' },
  { value: '60', label: '60D' },
]

/**
 * Forecast cone for the chart: the Ensemble model's median path and 10–90% range over the chosen
 * number of sessions, with the model's own walk-forward record on this stock shown beside it.
 * Recomputed per stock, horizon and session — not on every live tick (training takes ~1 s).
 */
export function ForecastPanel({ symbol, intraday, onPoints }: { symbol: string; intraday: boolean; onPoints: (p: ForecastPoint[] | undefined) => void }) {
  const [h, setH] = useState<Horizon>('0')
  const [cone, setCone] = useState<ForecastCone | null>(null)
  const [busy, setBusy] = useState(false)
  const marketVersion = useAppStore((s) => s.marketVersion)
  const daily = getDaily(symbol)
  const lastSession = String(daily[daily.length - 1]?.time ?? '')
  const H = Number(h)

  useEffect(() => {
    setCone(null)
    onPoints(undefined)
    if (!H) return
    setBusy(true)
    // Let the page paint the spinner before the models train.
    const timer = setTimeout(() => {
      const c = forecastCone(symbol, benchmarkSymbol(), H)
      setCone(c)
      setBusy(false)
      onPoints(c?.points)
    }, 30)
    return () => clearTimeout(timer)
  }, [symbol, H, lastSession, marketVersion]) // eslint-disable-line react-hooks/exhaustive-deps

  const f = cone?.final
  const e = cone?.evaluation
  const mid = f ? (f.median ?? (f.p10 + f.p90) / 2) : 0

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2 text-[11px]">
        <span className="flex items-center gap-1 font-medium"><TrendingUp className="size-3.5 text-ai" /> Forecast cone</span>
        <Segmented size="xs" value={h} options={HORIZONS} onChange={setH} />
        {H > 0 && intraday && <span className="text-muted-foreground">Drawn on daily charts only. Switch the interval to 1d to see it.</span>}
        {busy && <span className="flex items-center gap-1 text-muted-foreground"><Loader2 className="size-3 animate-spin" /> Training models on {symbol}'s history…</span>}
      </div>

      {H > 0 && !busy && !cone && <p className="text-[11px] text-muted-foreground">Not enough history for a {H}-session forecast on {symbol}.</p>}

      {cone && f && (
        <>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <Stat label={`Median in ${H} sessions`} value={fmtNum(cone.anchorPrice * (1 + mid))} sub={fmtPct(mid)} tone={mid} />
            <Stat label="Likely range (80%)" value={`${fmtNum(cone.anchorPrice * (1 + f.p10))} – ${fmtNum(cone.anchorPrice * (1 + f.p90))}`} sub={`${fmtPct(f.p10)} to ${fmtPct(f.p90)}`} />
            <Stat label="Chance of a rise" value={fmtPct(f.probUp, 0, false)} sub={`from ${fmtNum(cone.anchorPrice)} on ${cone.anchorDate}`} />
            {e ? (
              <Stat
                label="Direction right in past tests"
                value={fmtPct(e.hitRate, 0, false)}
                sub={`baseline ${fmtPct(e.baseHitRate, 0, false)} · ${e.tests} tests`}
                tone={e.hitRate - e.baseHitRate > 0.05 ? 1 : e.hitRate - e.baseHitRate < -0.05 ? -1 : undefined}
                title="Walk-forward test: the model was re-trained at past dates using only data known then, and its direction compared with what actually happened."
              />
            ) : (
              <Stat label="Direction right in past tests" value="—" sub="not enough history to test" />
            )}
          </div>
          <p className="text-[10.5px] leading-snug text-muted-foreground">
            Ensemble of four models (k-NN, ridge, regime, Monte Carlo), trained only on {symbol}'s own past.
            {e && <> In past tests the actual price ended between the dotted lines {fmtPct(e.coverage, 0, false)} of the time (target 80%).</>}
            {' '}This is a statistical estimate, not a prediction you can rely on, and not advice. No model forecasts prices with anything near 99% accuracy; check the "Direction right" figure before trusting the line.
          </p>
        </>
      )}
    </div>
  )
}
