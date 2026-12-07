import { useEffect } from 'react'
import { RotateCcw } from 'lucide-react'
import type { AnalysisParams, Lookback } from '@/lib/analysis'
import { STOCKS, INDICES } from '@/data/stocks'
import { DATASET_END, DATASET_START } from '@/data/calendar'
import { benchmarkSymbol, intradaySessions, priceAt } from '@/data/provider'
import { Button } from '@/components/ui/button'
import { Field, Input, Segmented, Select } from '@/components/ui/primitives'
import { fmtINR } from '@/lib/utils'
import { cur, marketInfo } from '@/lib/market'

export type AnalysisForm = Omit<AnalysisParams, 'anchorTime'> & { anchorTime: string; sizing: 'qty' | 'amount'; amount: number }

export const defaultAnalysisForm = (symbol: string): AnalysisForm => ({
  symbol,
  anchorDate: DATASET_END,
  anchorTime: '',
  entryPrice: priceAt(symbol, DATASET_END).price,
  qty: 10,
  amount: 100000,
  sizing: 'qty',
  holding: 20,
  lookback: 'MAX',
  benchmark: benchmarkSymbol(),
  exit: { mode: 'hold', targetPct: 8, stopPct: 5 },
  topN: 12,
  minSimilarity: 35,
})

export function validateAnalysisForm(f: AnalysisForm): Record<string, string> {
  const e: Record<string, string> = {}
  if (!f.anchorDate || f.anchorDate < DATASET_START || f.anchorDate > DATASET_END) e.anchorDate = `Choose a date between ${DATASET_START} and ${DATASET_END}`
  if (!(f.entryPrice > 0)) e.entryPrice = 'Enter a positive price'
  if (f.sizing === 'qty' && !(Number.isInteger(f.qty) && f.qty > 0)) e.qty = 'Whole shares, at least 1'
  if (f.sizing === 'amount' && !(f.amount >= f.entryPrice)) e.amount = 'Amount must cover at least one share'
  if (f.exit.mode === 'date' && (!f.exit.sellDate || f.exit.sellDate <= f.anchorDate)) e.sellDate = 'Sell date must be after the buy date'
  if (f.exit.mode === 'target-stop' && !(f.exit.targetPct || f.exit.stopPct)) e.exit = 'Set a target or a stop'
  return e
}

const HOLDINGS = [5, 10, 20, 60]
const LOOKBACKS: Lookback[] = ['1M', '3M', '6M', '1Y', '5Y', 'MAX']

