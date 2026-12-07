import { useMemo, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { Card, CardHeader } from '@/components/ui/primitives'
import { Table, TBody, TD, THead, TR, SortTH, useSort, TH } from '@/components/ui/table'
import { Change, DataSourceBadge, PageHeader, Stat } from '@/components/common'
import { ChartToolbar } from '@/components/stock/ChartToolbar'
import { StockChart } from '@/components/stock/StockChart'
import { Segmented } from '@/components/ui/primitives'
import { INDICES, SECTORS, getIndex } from '@/data/stocks'
import { benchmarkSymbol, getCandles, getQuote } from '@/data/provider'
import { screenRows, type ScreenRow } from '@/lib/screener'
import { useAppStore } from '@/store/useAppStore'
import { cn, fmtNum, fmtPct, mean, toneClass } from '@/lib/utils'
import { useMarketVersion } from '@/hooks/useLiveUpdates'

type K = 'symbol' | 'last' | 'ret1d' | 'ret1m' | 'ret1y' | 'sector'

export default function Markets() {
  const [params, setParams] = useSearchParams()
  const index = params.get('index') && getIndex(params.get('index')!) ? params.get('index')! : benchmarkSymbol()
  const timeframe = useAppStore((s) => s.timeframe)
  const interval = useAppStore((s) => s.interval)
  const indicators = useAppStore((s) => s.indicators)
  const selectSymbol = useAppStore((s) => s.selectSymbol)
  const navigate = useNavigate()
  const mv = useMarketVersion()
  const data = useMemo(() => getCandles(index, timeframe, interval), [index, timeframe, interval, mv])
  const rows = screenRows()
  const q = getQuote(index)
  const adv = rows.filter((r) => r.ret1d > 0).length
  const [period, setPeriod] = useState<'ret1d' | 'ret1m' | 'ret1y'>('ret1d')
  const sectors = SECTORS.map((s) => {
    const m = rows.filter((r) => r.sector === s)
    return { sector: s, n: m.length, ret: mean(m.map((r) => r[period])) }
  }).sort((a, b) => b.ret - a.ret)
  const maxAbs = Math.max(...sectors.map((s) => Math.abs(s.ret)), 0.0001)
  const { sorted, sort, toggle } = useSort<ScreenRow, K>(rows, { key: 'ret1d', dir: 'desc' }, { symbol: (r) => r.symbol, last: (r) => r.last, ret1d: (r) => r.ret1d, ret1m: (r) => r.ret1m, ret1y: (r) => r.ret1y, sector: (r) => r.sector })

  return (
    <div className="space-y-3">
      <PageHeader title="Markets" description="Indices, sector performance and market breadth for the TrdoMode universe." badges={<DataSourceBadge showAsOf />} />
      <Card>
        <CardHeader
          title={
            <Segmented value={index} onChange={(v) => setParams({ index: v })} options={INDICES.map((i) => ({ value: i.symbol, label: i.name }))} />
          }
          actions={<ChartToolbar />}
        />
        <div className="flex flex-wrap gap-6 border-b px-3 py-2">
          <Stat label={getIndex(index)?.name} value={fmtNum(q.last)} sub={<Change value={q.change} pct={q.changePct} />} />
          <Stat label="Day range" value={`${fmtNum(q.low)} – ${fmtNum(q.high)}`} />
          <Stat label="52-week range" value={`${fmtNum(q.low52)} – ${fmtNum(q.high52)}`} />
          <Stat label="Breadth (universe)" value={`${adv} ▲ / ${rows.length - adv} ▼`} />
        </div>
        <StockChart candles={data.candles} warmup={data.warmup} intraday={data.intraday} indicators={{ ...indicators, volume: false }} height={340} />
      </Card>

      <div className="grid gap-3 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.6fr)]">
        <Card>
          <CardHeader title="Sector performance" subtitle="Equal-weighted average of universe stocks" actions={<Segmented value={period} onChange={setPeriod} size="xs" options={[{ value: 'ret1d', label: '1D' }, { value: 'ret1m', label: '1M' }, { value: 'ret1y', label: '1Y' }]} />} />
          <div className="space-y-2 p-3">
            {sectors.map((s) => (
              <div key={s.sector} className="grid grid-cols-[110px_1fr_64px] items-center gap-2 text-[12px]" title={`${s.n} stocks`}>
                <span className="truncate">{s.sector}</span>
                <div className="relative h-2">
                  <div className="absolute left-1/2 top-0 h-2 w-px bg-border" />
                  <div className={cn('absolute top-0 h-2 rounded', s.ret >= 0 ? 'left-1/2 bg-up' : 'right-1/2 bg-down')} style={{ width: `${(Math.abs(s.ret) / maxAbs) * 50}%` }} />
                </div>
                <span className={cn('num text-right', toneClass(s.ret))}>{fmtPct(s.ret)}</span>
              </div>
            ))}
          </div>
        </Card>
        <Card>
          <CardHeader title="All stocks" subtitle="Click a row to open in Manual Trading" />
          <Table>
            <THead>
              <TR>
                <SortTH k="symbol" sort={sort} onSort={toggle}>Stock</SortTH>
                <SortTH k="sector" sort={sort} onSort={toggle}>Sector</SortTH>
                <SortTH k="last" sort={sort} onSort={toggle} className="text-right">LTP</SortTH>
                <SortTH k="ret1d" sort={sort} onSort={toggle} className="text-right">1D</SortTH>
                <SortTH k="ret1m" sort={sort} onSort={toggle} className="text-right">1M</SortTH>
                <SortTH k="ret1y" sort={sort} onSort={toggle} className="text-right">1Y</SortTH>
                <TH>Status</TH>
              </TR>
            </THead>
            <TBody>
              {sorted.map((r) => (
                <TR key={r.symbol} className="cursor-pointer" onClick={() => { selectSymbol(r.symbol); navigate('/trade') }}>
                  <TD className="font-medium">{r.symbol}</TD>
                  <TD className="text-muted-foreground">{r.sector}</TD>
                  <TD className="num text-right">{fmtNum(r.last)}</TD>
                  <TD className={cn('num text-right', toneClass(r.ret1d))}>{fmtPct(r.ret1d)}</TD>
                  <TD className={cn('num text-right', toneClass(r.ret1m))}>{fmtPct(r.ret1m)}</TD>
                  <TD className={cn('num text-right', toneClass(r.ret1y))}>{fmtPct(r.ret1y)}</TD>
                  <TD className="text-[11px] text-up">{getQuote(r.symbol).status === 'ACTIVE' ? 'Active' : getQuote(r.symbol).status}</TD>
                </TR>
              ))}
            </TBody>
          </Table>
        </Card>
      </div>
    </div>
  )
}
