import { useEffect, useMemo, useState } from 'react'
import { api } from '@/api/client'
import { buildRows, evaluateIntraday, forecastNow, toBars, type Horizon, type IBar, type IEvaluation, type IModelId } from '@/lib/intraday'
import { computeCharges } from '@/lib/charges'
import { getQuote } from '@/data/provider'
import { marketSession } from '@/data/calendar'
import { useAppStore } from '@/store/useAppStore'
import { useTickVersion } from '@/hooks/useLiveTicks'
import { marketInfo } from '@/lib/market'

interface BarsPayload {
  symbol: string
  benchmark: string | null
  bars: Record<string, [number, number, number, number, number, number][]>
}

/** Round-trip charges of an intraday trade of `qty` shares at `px`, as a fraction of its value. */
export function roundTripCost(cfg: ReturnType<typeof useAppStore.getState>['chargeConfig'], px: number, qty: number) {
  if (!px || !qty) return 0
  const product = marketInfo().hasIntraday ? 'MIS' : 'CNC'
  const c = computeCharges(cfg, { side: 'BUY', product, qty, price: px }).total + computeCharges(cfg, { side: 'SELL', product, qty, price: px }).total
  return c / (qty * px)
}

/**
 * 5-minute history (+ today's live bar on the tick price), feature rows for `horizon`, and the
 * walk-forward evaluation of `models`. Bars refresh every minute while the market is open;
 * the evaluation is recomputed only when the stock, horizon or bar count changes.
 */
export function useIntradayModel(symbol: string, horizon: Horizon, models: IModelId[], tradeValue?: number) {
  const cfg = useAppStore((s) => s.chargeConfig)
  const tick = useTickVersion()
  const [data, setData] = useState<{ bars: IBar[]; bench: IBar[] } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [evals, setEvals] = useState<IEvaluation[] | null>(null)
  const open = marketSession().state === 'OPEN'

  useEffect(() => {
    let stop = false
    const load = async () => {
      try {
        const p = await api<BarsPayload>(`/intraday/${encodeURIComponent(symbol)}`)
        if (!stop) {
          setData({ bars: toBars(p.bars[p.symbol] ?? []), bench: toBars(p.benchmark ? p.bars[p.benchmark] ?? [] : []) })
          setError(null)
        }
      } catch (e) {
        if (!stop) setError(e instanceof Error ? e.message : String(e))
      }
    }
    setData(null)
    setEvals(null)
    void load()
    const t = open ? setInterval(load, 60_000) : undefined
    return () => {
      stop = true
      if (t) clearInterval(t)
    }
  }, [symbol, open])

  const bars = useMemo(() => {
    if (!data?.bars.length) return []
    const q = getQuote(symbol)
    const out = data.bars.slice()
    const last = out[out.length - 1]
    if (open && Number.isFinite(q.last) && q.last > 0) out[out.length - 1] = { ...last, c: q.last, h: Math.max(last.h, q.last), l: Math.min(last.l, q.last) }
    return out
  }, [data, symbol, open, tick]) // eslint-disable-line react-hooks/exhaustive-deps

  const rows = useMemo(() => (bars.length ? buildRows(bars, data?.bench ?? [], horizon) : []), [bars, data, horizon])
  const days = useMemo(() => new Set(bars.map((b) => Math.floor(b.t / 86400))).size, [bars])
  const modelsKey = models.join(',')
  const forecasts = useMemo(() => Object.fromEntries(models.map((m) => [m, forecastNow(rows, m)])), [rows, modelsKey]) // eslint-disable-line react-hooks/exhaustive-deps

  // Charges for a trade of `tradeValue` (default ≈ ₹1 lakh / $10,000).
  const px = bars[bars.length - 1]?.c ?? 0
  const value = tradeValue ?? (marketInfo().code === 'US' ? 10_000 : 100_000)
  const qty = px ? Math.max(1, Math.floor(value / px)) : 0
  const costPct = useMemo(() => roundTripCost(cfg, px, qty), [cfg, px, qty])

  // Not keyed on costPct itself: it moves slightly with every tick, and the test takes ~1 s.
  const evalKey = `${symbol}|${horizon}|${data ? data.bars.length : 0}|${modelsKey}|${value}|${cfg ? JSON.stringify(cfg).length : 0}`
  useEffect(() => {
    if (!rows.length) return
    setEvals(null)
    const t = setTimeout(() => setEvals(models.map((m) => evaluateIntraday(rows, m, costPct)).filter((e): e is IEvaluation => !!e)), 50)
    return () => clearTimeout(t)
  }, [evalKey]) // eslint-disable-line react-hooks/exhaustive-deps

  return { data, error, bars, rows, days, open, forecasts, evals, costPct, qty, price: px }
}
