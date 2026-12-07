import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import type { BacktestResult, Metrics } from '@/lib/backtest'
import { Stat, EmptyState } from '@/components/common'
import { Badge } from '@/components/ui/primitives'
import { Table, TBody, TD, TH, THead, TR } from '@/components/ui/table'
import { useChartTheme } from '@/hooks/useChartTheme'
import { cn, fmtCompact, fmtDate, fmtINR, fmtNum, fmtPct, toneClass } from '@/lib/utils'

const pf = (v: number) => (Number.isFinite(v) ? v.toFixed(2) : v === Infinity ? '∞' : '—')

export function BacktestResults({ r, benchmarkName }: { r: BacktestResult; benchmarkName: string }) {
  const th = useChartTheme()
  const m = r.metrics
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-4 xl:grid-cols-6">
        <Stat label="Net total return" value={fmtPct(r.netReturn)} tone={r.netReturn} sub={`Gross ${fmtPct(r.grossReturn)}`} />
        <Stat label="CAGR (net)" value={fmtPct(m.cagr)} tone={m.cagr} />
        <Stat label={`${benchmarkName} return`} value={fmtPct(r.benchmarkReturn)} tone={r.benchmarkReturn} />
        <Stat label="Max drawdown" value={fmtPct(m.maxDrawdown)} tone={m.maxDrawdown} />
        <Stat label="Trades" value={m.trades} />
        <Stat label="Win rate" value={fmtPct(m.winRate, 1, false)} sub="Net of costs" />
        <Stat label="Profit factor" value={pf(m.profitFactor)} />
        <Stat label="Avg winning trade" value={fmtINR(m.avgWin, true)} tone={1} />
        <Stat label="Avg losing trade" value={fmtINR(m.avgLoss, true)} tone={-1} />
        <Stat label="Total costs" value={fmtINR(r.totalCosts, true)} sub="Charges; slippage is in fill prices" />
        <Stat label="Cost drag" value={fmtPct(r.netReturn - r.grossReturn)} tone={r.netReturn - r.grossReturn} />
        <Stat label="Final equity" value={fmtINR(r.equity[r.equity.length - 1]?.strategy ?? 0, true)} />
      </div>

      <div>
        <div className="mb-1 flex flex-wrap gap-4 text-[11px] text-muted-foreground">
          <Key color={th.series[0]} label="Strategy (net)" />
          <Key color={th.series[2]} label="Strategy (gross, no costs)" dashed />
          <Key color={th.series[1]} label={`${benchmarkName} (same capital)`} />
          {r.splitDate && <span>┆ Out-of-sample from {fmtDate(r.splitDate)}</span>}
        </div>
        <div style={{ height: 280 }}>
          <ResponsiveContainer>
            <LineChart data={r.equity} margin={{ top: 6, right: 8, left: 0, bottom: 0 }}>
              <CartesianGrid stroke={th.grid} vertical={false} />
              <XAxis dataKey="date" {...th.axis} minTickGap={50} tickFormatter={(d) => fmtDate(d).slice(3)} />
              <YAxis {...th.axis} width={56} domain={['auto', 'auto']} tickFormatter={fmtCompact} />
              <Tooltip {...th.tooltip} labelFormatter={(d) => fmtDate(String(d))} formatter={(v: number, n: string) => [fmtINR(v, true), n === 'strategy' ? 'Strategy (net)' : n === 'gross' ? 'Strategy (gross)' : benchmarkName]} />
              {r.splitDate && <ReferenceLine x={r.splitDate} stroke={th.text} strokeDasharray="3 3" />}
              <Line dataKey="benchmark" stroke={th.series[1]} strokeWidth={2} dot={false} isAnimationActive={false} />
              <Line dataKey="gross" stroke={th.series[2]} strokeWidth={1.5} strokeDasharray="4 3" dot={false} isAnimationActive={false} />
              <Line dataKey="strategy" stroke={th.series[0]} strokeWidth={2} dot={false} isAnimationActive={false} />
            </LineChart>
          </ResponsiveContainer>
        </div>
      </div>

      {r.splitDate && (
        <div>
          <div className="mb-1 text-[11px] font-medium text-muted-foreground">In-sample vs out-of-sample</div>
          <Table>
            <THead>
              <TR>
                <TH>Period</TH>
                <TH className="text-right">Return</TH>
                <TH className="text-right">CAGR</TH>
                <TH className="text-right">Max DD</TH>
                <TH className="text-right">Trades</TH>
                <TH className="text-right">Win rate</TH>
                <TH className="text-right">Profit factor</TH>
              </TR>
            </THead>
            <TBody>
              <SplitRow label="In-sample" m={r.inSample} />
              <SplitRow label="Out-of-sample" m={r.outSample} />
            </TBody>
          </Table>
          <p className="mt-1 text-[10.5px] text-muted-foreground">If out-of-sample results are much weaker, parameters may be fitted to noise in the in-sample period.</p>
        </div>
      )}

      <div>
        <div className="mb-1 text-[11px] font-medium text-muted-foreground">Trades ({r.trades.length})</div>
        {r.trades.length === 0 ? (
          <EmptyState title="No trades were triggered" description="Loosen the entry rule or extend the date range." className="py-4" />
        ) : (
          <div className="max-h-[320px] overflow-y-auto">
            <Table>
              <THead>
                <TR>
                  <TH>Stock</TH>
                  <TH>Entry</TH>
                  <TH>Exit</TH>
                  <TH className="text-right">Qty</TH>
                  <TH className="text-right">Entry px</TH>
                  <TH className="text-right">Exit px</TH>
                  <TH className="text-right">Costs</TH>
                  <TH className="text-right">Net</TH>
                  <TH>Reason</TH>
                </TR>
              </THead>
              <TBody>
                {[...r.trades].reverse().map((t, i) => (
                  <TR key={i}>
                    <TD className="font-medium">{t.symbol} {t.oos && <Badge tone="primary">OOS</Badge>}</TD>
                    <TD className="text-muted-foreground">{t.entryDate}</TD>
                    <TD className="text-muted-foreground">{t.exitDate}</TD>
                    <TD className="num text-right">{t.qty}</TD>
                    <TD className="num text-right">{fmtNum(t.entry)}</TD>
                    <TD className="num text-right">{fmtNum(t.exit)}</TD>
                    <TD className="num text-right">{fmtINR(t.costs)}</TD>
                    <TD className={cn('num text-right', toneClass(t.net))}>{fmtINR(t.net)}</TD>
                    <TD className="text-muted-foreground">{t.reason}</TD>
                  </TR>
                ))}
              </TBody>
            </Table>
          </div>
        )}
      </div>
    </div>
  )
}

function SplitRow({ label, m }: { label: string; m: Metrics }) {
  return (
    <TR>
      <TD>{label}</TD>
      <TD className={cn('num text-right', toneClass(m.totalReturn))}>{fmtPct(m.totalReturn)}</TD>
      <TD className={cn('num text-right', toneClass(m.cagr))}>{fmtPct(m.cagr)}</TD>
      <TD className="num text-right">{fmtPct(m.maxDrawdown)}</TD>
      <TD className="num text-right">{m.trades}</TD>
      <TD className="num text-right">{fmtPct(m.winRate, 1, false)}</TD>
      <TD className="num text-right">{pf(m.profitFactor)}</TD>
    </TR>
  )
}

function Key({ color, label, dashed }: { color: string; label: string; dashed?: boolean }) {
  return (
    <span className="inline-flex items-center gap-1.5">
      <svg width="14" height="6" aria-hidden><line x1="0" y1="3" x2="14" y2="3" stroke={color} strokeWidth="2" strokeDasharray={dashed ? '4 2' : undefined} /></svg>
      {label}
    </span>
  )
}
