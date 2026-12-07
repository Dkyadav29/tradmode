import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { BookmarkPlus, BrainCircuit, CandlestickChart, Check, FlaskConical, SearchX, Sigma } from 'lucide-react'
import { runAnalysis, type AnalysisResult, type HistoricalMatch } from '@/lib/analysis'
import { AnalysisInputs, defaultAnalysisForm, toParams, validateAnalysisForm, type AnalysisForm } from '@/components/analysis/AnalysisInputs'
import { HistoricalComparisonChart } from '@/components/analysis/HistoricalComparisonChart'
import { HistoricalOutcomeStats } from '@/components/analysis/HistoricalOutcomeStats'
import { HistoricalPatternCard } from '@/components/analysis/HistoricalPatternCard'
import { MatchDetailModal } from '@/components/analysis/MatchDetailModal'
import { FeatureComparison } from '@/components/analysis/FeatureComparison'
import { ModelComparison } from '@/components/analysis/ModelComparison'
import { IntradayAnalysis } from '@/components/analysis/IntradayAnalysis'
import { STOCKS } from '@/data/stocks'
import { marketSession } from '@/data/calendar'
import { NewsTimeline, CausationNote } from '@/components/news/NewsTimeline'
import { Badge, Card, CardBody, CardHeader, Segmented, Select } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { DataSourceBadge, EmptyState, LoadingState, Notice, PageHeader, Stat } from '@/components/common'
import { newsBetween } from '@/data/news'
import { addDays } from '@/data/calendar'
import { getIndex } from '@/data/stocks'
import { fmtDate, fmtPct } from '@/lib/utils'
import { useAppStore } from '@/store/useAppStore'

type SortKey = 'similarity' | 'date' | 'outcome'

