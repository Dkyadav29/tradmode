import { useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { BrainCircuit, CandlestickChart, RotateCcw } from 'lucide-react'
import { Card, CardBody, CardHeader, Field, Input, Select } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { Switch } from '@/components/ui/overlays'
import { Table, TBody, TD, THead, TR, SortTH, useSort, TH } from '@/components/ui/table'
import { DataSourceBadge, EmptyState, PageHeader } from '@/components/common'
import { SECTORS } from '@/data/stocks'
import { screenRows, type ScreenRow } from '@/lib/screener'
import { useAppStore } from '@/store/useAppStore'
import { cn, fmtCompact, fmtNum, fmtPct, toneClass } from '@/lib/utils'
import { useMarketVersion } from '@/hooks/useLiveUpdates'
import { cur } from '@/lib/market'

interface Filters {
  q: string
  sector: string
  minPrice: string
  maxPrice: string
  rsiMin: string
  rsiMax: string
  aboveSma50: boolean
  volumeSurge: boolean
  near52High: boolean
}
const EMPTY: Filters = { q: '', sector: 'All', minPrice: '', maxPrice: '', rsiMin: '', rsiMax: '', aboveSma50: false, volumeSurge: false, near52High: false }

const PRESETS: { label: string; f: Partial<Filters> }[] = [
  { label: 'Momentum', f: { aboveSma50: true, rsiMin: '55' } },
  { label: 'Oversold', f: { rsiMax: '35' } },
  { label: 'Near 52W high', f: { near52High: true } },
  { label: 'Volume surge', f: { volumeSurge: true } },
]

type K = 'symbol' | 'last' | 'ret1d' | 'ret1m' | 'ret1y' | 'rsi' | 'distSma50' | 'volRatio' | 'vol20' | 'fromHigh52' | 'marketCapCr'

export default function Screener() {
  const [f, setF] = useState<Filters>(EMPTY)
  const selectSymbol = useAppStore((s) => s.selectSymbol)
  const navigate = useNavigate()
  const set = (p: Partial<Filters>) => setF((x) => ({ ...x, ...p }))
  const num = (s: string) => (s === '' ? null : Number(s))

  const mv = useMarketVersion()
  const rows = useMemo(
    () =>
      screenRows().filter((r) => {
        const t = f.q.trim().toLowerCase()
        if (t && !r.symbol.toLowerCase().includes(t) && !r.name.toLowerCase().includes(t)) return false
        if (f.sector !== 'All' && r.sector !== f.sector) return false
        const mn = num(f.minPrice), mx = num(f.maxPrice), rmn = num(f.rsiMin), rmx = num(f.rsiMax)
        if (mn !== null && r.last < mn) return false
        if (mx !== null && r.last > mx) return false
        if (rmn !== null && r.rsi < rmn) return false
        if (rmx !== null && r.rsi > rmx) return false
        if (f.aboveSma50 && r.distSma50 <= 0) return false
        if (f.volumeSurge && r.volRatio < 1.3) return false
        if (f.near52High && r.fromHigh52 < -0.05) return false
        return true
      }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [f, mv],
  )
  const { sorted, sort, toggle } = useSort<ScreenRow, K>(rows, { key: 'ret1m', dir: 'desc' }, {
    symbol: (r) => r.symbol, last: (r) => r.last, ret1d: (r) => r.ret1d, ret1m: (r) => r.ret1m, ret1y: (r) => r.ret1y, rsi: (r) => r.rsi, distSma50: (r) => r.distSma50, volRatio: (r) => r.volRatio, vol20: (r) => r.vol20, fromHigh52: (r) => r.fromHigh52, marketCapCr: (r) => r.marketCapCr ?? -Infinity,
  })
  const open = (s: string, to: string) => {
    selectSymbol(s)
    navigate(to)
  }

  return (
    <div className="space-y-3">
      <PageHeader title="Stock Screener" description="Filter the universe by price, trend, momentum and volume. Metrics as of the last session." badges={<DataSourceBadge showAsOf />} />
      <Card>
        <CardHeader
          title="Filters"
          actions={
            <>
              {PRESETS.map((p) => (
                <Button key={p.label} variant="outline" size="xs" onClick={() => setF({ ...EMPTY, ...p.f })}>{p.label}</Button>
              ))}
              <Button variant="ghost" size="xs" onClick={() => setF(EMPTY)}><RotateCcw /> Clear</Button>
            </>
          }
        />
        <CardBody className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-8">
          <Field label="Search" className="col-span-2">
            <Input value={f.q} placeholder="Symbol or company" onChange={(e) => set({ q: e.target.value })} />
          </Field>
          <Field label="Sector">
            <Select value={f.sector} onChange={(e) => set({ sector: e.target.value })}>
              <option>All</option>
              {SECTORS.map((s) => <option key={s}>{s}</option>)}
            </Select>
          </Field>
          <Field label="Price min / max">
            <div className="flex gap-1">
              <Input type="number" value={f.minPrice} onChange={(e) => set({ minPrice: e.target.value })} aria-label="Min price" />
              <Input type="number" value={f.maxPrice} onChange={(e) => set({ maxPrice: e.target.value })} aria-label="Max price" />
            </div>
          </Field>
          <Field label="RSI min / max">
            <div className="flex gap-1">
              <Input type="number" value={f.rsiMin} onChange={(e) => set({ rsiMin: e.target.value })} aria-label="Min RSI" />
              <Input type="number" value={f.rsiMax} onChange={(e) => set({ rsiMax: e.target.value })} aria-label="Max RSI" />
            </div>
          </Field>
          <div className="col-span-2 flex flex-wrap items-end gap-4 pb-1.5 md:col-span-3">
            <Toggle label="Above SMA 50" checked={f.aboveSma50} onChange={(v) => set({ aboveSma50: v })} />
            <Toggle label="Volume ≥ 1.3× avg" checked={f.volumeSurge} onChange={(v) => set({ volumeSurge: v })} />
            <Toggle label="Within 5% of 52W high" checked={f.near52High} onChange={(v) => set({ near52High: v })} />
          </div>
        </CardBody>
      </Card>
      <Card>
        <CardHeader title={`${sorted.length} result${sorted.length === 1 ? '' : 's'}`} subtitle="Technical snapshot · not a recommendation" />
        {sorted.length === 0 ? (
          <EmptyState title="No stocks match these filters" action={<Button size="sm" variant="outline" onClick={() => setF(EMPTY)}>Clear filters</Button>} />
        ) : (
          <Table>
            <THead>
              <TR>
                <SortTH k="symbol" sort={sort} onSort={toggle}>Stock</SortTH>
                <SortTH k="last" sort={sort} onSort={toggle} className="text-right">LTP</SortTH>
                <SortTH k="ret1d" sort={sort} onSort={toggle} className="text-right">1D</SortTH>
                <SortTH k="ret1m" sort={sort} onSort={toggle} className="text-right">1M</SortTH>
                <SortTH k="ret1y" sort={sort} onSort={toggle} className="text-right">1Y</SortTH>
                <SortTH k="rsi" sort={sort} onSort={toggle} className="text-right">RSI</SortTH>
                <SortTH k="distSma50" sort={sort} onSort={toggle} className="text-right">vs SMA50</SortTH>
                <SortTH k="volRatio" sort={sort} onSort={toggle} className="text-right">Vol ratio</SortTH>
                <SortTH k="vol20" sort={sort} onSort={toggle} className="text-right">Volatility</SortTH>
                <SortTH k="fromHigh52" sort={sort} onSort={toggle} className="text-right">From 52W H</SortTH>
                <SortTH k="marketCapCr" sort={sort} onSort={toggle} className="text-right">M-cap</SortTH>
                <TH />
              </TR>
            </THead>
            <TBody>
              {sorted.map((r) => (
                <TR key={r.symbol}>
                  <TD>
                    <div className="font-medium">{r.symbol}</div>
                    <div className="text-[10.5px] text-muted-foreground">{r.sector}</div>
                  </TD>
                  <TD className="num text-right">{fmtNum(r.last)}</TD>
                  {[r.ret1d, r.ret1m, r.ret1y].map((v, i) => <TD key={i} className={cn('num text-right', toneClass(v))}>{fmtPct(v)}</TD>)}
                  <TD className={cn('num text-right', r.rsi > 70 ? 'text-down' : r.rsi < 30 ? 'text-up' : '')}>{r.rsi.toFixed(1)}</TD>
                  <TD className={cn('num text-right', toneClass(r.distSma50))}>{fmtPct(r.distSma50)}</TD>
                  <TD className="num text-right">{r.volRatio.toFixed(2)}×</TD>
                  <TD className="num text-right">{fmtPct(r.vol20, 1, false)}</TD>
                  <TD className="num text-right">{fmtPct(r.fromHigh52)}</TD>
                  <TD className="num text-right">{r.marketCapCr !== null ? `${cur()}${fmtCompact(r.marketCapCr * 1e7)}` : '—'}</TD>
                  <TD className="text-right">
                    <div className="flex justify-end gap-1">
                      <Button variant="ghost" size="icon-sm" title="Trade" aria-label={`Trade ${r.symbol}`} onClick={() => open(r.symbol, '/trade')}><CandlestickChart /></Button>
                      <Button variant="ghost" size="icon-sm" title="Analyse" aria-label={`Analyse ${r.symbol}`} onClick={() => open(r.symbol, '/analysis')}><BrainCircuit className="text-ai" /></Button>
                    </div>
                  </TD>
                </TR>
              ))}
            </TBody>
          </Table>
        )}
      </Card>
    </div>
  )
}

function Toggle({ label, checked, onChange }: { label: string; checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <label className="flex cursor-pointer items-center gap-2 text-[12px]">
      <Switch checked={checked} onCheckedChange={onChange} />
      {label}
    </label>
  )
}