export function AnalysisInputs({ form, onChange, errors }: { form: AnalysisForm; onChange: (f: AnalysisForm) => void; errors: Record<string, string> }) {
  const set = (patch: Partial<AnalysisForm>) => onChange({ ...form, ...patch })
  const intraday = intradaySessions()
  const ref = priceAt(form.symbol, form.anchorDate, form.anchorTime || undefined)

  // Keep the entry price in step with symbol/date/time unless the user edits it afterwards.
  useEffect(() => {
    if (Number.isFinite(ref.price)) onChange({ ...form, entryPrice: ref.price })
  }, [form.symbol, form.anchorDate, form.anchorTime])

  const shares = form.sizing === 'qty' ? form.qty : Math.floor(form.amount / form.entryPrice)

  return (
    <div className="space-y-2.5">
      <Field label="Stock">
        <Select value={form.symbol} onChange={(e) => set({ symbol: e.target.value })}>
          {STOCKS.map((s) => (
            <option key={s.symbol} value={s.symbol}>{s.symbol} — {s.name}</option>
          ))}
        </Select>
      </Field>
      <div className="grid grid-cols-[1fr_96px] gap-2">
        <Field label="Proposed buy date" error={errors.anchorDate}>
          <Input type="date" min={DATASET_START} max={DATASET_END} value={form.anchorDate} onChange={(e) => set({ anchorDate: e.target.value })} />
        </Field>
        <Field label={`Time (${marketInfo().tzLabel})`} hint={intraday.includes(form.anchorDate) ? '' : 'close'}>
          <Input type="time" min="09:15" max="15:29" value={form.anchorTime} disabled={!intraday.includes(form.anchorDate)} title={intraday.includes(form.anchorDate) ? 'Intraday time' : 'Intraday bars only exist for the last 5 sessions'} onChange={(e) => set({ anchorTime: e.target.value })} />
        </Field>
      </div>
      <Field label="Proposed buy price" hint={<span title={ref.basis}>ref {Number.isFinite(ref.price) ? ref.price.toFixed(2) : '—'}</span>} error={errors.entryPrice}>
        <Input type="number" step="0.05" value={form.entryPrice || ''} onChange={(e) => set({ entryPrice: Number(e.target.value) })} />
      </Field>
      <div>
        <div className="mb-1 flex items-center justify-between">
          <Segmented value={form.sizing} size="xs" onChange={(sizing) => set({ sizing })} options={[{ value: 'qty', label: 'Quantity' }, { value: 'amount', label: `Amount (${cur()})` }]} />
          <span className="text-[11px] text-muted-foreground">≈ {shares} sh · {fmtINR(shares * form.entryPrice, true)}</span>
        </div>
        {form.sizing === 'qty' ? (
          <Input type="number" min={1} value={form.qty || ''} onChange={(e) => set({ qty: Math.floor(Number(e.target.value)) })} aria-label="Quantity" />
        ) : (
          <Input type="number" min={0} step={1000} value={form.amount || ''} onChange={(e) => set({ amount: Number(e.target.value) })} aria-label="Investment amount" />
        )}
        {(errors.qty || errors.amount) && <p className="mt-1 text-[11px] text-down">{errors.qty || errors.amount}</p>}
      </div>
      <Field label="Holding period (sessions)">
        <Segmented value={String(form.holding)} onChange={(v) => set({ holding: Number(v) })} options={HOLDINGS.map((h) => ({ value: String(h), label: `${h}d` }))} disabled={form.exit.mode === 'date'} className="w-full justify-between" />
      </Field>
      <Field label="Historical comparison period">
        <Segmented value={form.lookback} onChange={(lookback) => set({ lookback })} options={LOOKBACKS.map((l) => ({ value: l, label: l === 'MAX' ? 'All' : l }))} className="w-full justify-between" />
      </Field>
      <Field label="Benchmark index">
        <Select value={form.benchmark} onChange={(e) => set({ benchmark: e.target.value })}>
          {INDICES.map((i) => (
            <option key={i.symbol} value={i.symbol}>{i.name}</option>
          ))}
        </Select>
      </Field>
      <Field label="Exit condition (optional)" error={errors.exit}>
        <Segmented
          value={form.exit.mode}
          onChange={(mode) => set({ exit: { ...form.exit, mode } })}
          options={[{ value: 'hold', label: 'Hold period' }, { value: 'date', label: 'Sell date' }, { value: 'target-stop', label: 'Target/Stop' }]}
          className="w-full justify-between"
        />
      </Field>
      {form.exit.mode === 'date' && (
        <Field label="Sell date" error={errors.sellDate} hint="converted to sessions">
          <Input type="date" min={form.anchorDate} value={form.exit.sellDate ?? ''} onChange={(e) => set({ exit: { ...form.exit, sellDate: e.target.value } })} />
        </Field>
      )}
      {form.exit.mode === 'target-stop' && (
        <div className="grid grid-cols-2 gap-2">
          <Field label="Target %">
            <Input type="number" min={0} step={0.5} value={form.exit.targetPct ?? ''} onChange={(e) => set({ exit: { ...form.exit, targetPct: Number(e.target.value) || undefined } })} />
          </Field>
          <Field label="Stop %">
            <Input type="number" min={0} step={0.5} value={form.exit.stopPct ?? ''} onChange={(e) => set({ exit: { ...form.exit, stopPct: Number(e.target.value) || undefined } })} />
          </Field>
        </div>
      )}
      <details className="rounded-md border px-2 py-1.5 text-[12px]">
        <summary className="cursor-pointer text-[11px] font-medium text-muted-foreground">Matching settings</summary>
        <div className="mt-2 grid grid-cols-2 gap-2">
          <Field label="Max matches">
            <Input type="number" min={5} max={25} value={form.topN} onChange={(e) => set({ topN: Math.min(25, Math.max(5, Number(e.target.value) || 12)) })} />
          </Field>
          <Field label="Min similarity">
            <Input type="number" min={0} max={95} value={form.minSimilarity} onChange={(e) => set({ minSimilarity: Math.min(95, Math.max(0, Number(e.target.value) || 0)) })} />
          </Field>
        </div>
      </details>
      <Button variant="ghost" size="sm" className="w-full" onClick={() => onChange(defaultAnalysisForm(form.symbol))}>
        <RotateCcw /> Reset inputs
      </Button>
    </div>
  )
}

export function toParams(f: AnalysisForm): AnalysisParams {
  const qty = f.sizing === 'qty' ? f.qty : Math.max(1, Math.floor(f.amount / f.entryPrice))
  return { ...f, qty, anchorTime: f.anchorTime || undefined }
}