export default function AIAnalysis() {
  const symbol = useAppStore((s) => s.selectedSymbol)
  const selectSymbol = useAppStore((s) => s.selectSymbol)
  const saveAnalysis = useAppStore((s) => s.saveAnalysis)
  const saved = useAppStore((s) => s.analyses[symbol])
  const [form, setForm] = useState<AnalysisForm>(() => defaultAnalysisForm(symbol))
  const [result, setResult] = useState<AnalysisResult | null>(null)
  const [loading, setLoading] = useState(true)
  const [selected, setSelected] = useState<number | null>(null)
  const [detail, setDetail] = useState<HistoricalMatch | null>(null)
  const [sort, setSort] = useState<SortKey>('similarity')
  const [horizonMode, setHorizonMode] = useState<'swing' | 'intraday'>(() => (marketSession().state === 'OPEN' ? 'intraday' : 'swing'))
  const [outcomeFilter, setOutcomeFilter] = useState<'all' | 'pos' | 'neg'>('all')
  const errors = validateAnalysisForm(form)
  const valid = Object.keys(errors).length === 0

  // Shared stock selection across modes.
  useEffect(() => {
    if (form.symbol !== symbol) setForm((f) => ({ ...defaultAnalysisForm(symbol), holding: f.holding, lookback: f.lookback, benchmark: f.benchmark }))
  }, [symbol])
  useEffect(() => {
    if (form.symbol !== symbol) selectSymbol(form.symbol)
  }, [form.symbol])

  // Re-run (debounced) whenever an input changes.
  const key = JSON.stringify(form)
  useEffect(() => {
    if (!valid) return
    setLoading(true)
    const t = setTimeout(() => {
      const r = runAnalysis(toParams(form))
      setResult(r)
      setSelected(r.matches[0]?.rank ?? null)
      setLoading(false)
    }, 220)
    return () => clearTimeout(t)
  }, [key, valid])

  const matches = useMemo(() => {
    if (!result) return []
    const list = result.matches.filter((m) => (outcomeFilter === 'all' ? true : outcomeFilter === 'pos' ? m.holdReturn > 0 : m.holdReturn <= 0))
    return [...list].sort((a, b) => (sort === 'similarity' ? b.similarity - a.similarity : sort === 'date' ? b.entryDate.localeCompare(a.entryDate) : b.holdReturn - a.holdReturn))
  }, [result, sort, outcomeFilter])

  // When a setup is too unusual for the current settings, find the smallest real change that
  // yields enough matches (by actually re-running the analysis) and offer it as one click.
  const suggestion = useMemo(() => {
    if (!result || result.status !== 'insufficient' || !valid) return null
    const tries: { patch: Partial<AnalysisForm>; label: (n: number) => string }[] = []
    for (let th = form.minSimilarity - 5; th >= 20; th -= 5) {
      tries.push({ patch: { minSimilarity: th, lookback: 'MAX' }, label: (n) => `Lower similarity to ${th}% (finds ${n} matches)` })
    }
    for (const h of [10, 5]) if (h < form.holding) tries.push({ patch: { holding: h, lookback: 'MAX', minSimilarity: Math.min(form.minSimilarity, 30) }, label: (n) => `Use a ${h}-session holding period (finds ${n} matches)` })
    for (const t of tries) {
      const r = runAnalysis(toParams({ ...form, ...t.patch }))
      if (r.status === 'ok') return { patch: t.patch, label: t.label(r.matches.length) }
    }
    return null
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [result])

  const anchorNews = useMemo(() => (result ? newsBetween(form.symbol, addDays(result.featureDate, -45), result.featureDate) : []), [result, form.symbol])
  const isSaved = saved && result?.stats && saved.anchorDate === result.featureDate && saved.sampleSize === result.stats.n && saved.holdingPeriod === result.holding

  const save = () => {
    if (!result?.stats) return
    saveAnalysis(form.symbol, {
      anchorDate: result.featureDate,
      holdingPeriod: result.holding,
      sampleSize: result.stats.n,
      medianReturn: result.stats.median,
      positiveFrequency: result.stats.positiveFreq,
      benchmarkMedian: result.stats.benchMedian,
      matchDates: result.matches.map((m) => m.entryDate),
    })
  }

  return (
    <div className="space-y-3">
      <PageHeader
        title="AI Historical Analysis"
        description="Compares a proposed trade with the stock’s own most similar past setups and reports what followed. Research, not a forecast."
        badges={
          <>
            <Badge tone="ai"><BrainCircuit /> Transparent nearest-neighbour model</Badge>
            <DataSourceBadge />
          </>
        }
        actions={
          <>
            <Button variant="outline" size="sm" onClick={save} disabled={!result?.stats || !!isSaved}>
              {isSaved ? <Check /> : <BookmarkPlus />} {isSaved ? 'Attached to journal context' : 'Attach to next trade'}
            </Button>
            <Button variant="buy" size="sm" asChild>
              <Link to="/trade"><CandlestickChart /> Trade {form.symbol}</Link>
            </Button>
          </>
        }
      />

      <div className="flex flex-wrap items-center gap-2">
        <Segmented
          value={horizonMode}
          onChange={setHorizonMode}
          options={[
            { value: 'swing', label: 'Swing (days to weeks)' },
            { value: 'intraday', label: 'Intraday (same day)' },
          ]}
        />
        {horizonMode === 'intraday' && (
          <Select className="w-auto" value={symbol} onChange={(e) => selectSymbol(e.target.value)} aria-label="Stock">
            {STOCKS.map((s) => <option key={s.symbol} value={s.symbol}>{s.symbol} — {s.name}</option>)}
          </Select>
        )}
      </div>

      {horizonMode === 'intraday' && <IntradayAnalysis symbol={symbol} />}

      <div className={horizonMode === 'intraday' ? 'hidden' : 'grid gap-3 xl:grid-cols-[300px_minmax(0,1fr)]'}>
        <div className="space-y-3">
          <Card>
            <CardHeader title="Proposed trade" subtitle="All inputs update results automatically" icon={<Sigma />} />
            <CardBody>
              <AnalysisInputs form={form} onChange={setForm} errors={errors} />
            </CardBody>
          </Card>
          <Card>
            <CardHeader title="How this analysis works" />
            <CardBody className="space-y-2 text-[11.5px] text-muted-foreground">
              <p>1. Ten observable inputs (returns, volatility, volume, moving averages, RSI, MACD, benchmark trend) plus the 20-session price shape are computed for the buy date using only data available then.</p>
              <p>2. Every earlier session in the comparison period is scored by weighted distance. Only sessions whose full holding window ends before the buy date are eligible — no look-ahead.</p>
              <p>3. The closest non-overlapping sessions are kept and their subsequent returns, drawdowns and benchmark returns are summarised.</p>
              <p className="text-foreground/80">Frequencies describe the past sample. They are not the probability that this trade succeeds.</p>
            </CardBody>
          </Card>
        </div>

        <div className="min-w-0 space-y-3">
          {!valid && <Notice tone="warn" title="Check the inputs">{Object.values(errors).join(' · ')}</Notice>}
          {loading && !result && (
            <Card>
              <LoadingState label="Scanning history" rows={6} />
            </Card>
          )}
          {result && result.status === 'insufficient' && (
            <Card className={loading ? 'opacity-60' : ''}>
              <EmptyState
                icon={<SearchX />}
                title="Insufficient historical data for this setup"
                description={
                  <>
                    {result.reason}
                    <br />
                    <span className="mt-1 block">Searched {result.candidates} candidate sessions{result.searchFrom ? ` from ${result.searchFrom}` : ''}. No results are estimated or filled in.</span>
                  </>
                }
                action={
                  <div className="flex flex-wrap justify-center gap-2">
                    {suggestion && (
                      <Button size="sm" onClick={() => setForm({ ...form, ...suggestion.patch })}>
                        {suggestion.label}
                      </Button>
                    )}
                    {form.lookback !== 'MAX' && (
                      <Button variant="outline" size="sm" onClick={() => setForm({ ...form, lookback: 'MAX' })}>
                        Search all history
                      </Button>
                    )}
                  </div>
                }
              />
            </Card>
          )}
          {result && result.status === 'ok' && result.stats && (
            <div className={loading ? 'pointer-events-none space-y-3 opacity-60 transition-opacity' : 'space-y-3'}>
              <div className="grid gap-3 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
                <Card>
                  <CardHeader title="Historical comparison" subtitle={`Indexed to 100 at entry · ${result.matches.length} closest matches · features as of ${fmtDate(result.featureDate)}`} />
                  <CardBody>
                    <HistoricalComparisonChart result={result} selected={selected} onSelect={setSelected} />
                  </CardBody>
                </Card>
                <Card>
                  <CardHeader title="Sample & assumptions" />
                  <CardBody className="space-y-2 text-[12px]">
                    <div className="grid grid-cols-2 gap-2">
                      <Stat label="Sample size" value={`n = ${result.stats.n}`} />
                      <Stat label="Candidates screened" value={result.candidates} />
                      <Stat label="Search range" value={<span className="text-[12px]">{fmtDate(result.searchFrom)} – {fmtDate(result.searchTo)}</span>} />
                      <Stat label="Benchmark" value={<span className="text-[12px]">{getIndex(form.benchmark)?.name}</span>} />
                    </div>
                    {result.warnings.map((w) => (
                      <Notice key={w} tone="warn">{w}</Notice>
                    ))}
                    <Notice tone="ai" title="Biases to keep in mind">
                      <ul className="list-disc space-y-0.5 pl-3.5">
                        <li>Survivorship: the universe contains only currently listed stocks.</li>
                        <li>Matches can cluster in one regime; windows are kept non-overlapping but are not independent.</li>
                        <li>Charges, slippage and taxes are not deducted from historical returns (they are in the money panel).</li>
                        <li>Prices are split/bonus-adjusted but not dividend-adjusted.</li>
                      </ul>
                    </Notice>
                  </CardBody>
                </Card>
              </div>

              <Card>
                <CardHeader title="Historical outcome analysis" subtitle={`What followed the ${result.stats.n} matches over ${result.holding} sessions`} actions={<Badge tone="muted">Observed, not predicted</Badge>} />
                <CardBody>
                  <HistoricalOutcomeStats result={result} />
                </CardBody>
              </Card>

              {result.realized && (
                <Notice tone="info" title="Out-of-sample check (not used by the analysis)">
                  The buy date is in the past. Over the next {result.holding} sessions (to {fmtDate(result.realized.date)}) {form.symbol} returned{' '}
                  <span className="num font-medium text-foreground">{fmtPct(result.realized.ret)}</span> vs benchmark <span className="num">{fmtPct(result.realized.bench)}</span>. The historical median was {fmtPct(result.stats.median)}.
                </Notice>
              )}

              <Card>
                <CardHeader
                  title="Closest historical matches"
                  subtitle="Click a match to inspect its chart, forward returns and news"
                  actions={
                    <>
                      <Segmented value={outcomeFilter} onChange={setOutcomeFilter} size="xs" options={[{ value: 'all', label: 'All' }, { value: 'pos', label: 'Positive' }, { value: 'neg', label: 'Negative' }]} />
                      <Segmented value={sort} onChange={setSort} size="xs" options={[{ value: 'similarity', label: 'Similarity' }, { value: 'date', label: 'Date' }, { value: 'outcome', label: 'Outcome' }]} />
                    </>
                  }
                />
                <CardBody>
                  {matches.length === 0 ? (
                    <EmptyState title="No matches for this filter" />
                  ) : (
                    <div className="grid gap-2 sm:grid-cols-2 2xl:grid-cols-3">
                      {matches.map((m) => (
                        <HistoricalPatternCard
                          key={m.rank}
                          match={m}
                          selected={selected === m.rank}
                          onClick={() => {
                            setSelected(m.rank)
                            setDetail(m)
                          }}
                        />
                      ))}
                    </div>
                  )}
                </CardBody>
              </Card>

              <div className="grid gap-3 lg:grid-cols-2">
                <Card>
                  <CardHeader title="Why these matches" subtitle="Observable inputs behind the similarity score" icon={<FlaskConical />} />
                  <CardBody>{result.anchorFeatures && <FeatureComparison anchor={result.anchorFeatures} matches={result.matches.map((m) => m.features)} />}</CardBody>
                </Card>
                <Card>
                  <CardHeader title="News before the buy date" subtitle={`${form.symbol} and market-wide · 45 days to ${fmtDate(result.featureDate)}`} />
                  <div className="max-h-[420px] overflow-y-auto p-3">
                    <CausationNote className="mb-2" />
                    <NewsTimeline items={anchorNews} symbol={form.symbol} compact />
                  </div>
                </Card>
              </div>
            </div>
          )}
          {valid && result && result.featureIdx >= 0 && result.featureDate && (
            <ModelComparison symbol={form.symbol} benchmark={form.benchmark} featureIdx={result.featureIdx} holding={result.holding} />
          )}
        </div>
      </div>
      {result && <MatchDetailModal result={result} match={detail} onClose={() => setDetail(null)} />}
    </div>
  )
}
