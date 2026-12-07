import type { BacktestConfig } from '@/lib/backtest'
import { STRATEGIES, defaultParams, getStrategy, validateParams, type StrategyFamily } from '@/lib/strategies'
import { STOCKS, INDICES } from '@/data/stocks'
import { DATASET_END, DATASET_START } from '@/data/calendar'
import { Field, Input, Select } from '@/components/ui/primitives'
import { Switch } from '@/components/ui/overlays'
import { cn } from '@/lib/utils'
import { cur } from '@/lib/market'

const FAMILIES: StrategyFamily[] = ['Trend following', 'Breakout', 'Mean reversion', 'Momentum', 'Volume', 'Benchmark']

export function validateBacktest(c: BacktestConfig) {
  const e: string[] = [...validateParams(c.strategy, c.params)]
  if (!c.symbols.length) e.push('Select at least one stock')
  if (c.from >= c.to) e.push('Start date must be before end date')
  if (c.initialCapital < 10000) e.push(`Initial capital must be at least ${cur()}10,000`)
  if (c.sizingPct <= 0 || c.sizingPct > 100) e.push('Position size must be 1–100% of capital')
  return e
}

export function BacktestConfiguration({ cfg, onChange }: { cfg: BacktestConfig; onChange: (c: BacktestConfig) => void }) {
  const set = (p: Partial<BacktestConfig>) => onChange({ ...cfg, ...p })
  const strat = getStrategy(cfg.strategy)
  const n = (v: string) => Number(v) || 0
  const toggleSymbol = (s: string) => set({ symbols: cfg.symbols.includes(s) ? cfg.symbols.filter((x) => x !== s) : [...cfg.symbols, s] })

  return (
    <div className="space-y-3">
      <Field label={`Stock universe (${cfg.symbols.length} selected · capital split equally)`}>
        <div className="flex flex-wrap gap-1">
          {STOCKS.map((s) => (
            <button key={s.symbol} onClick={() => toggleSymbol(s.symbol)} aria-pressed={cfg.symbols.includes(s.symbol)} className={cn('rounded border px-1.5 py-0.5 text-[11px]', cfg.symbols.includes(s.symbol) ? 'border-primary bg-primary/15 text-primary' : 'text-muted-foreground hover:text-foreground')}>
              {s.symbol}
            </button>
          ))}
        </div>
      </Field>
      <Field label="Strategy type">
        <Select value={cfg.strategy} onChange={(e) => set({ strategy: e.target.value, params: defaultParams(e.target.value) })}>
          {FAMILIES.map((f) => (
            <optgroup key={f} label={f}>
              {STRATEGIES.filter((s) => s.family === f).map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
            </optgroup>
          ))}
        </Select>
      </Field>
      <div className="rounded-md bg-muted/40 p-2 text-[11.5px]">
        <div><span className="text-muted-foreground">Entry rule:</span> {strat.entry}</div>
        <div><span className="text-muted-foreground">Exit rule:</span> {strat.exit}, or stop/target</div>
        <div><span className="text-muted-foreground">Designed for:</span> {strat.bestIn}</div>
        <div className="mt-0.5 text-[10.5px] text-muted-foreground">Signals use the close of day t and fill at the open of t+1.</div>
      </div>
      <div className="grid grid-cols-2 gap-2">
        {strat.params.map((q) => (
          <Field key={q.key} label={q.label}>
            <Input type="number" min={q.min} max={q.max} step={q.step ?? 1} value={cfg.params[q.key] ?? q.default} onChange={(e) => set({ params: { ...cfg.params, [q.key]: Number(e.target.value) } })} />
          </Field>
        ))}
        <Field label="Stop-loss %" hint="0 = off"><Input type="number" step={0.5} value={cfg.stopPct} onChange={(e) => set({ stopPct: n(e.target.value) })} /></Field>
        <Field label="Target %" hint="0 = off"><Input type="number" step={0.5} value={cfg.targetPct} onChange={(e) => set({ targetPct: n(e.target.value) })} /></Field>
        <Field label="Position size (% of capital)"><Input type="number" value={cfg.sizingPct} onChange={(e) => set({ sizingPct: n(e.target.value) })} /></Field>
        <Field label={`Initial capital (${cur()})`}><Input type="number" step={10000} value={cfg.initialCapital} onChange={(e) => set({ initialCapital: n(e.target.value) })} /></Field>
        <Field label="From"><Input type="date" min={DATASET_START} max={cfg.to} value={cfg.from} onChange={(e) => set({ from: e.target.value })} /></Field>
        <Field label="To"><Input type="date" min={cfg.from} max={DATASET_END} value={cfg.to} onChange={(e) => set({ to: e.target.value })} /></Field>
        <Field label="Slippage (bps per side)"><Input type="number" step={1} value={cfg.slippageBps} onChange={(e) => set({ slippageBps: n(e.target.value) })} /></Field>
        <Field label="Benchmark">
          <Select value={cfg.benchmark} onChange={(e) => set({ benchmark: e.target.value })}>
            {INDICES.map((i) => <option key={i.symbol} value={i.symbol}>{i.name}</option>)}
          </Select>
        </Field>
        <Field label={`Out-of-sample: last ${Math.round(cfg.oosFraction * 100)}%`} className="col-span-2">
          <input type="range" min={0} max={50} step={5} value={cfg.oosFraction * 100} onChange={(e) => set({ oosFraction: Number(e.target.value) / 100 })} className="w-full accent-[hsl(var(--primary))]" />
        </Field>
      </div>
      <label className="flex items-center gap-2 text-[12px]">
        <Switch checked={cfg.includeCosts} onCheckedChange={(v) => set({ includeCosts: v })} />
        Include brokerage, taxes & slippage (delivery rates from Settings)
      </label>
    </div>
  )
}
