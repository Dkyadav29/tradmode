import { useMemo } from 'react'
import type { AnalysisResult, HistoricalMatch } from '@/lib/analysis'
import { FORWARD_HORIZONS } from '@/lib/analysis'
import { getDaily } from '@/data/provider'
import { allNews } from '@/data/news'
import { Dialog, DialogContent, Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/overlays'
import { Stat } from '@/components/common'
import { StockChart } from '@/components/stock/StockChart'
import { NewsTimeline, CausationNote } from '@/components/news/NewsTimeline'
import { FeatureComparison } from './FeatureComparison'
import { fmtDate, fmtNum, fmtPct } from '@/lib/utils'
import { useAppStore } from '@/store/useAppStore'

export function MatchDetailModal({ result, match, onClose }: { result: AnalysisResult; match: HistoricalMatch | null; onClose: () => void }) {
  const indicators = useAppStore((s) => s.indicators)
  const sym = result.params.symbol
  const candles = useMemo(() => {
    if (!match) return []
    // Show context around the window but never beyond the analysis feature date.
    const d = getDaily(sym)
    const from = Math.max(0, match.entryIdx - 80)
    const to = Math.min(result.featureIdx, match.entryIdx + result.holding + 15)
    return d.slice(from, to + 1)
  }, [match, sym, result.featureIdx, result.holding])
  const news = useMemo(() => {
    if (!match) return []
    const ids = new Set(match.newsIds)
    return allNews().filter((n) => ids.has(n.id))
  }, [match])

  if (!match) return null
  const m = match
  return (
    <Dialog open={!!match} onOpenChange={(o) => !o && onClose()}>
      <DialogContent wide title={`Historical match #${m.rank} · ${sym} · entry ${fmtDate(m.entryDate)}`} description={`Window ${fmtDate(m.windowStart)} → ${fmtDate(m.windowEnd)} · similarity ${m.similarity.toFixed(0)} · ${m.exitReason}`}>
        <div className="space-y-3 p-4">
          <div className="grid grid-cols-3 gap-3 sm:grid-cols-6">
            <Stat label="Entry close" value={fmtNum(m.entryPrice)} />
            <Stat label="Outcome" value={fmtPct(m.holdReturn)} tone={m.holdReturn} sub={`Exit ${fmtDate(m.exitDate)}`} />
            <Stat label="Max favourable" value={fmtPct(m.mfe)} tone={m.mfe} />
            <Stat label="Max adverse" value={fmtPct(m.mae)} tone={m.mae} />
            <Stat label="Max drawdown" value={fmtPct(m.maxDrawdown)} tone={m.maxDrawdown} />
            <Stat label="Benchmark" value={fmtPct(m.benchReturn)} tone={m.benchReturn} sub={`Excess ${fmtPct(m.excess)}`} />
          </div>
          <Tabs defaultValue="chart">
            <TabsList>
              <TabsTrigger value="chart">Chart</TabsTrigger>
              <TabsTrigger value="returns">Forward returns</TabsTrigger>
              <TabsTrigger value="news">News & events ({news.length})</TabsTrigger>
              <TabsTrigger value="why">Why it matched</TabsTrigger>
            </TabsList>
            <TabsContent value="chart" className="mt-2">
              <div className="overflow-hidden rounded-md border">
                <StockChart
                  candles={candles}
                  height={300}
                  indicators={{ ...indicators, rsi: false, macd: false }}
                  markers={[
                    { date: m.entryDate, side: 'BUY', text: 'Match entry' },
                    { date: m.exitDate, side: 'SELL', text: 'Exit' },
                  ]}
                  showTools={false}
                />
              </div>
              <p className="mt-1 text-[10.5px] text-muted-foreground">Chart ends on or before the analysis feature date ({result.featureDate}); later data is not shown.</p>
            </TabsContent>
            <TabsContent value="returns" className="mt-2">
              <table className="w-full text-[12.5px]">
                <thead>
                  <tr className="text-[10.5px] uppercase text-muted-foreground">
                    <th className="py-1 text-left font-medium">Horizon</th>
                    <th className="py-1 text-right font-medium">Return from entry</th>
                  </tr>
                </thead>
                <tbody>
                  {FORWARD_HORIZONS.map((h) => (
                    <tr key={h} className="border-t border-border/50">
                      <td className="py-1">{h} session{h > 1 ? 's' : ''}</td>
                      <td className="num py-1 text-right">
                        {m.forward[h] === null ? <span className="text-muted-foreground">Not observable before the analysis date (excluded)</span> : fmtPct(m.forward[h])}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </TabsContent>
            <TabsContent value="news" className="mt-2 space-y-2">
              <CausationNote />
              <NewsTimeline items={news} symbol={sym} compact empty="No news recorded in this window." />
            </TabsContent>
            <TabsContent value="why" className="mt-2 space-y-2">
              {result.anchorFeatures && <FeatureComparison anchor={result.anchorFeatures} single={m.features} />}
              <p className="text-[11px] text-muted-foreground">Shape correlation of the 20 sessions before entry: {m.shapeCorr.toFixed(2)}. Data quality notes: {m.quality.notes.join('; ')}.</p>
            </TabsContent>
          </Tabs>
        </div>
      </DialogContent>
    </Dialog>
  )
}
