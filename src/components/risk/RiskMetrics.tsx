import { useMemo, useState } from 'react'
import { AlertTriangle, Info } from 'lucide-react'
import type { RiskThresholds } from '@/types'
import type { HoldingView, EquityPoint } from '@/lib/portfolio'
import { betaVs, correlationMatrix, portfolioVol, stopExposure, riskWarnings } from '@/lib/risk'
import { maxDrawdown } from '@/lib/indicators'
import { Field, Input } from '@/components/ui/primitives'
import { Stat, EmptyState } from '@/components/common'
import { Table, TBody, TD, TH, THead, TR } from '@/components/ui/table'
import { useChartTheme } from '@/hooks/useChartTheme'
import { cn, fmtINR, fmtNum, fmtPct, toneClass } from '@/lib/utils'
import type { Order } from '@/types'
import { computeCharges } from '@/lib/charges'
import { useAppStore } from '@/store/useAppStore'
import { marketInfo } from '@/lib/market'

export function useRisk(holdings: HoldingView[], orders: Order[], equity: number, curve: EquityPoint[], t: RiskThresholds) {
  return useMemo(() => {
    const stops = stopExposure(holdings, orders)
    const betas = new Map(holdings.map((h) => [h.symbol, betaVs(h.symbol)]))
    const invested = holdings.reduce((a, h) => a + h.marketValue, 0)
    const portBeta = invested ? holdings.reduce((a, h) => a + (h.marketValue / invested) * (betas.get(h.symbol) ?? 1), 0) : 0
    const bySector = new Map<string, number>()
    holdings.forEach((h) => bySector.set(h.sector, (bySector.get(h.sector) ?? 0) + h.marketValue))
    return {
      stops,
      betas,
      portBeta,
      vol: portfolioVol(holdings),
      mdd: maxDrawdown(curve.map((p) => p.value)),
      sectors: [...bySector.entries()].sort((a, b) => b[1] - a[1]),
      warnings: riskWarnings(holdings, equity, curve, t, stops),
      invested,
      stopLossTotal: stops.reduce((a, s) => a + Math.min(0, s.lossAtStop ?? 0), 0),
    }
  }, [holdings, orders, equity, curve, t])
}

export function ConcentrationBars({ rows, equity, limit }: { rows: [string, number][]; equity: number; limit: number }) {
  return (
    <div className="space-y-1.5">
      {rows.map(([k, v]) => {
        const pct = (v / equity) * 100
        const over = pct > limit
        return (
          <div key={k} title={`${k}: ${pct.toFixed(1)}% of equity`}>
            <div className="flex justify-between text-[11.5px]">
              <span className="inline-flex items-center gap-1">{over && <AlertTriangle className="size-3 text-warn" />}{k}</span>
              <span className={cn('num', over ? 'text-warn' : 'text-muted-foreground')}>{pct.toFixed(1)}%</span>
            </div>
            <div className="relative mt-0.5 h-1.5 rounded bg-muted">
              <div className={cn('h-1.5 rounded', over ? 'bg-warn' : 'bg-primary')} style={{ width: `${Math.min(100, pct)}%` }} />
              <div className="absolute -top-0.5 h-2.5 w-px bg-foreground/60" style={{ left: `${limit}%` }} title={`Limit ${limit}%`} />
            </div>
          </div>
        )
      })}
    </div>
  )
}

function mix(a: string, b: string, t: number) {
  const p = (h: string) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16))
  const [x, y] = [p(a), p(b)]
  return `rgb(${x.map((v, i) => Math.round(v + (y[i] - v) * t)).join(',')})`
}

/** Diverging heatmap: orange (negative) ↔ neutral grey ↔ blue (positive). */
export function CorrelationMatrix({ symbols }: { symbols: string[] }) {
  const th = useChartTheme()
  const m = useMemo(() => correlationMatrix(symbols), [symbols])
  const neutral = th.theme === 'dark' ? '#3a3d45' : '#e4e4e7'
  if (symbols.length < 2) return <EmptyState title="Need at least two holdings" className="py-4" />
  return (
    <div className="overflow-x-auto">
      <table className="text-[10.5px]">
        <thead>
          <tr>
            <th />
            {symbols.map((s) => <th key={s} className="px-0.5 pb-1 font-medium text-muted-foreground [writing-mode:vertical-rl] rotate-180">{s}</th>)}
          </tr>
        </thead>
        <tbody>
          {symbols.map((r, i) => (
            <tr key={r}>
              <th className="pr-1.5 text-right font-medium text-muted-foreground">{r}</th>
              {symbols.map((c, j) => {
                const v = m[i][j]
                const bg = mix(neutral, v >= 0 ? th.series[0] : th.series[1], Math.min(1, Math.abs(v)))
                return (
                  <td key={c} className="p-[1px]">
                    <div className="num flex h-7 w-10 items-center justify-center rounded-sm text-foreground" style={{ background: bg }} title={`${r} vs ${c}: ${v.toFixed(2)}`}>
                      {v.toFixed(2)}
                    </div>
                  </td>
                )
              })}
            </tr>
          ))}
        </tbody>
      </table>
      <p className="mt-1 text-[10.5px] text-muted-foreground">Correlation of daily returns, last 120 sessions. Blue = moved together, orange = moved opposite.</p>
    </div>
  )
}

