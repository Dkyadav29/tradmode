import { useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { defaultParams, getStrategy } from '@/lib/strategies'
import { Play } from 'lucide-react'
import { runBacktest, type BacktestConfig, type BacktestResult } from '@/lib/backtest'
import { BacktestConfiguration, validateBacktest } from '@/components/backtest/BacktestConfiguration'
import { BacktestResults } from '@/components/backtest/BacktestResults'
import { Card, CardBody, CardHeader } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { DataSourceBadge, EmptyState, LoadingState, Notice, PageHeader } from '@/components/common'
import { DATASET_END, addDays } from '@/data/calendar'
import { getIndex } from '@/data/stocks'
import { benchmarkSymbol } from '@/data/provider'
import { useAppStore } from '@/store/useAppStore'

function parseParams(raw: string | null): Record<string, number> {
  try {
    const o = raw ? (JSON.parse(raw) as Record<string, unknown>) : {}
    return Object.fromEntries(Object.entries(o).filter(([, v]) => typeof v === 'number' && Number.isFinite(v))) as Record<string, number>
  } catch {
    return {}
  }
}

export default function Backtesting() {
  const selected = useAppStore((s) => s.selectedSymbol)
  const charges = useAppStore((s) => s.chargeConfig)
  const [search] = useSearchParams()
  const initialStrategy = getStrategy(search.get('strategy') ?? 'sma-cross').id
  const [cfg, setCfg] = useState<BacktestConfig>({
    symbols: search.get('symbol') ? [search.get('symbol') as string] : [selected],
    strategy: initialStrategy,
    params: { ...defaultParams(initialStrategy), ...parseParams(search.get('params')) },
    stopPct: 8,
    targetPct: 0,
    sizingPct: 95,
    from: addDays(DATASET_END, -365 * 4),
    to: DATASET_END,
    initialCapital: 500000,
    slippageBps: 5,
    includeCosts: true,
    benchmark: benchmarkSymbol(),
    oosFraction: 0.3,
  })
  const [result, setResult] = useState<{ r: BacktestResult; cfg: BacktestConfig } | null>(null)
  const [running, setRunning] = useState(false)
  const errors = validateBacktest(cfg)

  const run = () => {
    setRunning(true)
    setTimeout(() => {
      setResult({ r: runBacktest(cfg, charges), cfg })
      setRunning(false)
    }, 30)
  }
  const stale = result && JSON.stringify(result.cfg) !== JSON.stringify(cfg)

  return (
    <div className="space-y-3">
      <PageHeader title="Backtesting" description="Test rule-based strategies on exchange history with costs, slippage and an out-of-sample split." badges={<DataSourceBadge />} />
      <div className="grid gap-3 xl:grid-cols-[340px_minmax(0,1fr)]">
        <Card className="h-fit">
          <CardHeader title="Configuration" />
          <CardBody className="space-y-3">
            <BacktestConfiguration cfg={cfg} onChange={setCfg} />
            {errors.length > 0 && <Notice tone="warn">{errors.join(' · ')}</Notice>}
            <Button className="w-full" onClick={run} disabled={errors.length > 0 || running}>
              <Play /> {running ? 'Running…' : 'Run backtest'}
            </Button>
          </CardBody>
        </Card>
        <div className="min-w-0 space-y-3">
          <Notice tone="warn" title="Backtests describe the past only">
            Results use historical exchange data and simplified fills (next-open execution, fixed slippage, no partial fills or circuit limits). Past or simulated performance does not guarantee future returns.
          </Notice>
          <Card>
            <CardHeader title="Results" subtitle={result ? `${result.cfg.symbols.join(', ')} · ${result.cfg.from} → ${result.cfg.to}` : undefined} actions={stale ? <span className="text-[11px] text-warn">Settings changed — run again to update</span> : undefined} />
            <CardBody>
              {running ? <LoadingState label="Simulating" rows={6} /> : result ? <BacktestResults r={result.r} benchmarkName={getIndex(result.cfg.benchmark)?.name ?? result.cfg.benchmark} /> : <EmptyState icon={<Play />} title="No backtest run yet" description="Configure a strategy and press Run backtest." action={<Button size="sm" onClick={run} disabled={errors.length > 0}>Run with defaults</Button>} />}
            </CardBody>
          </Card>
        </div>
      </div>
    </div>
  )
}
