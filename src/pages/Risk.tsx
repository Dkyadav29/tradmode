import { useState } from 'react'
import type { RiskThresholds } from '@/types'
import { Card, CardBody, CardHeader, Field, Input } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { Table, TBody, TD, TH, THead, TR } from '@/components/ui/table'
import { EmptyState, Notice, PageHeader, PaperBadge, Stat } from '@/components/common'
import { ConcentrationBars, CorrelationMatrix, PositionSizer, ScenarioTable, WarningList, useRisk } from '@/components/risk/RiskMetrics'
import { usePortfolio } from '@/hooks/usePortfolio'
import { useAppStore } from '@/store/useAppStore'
import { cn, fmtINR, fmtNum, fmtPct, toneClass } from '@/lib/utils'
import { marketInfo } from '@/lib/market'

export default function Risk() {
  const pf = usePortfolio()
  const t = useAppStore((s) => s.risk)
  const setRisk = useAppStore((s) => s.setRisk)
  const [draft, setDraft] = useState<RiskThresholds>(t)
  const [saveError, setSaveError] = useState<string | null>(null)
  const save = async () => {
    setSaveError(null)
    try {
      await setRisk(draft)
    } catch (e) {
      setSaveError(e instanceof Error ? e.message : String(e))
    }
  }
  const r = useRisk(pf.holdings, pf.orders, pf.equity, pf.curve, t)
  const top = pf.holdings[0]
  const dirty = JSON.stringify(draft) !== JSON.stringify(t)

  return (
    <div className="space-y-3">
      <PageHeader title="Risk Analysis" description="Concentration, volatility, drawdown and stop-loss exposure of the simulated portfolio." badges={<PaperBadge />} />
      <Card className="grid grid-cols-2 gap-x-4 gap-y-3 p-3 sm:grid-cols-4 xl:grid-cols-7">
        <Stat label="Equity" value={fmtINR(pf.equity, true)} />
        <Stat label="Gross exposure" value={fmtPct(r.invested / pf.equity, 1, false)} sub={fmtINR(r.invested, true)} />
        <Stat label="Portfolio volatility" value={fmtPct(r.vol, 1, false)} sub="Annualised, trailing 120d" />
        <Stat label={`Weighted beta vs ${marketInfo().benchmarkName}`} value={fmtNum(r.portBeta)} sub="Trailing 120d" />
        <Stat label="Historical max drawdown" value={fmtPct(r.mdd)} tone={r.mdd} sub="Of marked portfolio value" />
        <Stat label="Largest position" value={top ? top.symbol : '—'} sub={top ? fmtPct(top.marketValue / pf.equity, 1, false) : undefined} />
        <Stat label="Loss if all stops hit" value={fmtINR(r.stopLossTotal, true)} tone={r.stopLossTotal} sub={fmtPct(r.stopLossTotal / pf.equity)} />
      </Card>
      <Notice tone="info">These are descriptive statistics of past co-movement in exchange data. Volatility, beta and scenarios are linear approximations, not predictions of future losses.</Notice>

      {pf.holdings.length === 0 ? (
        <Card><EmptyState title="No open holdings to analyse" /></Card>
      ) : (
        <>
          <div className="grid gap-3 lg:grid-cols-3">
            <Card>
              <CardHeader title="Warnings" subtitle="Against your configured thresholds" />
              <CardBody><WarningList items={r.warnings} /></CardBody>
            </Card>
            <Card>
              <CardHeader title="Exposure by stock" subtitle={`Limit ${t.maxPositionPct}% each`} />
              <CardBody><ConcentrationBars rows={pf.holdings.map((h) => [h.symbol, h.marketValue])} equity={pf.equity} limit={t.maxPositionPct} /></CardBody>
            </Card>
            <Card>
              <CardHeader title="Sector concentration" subtitle={`Limit ${t.maxSectorPct}% each`} />
              <CardBody><ConcentrationBars rows={r.sectors} equity={pf.equity} limit={t.maxSectorPct} /></CardBody>
            </Card>
          </div>
          <div className="grid gap-3 xl:grid-cols-2">
            <Card>
              <CardHeader title="Stop-loss exposure & risk per trade" subtitle="Stop from the most recent buy of each holding" />
              <Table>
                <THead>
                  <TR>
                    <TH>Stock</TH>
                    <TH className="text-right">Qty</TH>
                    <TH className="text-right">LTP</TH>
                    <TH className="text-right">Stop</TH>
                    <TH className="text-right">Loss to stop</TH>
                    <TH className="text-right">% equity</TH>
                  </TR>
                </THead>
                <TBody>
                  {r.stops.map((s, i) => {
                    const pct = s.lossAtStop !== null ? -s.lossAtStop / pf.equity * 100 : null
                    return (
                      <TR key={`${s.symbol}${i}`}>
                        <TD className="font-medium">{s.symbol}</TD>
                        <TD className="num text-right">{s.qty}</TD>
                        <TD className="num text-right">{fmtNum(s.ltp)}</TD>
                        <TD className="num text-right">{s.stop !== null ? <>{fmtNum(s.stop)}{s.breached && <span className="ml-1 text-[10px] text-warn">breached</span>}</> : <span className="text-warn">none</span>}</TD>
                        <TD className={cn('num text-right', s.lossAtStop !== null && toneClass(s.lossAtStop))}>{s.lossAtStop !== null ? fmtINR(s.lossAtStop, true) : '—'}</TD>
                        <TD className={cn('num text-right', pct !== null && pct > t.maxRiskPerTradePct && 'text-warn')}>{pct !== null ? `${pct.toFixed(2)}%` : '—'}</TD>
                      </TR>
                    )
                  })}
                </TBody>
              </Table>
              <p className="px-3 pb-2 text-[10.5px] text-muted-foreground">A breached stop (last price at or below it) is counted as zero further loss and flagged. Gaps can fill beyond the stop.</p>
            </Card>
            <Card>
              <CardHeader title="Scenario analysis: market declines" subtitle="Estimated change = value × shock × trailing beta" />
              <ScenarioTable holdings={pf.holdings} betas={r.betas} equity={pf.equity} />
            </Card>
          </div>
          <div className="grid gap-3 xl:grid-cols-2">
            <Card>
              <CardHeader title="Correlation between holdings" />
              <CardBody><CorrelationMatrix symbols={Array.from(new Set(pf.holdings.map((h) => h.symbol)))} /></CardBody>
            </Card>
            <div className="space-y-3">
              <Card>
                <CardHeader title="Position sizing calculator" subtitle="Quantity so that a stop-out risks a fixed share of equity" />
                <CardBody><PositionSizer equity={pf.equity} maxRiskPct={t.maxRiskPerTradePct} /></CardBody>
              </Card>
              <Card>
                <CardHeader title="Risk thresholds" subtitle={saveError ?? undefined} actions={<Button size="xs" disabled={!dirty} onClick={() => void save()}>Save</Button>} />
                <CardBody className="grid grid-cols-2 gap-2">
                  {([
                    ['maxPositionPct', 'Max single position %'],
                    ['maxSectorPct', 'Max sector %'],
                    ['maxRiskPerTradePct', 'Max risk per trade %'],
                    ['maxPortfolioDrawdownPct', 'Max drawdown %'],
                  ] as [keyof RiskThresholds, string][]).map(([k, label]) => (
                    <Field key={k} label={label}>
                      <Input type="number" min={0} step={0.5} value={draft[k]} onChange={(e) => setDraft({ ...draft, [k]: Math.max(0, Number(e.target.value)) })} />
                    </Field>
                  ))}
                </CardBody>
              </Card>
            </div>
          </div>
        </>
      )}
    </div>
  )
}