export function PositionSizer({ equity, maxRiskPct }: { equity: number; maxRiskPct: number }) {
  const cfg = useAppStore((s) => s.chargeConfig)
  const [entry, setEntry] = useState(1000)
  const [stop, setStop] = useState(950)
  const [riskPct, setRiskPct] = useState(Math.min(1, maxRiskPct))
  const perShare = entry - stop
  const budget = (equity * riskPct) / 100
  const qty = perShare > 0 ? Math.floor(budget / perShare) : 0
  const charges = computeCharges(cfg, { side: 'BUY', product: 'CNC', qty, price: entry }).total + computeCharges(cfg, { side: 'SELL', product: 'CNC', qty, price: stop }).total
  return (
    <div className="space-y-2">
      <div className="grid grid-cols-3 gap-2">
        <Field label="Entry"><Input type="number" step="0.05" value={entry} onChange={(e) => setEntry(Number(e.target.value))} /></Field>
        <Field label="Stop-loss"><Input type="number" step="0.05" value={stop} onChange={(e) => setStop(Number(e.target.value))} /></Field>
        <Field label="Risk % of equity"><Input type="number" step="0.25" value={riskPct} onChange={(e) => setRiskPct(Number(e.target.value))} /></Field>
      </div>
      {perShare <= 0 ? (
        <p className="text-[11px] text-down">Stop must be below entry for a long position.</p>
      ) : (
        <div className="grid grid-cols-2 gap-3 rounded-md bg-muted/40 p-2 sm:grid-cols-4">
          <Stat label="Risk budget" value={fmtINR(budget, true)} />
          <Stat label="Suggested quantity" value={qty} />
          <Stat label="Position value" value={fmtINR(qty * entry, true)} sub={`${((qty * entry * 100) / equity).toFixed(1)}% of equity`} />
          <Stat label="Loss at stop incl. charges" value={fmtINR(-(qty * perShare + charges), true)} tone={-1} />
        </div>
      )}
      {riskPct > maxRiskPct && <p className="text-[11px] text-warn">Above your configured {maxRiskPct}% risk-per-trade threshold.</p>}
    </div>
  )
}

export function ScenarioTable({ holdings, betas, equity }: { holdings: HoldingView[]; betas: Map<string, number>; equity: number }) {
  const shocks = [-0.05, -0.1, -0.2, -0.3]
  return (
    <Table>
      <THead>
        <TR>
          <TH>{marketInfo().benchmarkName} move</TH>
          {shocks.map((s) => <TH key={s} className="text-right">{fmtPct(s, 0)}</TH>)}
        </TR>
      </THead>
      <TBody>
        {holdings.map((h) => (
          <TR key={h.key}>
            <TD><span className="font-medium">{h.symbol}</span> <span className="text-[10.5px] text-muted-foreground">β {fmtNum(betas.get(h.symbol) ?? NaN)}</span></TD>
            {shocks.map((s) => {
              const d = h.marketValue * s * (betas.get(h.symbol) ?? 1)
              return <TD key={s} className={cn('num text-right', toneClass(d))}>{fmtINR(d, true)}</TD>
            })}
          </TR>
        ))}
        <TR className="font-semibold">
          <TD>Portfolio</TD>
          {shocks.map((s) => {
            const d = holdings.reduce((a, h) => a + h.marketValue * s * (betas.get(h.symbol) ?? 1), 0)
            return <TD key={s} className={cn('num text-right', toneClass(d))}>{fmtINR(d, true)} <span className="text-[10.5px] font-normal">({fmtPct(d / equity, 1)})</span></TD>
          })}
        </TR>
      </TBody>
    </Table>
  )
}

export function WarningList({ items }: { items: { level: 'warn' | 'info'; text: string }[] }) {
  if (!items.length) return <p className="text-[12px] text-up">No thresholds breached.</p>
  return (
    <ul className="space-y-1">
      {items.map((w) => (
        <li key={w.text} className="flex items-start gap-1.5 text-[12px]">
          {w.level === 'warn' ? <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-warn" /> : <Info className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" />}
          <span className={w.level === 'warn' ? '' : 'text-muted-foreground'}>{w.text}</span>
        </li>
      ))}
    </ul>
  )
}
