import { useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { CandlestickChart, FlaskConical } from 'lucide-react'
import { Badge, Card, CardBody, CardHeader, Field, Input, Segmented, Select } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { Table, TBody, TD, TH, THead, TR } from '@/components/ui/table'
import { Change, DataSourceBadge, EmptyState, Notice, PageHeader } from '@/components/common'
import { STRATEGIES, defaultParams, getStrategy, scan, validateParams, type ScanResult, type SignalState, type StrategyFamily } from '@/lib/strategies'
import { getDaily, getQuote } from '@/data/provider'
import { STOCKS } from '@/data/stocks'
import { useAppStore } from '@/store/useAppStore'
import { useMarketVersion } from '@/hooks/useLiveUpdates'
import { cn, fmtDate, fmtNum } from '@/lib/utils'

const FAMILIES: StrategyFamily[] = ['Trend following', 'Breakout', 'Mean reversion', 'Momentum', 'Volume']
const ORDER: Record<SignalState, number> = { BUY: 0, SELL: 1, HOLD: 2, NONE: 3 }

function StateBadge({ r }: { r: ScanResult }) {
  if (r.state === 'BUY') return <Badge tone="up">Buy signal today</Badge>
  if (r.state === 'SELL') return <Badge tone="down">Exit signal today</Badge>
  if (r.state === 'HOLD') return <Badge tone="primary">In trade · {r.heldFor}d</Badge>
  return <Badge tone="muted">No position</Badge>
}

const CELL: Record<SignalState, { label: string; cls: string }> = {
  BUY: { label: 'BUY', cls: 'bg-up/20 text-up font-semibold' },
  SELL: { label: 'EXIT', cls: 'bg-down/20 text-down font-semibold' },
  HOLD: { label: 'hold', cls: 'bg-primary/10 text-primary' },
  NONE: { label: '·', cls: 'text-muted-foreground' },
}

export default function Strategies() {
  const navigate = useNavigate()
  const selectSymbol = useAppStore((s) => s.selectSymbol)
  const mv = useMarketVersion()
  const [id, setId] = useState('supertrend')
  const [params, setParams] = useState<Record<string, number>>(defaultParams('supertrend'))
  const [filter, setFilter] = useState<'all' | 'signals' | 'in-trade'>('all')
  const strat = getStrategy(id)
  const errors = validateParams(id, params)

  const rows = useMemo(() => {
    if (errors.length) return []
    return STOCKS.map((s) => ({ meta: s, q: getQuote(s.symbol), r: scan(id, getDaily(s.symbol), params) }))
      .sort((a, b) => ORDER[a.r.state] - ORDER[b.r.state] || a.meta.symbol.localeCompare(b.meta.symbol))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, params, mv, errors.length])

  const shown = rows.filter((x) => (filter === 'signals' ? x.r.state === 'BUY' || x.r.state === 'SELL' : filter === 'in-trade' ? x.r.state === 'HOLD' || x.r.state === 'BUY' : true))

  // Every strategy (default parameters) × every stock
  const matrix = useMemo(
    () => STRATEGIES.filter((s) => s.id !== 'buy-hold').map((s) => ({ s, cells: STOCKS.map((st) => scan(s.id, getDaily(st.symbol), defaultParams(s.id)).state) })),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [mv],
  )

  const choose = (next: string) => {
    setId(next)
    setParams(defaultParams(next))
  }
  const trade = (symbol: string) => {
    selectSymbol(symbol)
    navigate('/trade')
  }
  const backtest = (symbol: string) => navigate(`/backtest?strategy=${id}&symbol=${symbol}&params=${encodeURIComponent(JSON.stringify(params))}`)
  const counts = rows.reduce((a, x) => ({ ...a, [x.r.state]: (a[x.r.state] ?? 0) + 1 }), {} as Partial<Record<SignalState, number>>)

  return (
    <div className="space-y-3">
      <PageHeader
        title="Strategy Scanner"
        description="Today's signal from each trading strategy for every stock, on the latest prices. Signals use the session close; nothing is traded automatically."
        badges={<DataSourceBadge showAsOf />}
      />
      <Notice tone="info">A signal is the output of a fixed rule, not a recommendation. Backtest a strategy on a stock before relying on it, and confirm every order yourself.</Notice>

      <div className="grid gap-3 xl:grid-cols-[minmax(0,360px)_minmax(0,1fr)]">
        <Card className="h-fit">
          <CardHeader title="Strategy" subtitle={`${STRATEGIES.length - 1} strategies in ${FAMILIES.length} families`} />
          <CardBody className="space-y-3">
            <Field label="Strategy">
              <Select value={id} onChange={(e) => choose(e.target.value)}>
                {FAMILIES.map((f) => (
                  <optgroup key={f} label={f}>
                    {STRATEGIES.filter((s) => s.family === f).map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
                  </optgroup>
                ))}
              </Select>
            </Field>
            <div className="space-y-0.5 rounded-md bg-muted/40 p-2 text-[11.5px]">
              <div><span className="text-muted-foreground">Family:</span> {strat.family}</div>
              <div><span className="text-muted-foreground">Entry:</span> {strat.entry}</div>
              <div><span className="text-muted-foreground">Exit:</span> {strat.exit}</div>
              <div><span className="text-muted-foreground">Designed for:</span> {strat.bestIn}</div>
            </div>
            {strat.params.length > 0 && (
              <div className="grid grid-cols-2 gap-2">
                {strat.params.map((q) => (
                  <Field key={q.key} label={q.label}>
                    <Input type="number" min={q.min} max={q.max} step={q.step ?? 1} value={params[q.key] ?? q.default} onChange={(e) => setParams({ ...params, [q.key]: Number(e.target.value) })} />
                  </Field>
                ))}
              </div>
            )}
            {errors.length > 0 && <p role="alert" className="text-[11.5px] text-down">{errors.join(' · ')}</p>}
            <div className="flex flex-wrap gap-1.5 text-[11px]">
              <Badge tone="up">{counts.BUY ?? 0} buy</Badge>
              <Badge tone="down">{counts.SELL ?? 0} exit</Badge>
              <Badge tone="primary">{counts.HOLD ?? 0} in trade</Badge>
              <Badge tone="muted">{counts.NONE ?? 0} flat</Badge>
            </div>
          </CardBody>
        </Card>

        <Card>
          <CardHeader
            title={`${strat.label} · ${shown.length} stock${shown.length === 1 ? '' : 's'}`}
            subtitle="Signal states use the latest session; “in trade” means the rule entered and has not exited yet"
            actions={<Segmented size="xs" value={filter} onChange={setFilter} options={[{ value: 'all', label: 'All' }, { value: 'signals', label: 'Signals today' }, { value: 'in-trade', label: 'In trade' }]} />}
          />
          {shown.length === 0 ? (
            <EmptyState title={errors.length ? 'Fix the parameters' : 'Nothing matches this filter'} description={errors.length ? errors.join(' · ') : 'Try “All”.'} />
          ) : (
            <div className="overflow-x-auto">
              <Table>
                <THead>
                  <TR>
                    <TH>Stock</TH>
                    <TH className="text-right">Last</TH>
                    <TH className="text-right">Day</TH>
                    <TH>Signal</TH>
                    <TH>Last entry</TH>
                    <TH>Last exit</TH>
                    <TH className="text-right">Actions</TH>
                  </TR>
                </THead>
                <TBody>
                  {shown.map(({ meta, q, r }) => (
                    <TR key={meta.symbol}>
                      <TD>
                        <div className="font-medium">{meta.symbol}</div>
                        <div className="max-w-[180px] truncate text-[10.5px] text-muted-foreground">{meta.sector}</div>
                      </TD>
                      <TD className="num text-right">{fmtNum(q.last)}</TD>
                      <TD className="text-right"><Change pct={q.changePct} showAbs={false} /></TD>
                      <TD><StateBadge r={r} /></TD>
                      <TD className="text-[11.5px] text-muted-foreground">{r.lastEntry ? fmtDate(r.lastEntry) : '—'}</TD>
                      <TD className="text-[11.5px] text-muted-foreground">{r.lastExit ? fmtDate(r.lastExit) : '—'}</TD>
                      <TD className="text-right">
                        <div className="flex justify-end gap-1">
                          <Button size="xs" variant="ghost" onClick={() => backtest(meta.symbol)} title="Backtest this strategy on this stock"><FlaskConical /> Backtest</Button>
                          <Button size="xs" variant="outline" onClick={() => trade(meta.symbol)} title="Open the paper-trading screen"><CandlestickChart /> Trade</Button>
                        </div>
                      </TD>
                    </TR>
                  ))}
                </TBody>
              </Table>
            </div>
          )}
        </Card>
      </div>

      <Card>
        <CardHeader title="Signal matrix" subtitle="Every strategy (default parameters) × every stock, latest session · click a row to load that strategy above" />
        <div className="overflow-x-auto">
          <Table>
            <THead>
              <TR>
                <TH className="sticky left-0 bg-panel">Strategy</TH>
                {STOCKS.map((s) => <TH key={s.symbol} className="text-center text-[10px]">{s.symbol}</TH>)}
              </TR>
            </THead>
            <TBody>
              {matrix.map(({ s, cells }) => (
                <TR key={s.id} className="cursor-pointer" onClick={() => choose(s.id)}>
                  <TD className={cn('sticky left-0 bg-panel text-[11.5px]', s.id === id && 'font-semibold text-primary')}>
                    {s.label}
                    <div className="text-[10px] text-muted-foreground">{s.family}</div>
                  </TD>
                  {cells.map((st, k) => (
                    <TD key={STOCKS[k].symbol} className="p-0.5 text-center">
                      <span className={cn('inline-block min-w-[38px] rounded px-1 py-0.5 text-[10px]', CELL[st].cls)}>{CELL[st].label}</span>
                    </TD>
                  ))}
                </TR>
              ))}
            </TBody>
          </Table>
        </div>
      </Card>
    </div>
  )
}
