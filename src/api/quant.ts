// Quant Lab API (backend apps/quant). Server-side research, validation and decisions.
import { api } from './client'

export type Signal = 'BUY' | 'SELL' | 'WAIT'

export interface Regime {
  primary: string
  label?: string
  flags: string[]
  flagLabels?: string[]
  reason?: string
  metrics?: Record<string, number | null>
  timeframes?: { daily: number; weekly: number; monthly: number; agreement: number; conflict: boolean }
}

export interface HoldoutStats {
  sharpe?: number | null
  cagr?: number | null
  maxDrawdown?: number | null
  trades?: number
  winRate?: number | null
  winRateCI?: [number | null, number | null]
  profitFactor?: number | null
  expectancy?: number | null
  avgBars?: number | null
  psr?: number | null
  exposure?: number | null
  t1HitRate?: number | null
  t1Samples?: number
  maxDrawdownDuration?: number | null
  annVol?: number | null
  worstDay?: number | null
  kellyLeverage?: number | null
  halfKelly?: number | null
  kellyFraction?: number | null
  kellyHalf?: number | null
  worstTrade?: number | null
}

export interface KellyBlock {
  leverage: number | null
  half: number | null
  growthRateMax?: number | null
  growthRateHalfKelly?: number | null
  growthRateUnlevered?: number | null
  worstDay: number | null
  perTrade: number | null
  perTradeHalf: number | null
  worstTrade: number | null
  basis?: string
}

export interface Describe {
  family: string
  familyLabel: string
  kind: string
  hypothesis: string
  entry: string
  exit: string
  params: Record<string, number>
  overlay: Record<string, string | number>
  riskModel: string
  freeParameters?: number
  cautions?: string[]
}

export interface Vote {
  strategyId: number
  version: number
  label: string
  kind: string
  allowed: boolean
  blockedBy: string
  signal: 'BUY' | 'EXIT' | 'HOLD' | 'NONE'
  inPosition: boolean
  detail: string
  holdout: HoldoutStats
  describe: Describe
  partner?: { symbol: string; beta: number; tstat: number; halfLife: number | null; days: number }
}

export interface Charges { total: number; turnover: number }

export interface DecisionOut {
  stock: string
  symbol: string
  exchange: string
  instrument: string
  currency: string
  currentPrice: number | null
  lastClose: number | null
  sessionDate: string | null
  dataSource: string
  dataFreshness: { ok: boolean; issues: string[]; lastBar: string | null; expectedSession: string; lastMinuteBarAt: string | null }
  marketRegime: Regime | null
  stockRegime: Regime
  timeframes: Regime['timeframes']
  tradingStyle: string
  signal: Signal
  action: string
  reasons: string[]
  explanation: string
  votes: Vote[]
  unsupported: string[]
  entryPrice?: number
  entryRange?: [number, number]
  expectedExecutionPrice?: number
  orderType?: string
  marketOrderSuitability?: string
  stopLoss?: number | null
  stopExecutionRisk?: { gapThroughFrequency1y: number; worstOpeningGap1y: number; note: string }
  targets?: number[]
  quantity?: number
  capitalRequired?: number
  maximumPlannedLoss?: number
  expectedNetReward?: number
  riskReward?: { T1: number; T2: number; T3: number; expected: number | null }
  modelConfidence?: number | null
  confidenceComponents?: Record<string, number | string>
  historicalWinRate?: number | null
  historicalWinRateCI?: [number | null, number | null]
  sampleSize?: number
  forecastT1?: number
  forecastT1Basis?: string
  expectedHoldingSessions?: number | null
  horizonSessions?: number
  holdingBasis?: string
  signalExpiry?: string
  invalidation?: string[]
  sizing?: {
    limits: Record<string, number>
    binding: string
    equity: number
    riskPerTradePct: number
    kelly?: { perTradeFraction: number | null; userFraction: number; worstTrade: number | null; fractionUsed?: number; worstTradeCap?: number | null; note?: string }
  }
  charges?: { buy: Charges; sellAtStop: Charges; sellAtExpected: Charges } | Charges
  slippageEstimatePct?: number
  strategy?: { id: number; version: number; label: string; experimentId: number; describe: Describe }
  latencyMs?: Record<string, number>
  error?: string
}

export interface Gate { gate: string; label: string; value: number | null; threshold: number | null; pass: boolean }

export interface ExperimentRow {
  id: number
  runId: number
  family: string
  status: 'VALIDATED' | 'REJECTED' | 'ERROR'
  score: number | null
  trial: number
  createdAt: string
  description: Describe
  failed: string[]
  holdout: HoldoutStats
  dev: HoldoutStats
  dsr: number | null
}

export interface ExperimentFull extends ExperimentRow {
  gates: Gate[]
  spec: unknown
  metrics: {
    dev: HoldoutStats & Record<string, unknown>
    holdout: HoldoutStats & Record<string, unknown>
    folds: { from: string; to: string; totalReturn: number | null; sharpe: number | null; trades: number }[]
    regimes: Record<string, { days: number; sharpe?: number; totalReturn?: number }>
    robustness: { neighbours: number; medianSharpe: number; ratio: number; positiveShare: number; ensembleSharpeHoldout?: number | null; ensembleMaxDrawdownHoldout?: number | null } | null
    benchmark: { holdout: HoldoutStats; correlation: number | null; informationRatio?: number | null; symbol: string }
    dsr: { value: number | null; trials: number }
    kelly?: KellyBlock
    halfLife?: { medianSessions: number | null; stocks: number; basis: string; avgHoldSessions?: number | null } | null
    freeParameters?: number
    byYear?: { year: number; days: number; totalReturn: number | null; sharpe: number | null; maxDrawdown: number | null }[]
    byMonth?: { month: number; days: number; meanDaily: number; totalReturn: number }[]
    equity: [string, number][]
    split: { devEnd: string; folds: [string, string][] }
    recentTrades: { symbol: string; entryDate: string; exitDate: string; entry: number; exit: number; reason: string; netRet: number }[]
    costModel: { buyPct: number; sellPct: number }
  }
}

export interface Run {
  id: number
  market: string
  status: 'QUEUED' | 'RUNNING' | 'DONE' | 'FAILED'
  createdAt: string
  startedAt: string | null
  finishedAt: string | null
  seed: number
  budget: number
  config: Record<string, unknown>
  summary: {
    tested?: number
    validated?: number
    rejected?: number
    trialsToDate?: number
    seconds?: number
    note?: string
    gateFailures?: Record<string, number>
    walkForward?: Record<string, { label: string; candidates: number; oos: HoldoutStats & { totalReturn?: number } }>
    partners?: { stocks: number; withPartner: number; sectors: number; medianHalfLife: number | null; skippedSectors: string[]; seconds: number } | null
  }
  progress: { done?: number; total?: number; stage?: string }
  error: string
}

export interface StrategyVersion {
  id: number
  family: string
  label: string
  version: number
  status: 'PENDING' | 'ACTIVE' | 'RETIRED'
  experimentId: number
  previousId: number | null
  note: string
  createdAt: string
  approvedAt: string | null
  approvedBy: string | null
  holdout: HoldoutStats
  description: Describe
  hasHoldoutReturns?: boolean
}

export interface Allocation {
  market: string
  note: string
  userKellyFraction: number
  strategies: { id: number; name: string; family: string; hasReturns: boolean; kelly: KellyBlock | null; holdout: HoldoutStats }[]
  allocation: {
    names: string[]
    note?: string
    commonDays?: number
    from?: string
    to?: string
    strategies?: { name: string; meanAnnual: number; volAnnual: number; sharpe: number | null; kellyStandalone: number | null; kelly: number; halfKelly: number; scaled: number }[]
    kelly?: number[]
    halfKelly?: number[]
    scaled?: number[]
    maxLeverage?: number | null
    growthRate?: number
    sharpe?: number | null
    totalLeverage?: number
    totalHalfKelly?: number
  }
}

export interface Overview {
  market: string
  isAdmin: boolean
  experiments: { total: number; validated: number; rejected: number }
  searchSpace: number
  families: { id: string; label: string; kind: string; hypothesis: string; entry: string; exit: string }[]
  strategies: StrategyVersion[]
  runs: Run[]
  marketRegime: Regime | null
  benchmark: string | null
  gates: Record<string, number>
  modes: Record<string, string>
}

export interface Calibration {
  outcomes: Record<string, number>
  n: number
  brier?: number
  brierOfBaseRate?: number
  skill?: number | null
  baseRate?: number
  bins?: { from: number; to: number; n: number; meanForecast: number; observed: number; observedCI: [number, number] }[]
  hitRate: number | null
  hitRateCI: [number, number] | null
  note: string
  latency: Record<string, Record<string, number> | number>
}

export interface RiskProfile {
  risk_per_trade_pct: number
  max_position_pct: number
  max_portfolio_exposure_pct: number
  max_sector_pct: number
  max_daily_loss_pct: number
  max_drawdown_pct: number
  max_correlation: number
  max_adv_participation_pct: number
  min_confidence: number
  kelly_fraction: number
  kill_switch: boolean
  updated_at?: string
}

// ---------------------------------------------------------------------------- next-session forecast
export type ForecastCall = 'BUY' | 'AVOID' | 'WAIT'
export type ForecastTier = 'HIGH' | 'MEDIUM' | 'LOW'
export interface ForecastDist { probUp: number; median: number | null; p10: number; p90: number; n: number; bucket?: string }
export interface ForecastPath { open: { p10: number | null; p50: number | null; p90: number | null }; high: { p50: number | null; p75: number | null; p90: number | null }; low: { p10: number | null; p25: number | null; p50: number | null }; n: number }
export interface ForecastLevels {
  entry: number
  stop: number
  target: number
  expectedOpen: number
  expectedClose: number
  closeRange80: [number, number]
  openRange80: [number, number]
  riskPct: number | null
  rewardPct: number | null
}
export interface ForecastPlanStats {
  calls: number
  filled: number
  wins: number
  stops: number
  targets: number
  sumNet: number
  fillRate: number | null
  winRate: number | null
  winRateCI: [number | null, number | null]
  avgNetReturn: number | null
  medianNetReturn: number | null
}
export interface ConfidenceBin { bin: string; n: number; correct: number; hitRate: number | null; hitRateCI?: [number, number] | null; share?: number | null }
export interface PlanRule {
  rule: string
  label: string
  calls: number
  filled: number
  wins: number
  stops: number
  targets: number
  sumNet: number
  fillRate?: number | null
  winRate: number | null
  winRateCI?: [number, number] | null
  avgNetReturn: number | null
}
export interface ForecastEvaluation {
  sessions: number
  from: string
  to: string
  hitRate: number
  hitRateCI: [number, number]
  baseHitRate: number
  brier: number
  brierBase: number
  skill: number | null
  coverage80: number
  mae: number
  upCalls: number
  downCalls: number
  downCallsAvgReturn: number | null
  plan: ForecastPlanStats
  byConfidence?: ConfidenceBin[]
  byModel?: Record<string, { n: number; hitRate: number; brier: number }>
  planGrid?: PlanRule[]
}
export interface WalkForwardSummary { asOf: string | null; stocks: number; sessions?: number; byConfidence?: ConfidenceBin[]; planGrid?: PlanRule[] }
export interface ForecastFlag { code: string; text: string; blocks: boolean; downgrades: boolean }
export interface ForecastOutcome {
  date: string | null
  open: number
  high: number
  low: number
  close: number
  return: number
  correct: boolean
  insideRange: boolean
  planFilled: boolean | null
  planExit: string
  planNetReturn: number | null
}
export interface ForecastSizing {
  quantity: number | null
  note: string
  limits?: Record<string, number>
  binding?: string
  equity?: number
  riskPerTradePct?: number
  capitalRequired?: number
  maxPlannedLoss?: number
}
export interface ResultsPending { quarterEnd: string; dueBy: string; overdue: boolean }
export interface ForecastRow {
  id: number
  symbol: string
  name: string | null
  sector: string | null
  asOf: string
  nextSession: string
  close: number
  probUp: number
  edge: number
  median: number
  p10: number
  p90: number
  call: ForecastCall
  direction: 'UP' | 'DOWN'
  tier: ForecastTier
  tierBasis: string | null
  flags: ForecastFlag[]
  levels: ForecastLevels | null
  models: Record<string, ForecastDist> | null
  path: ForecastPath | null
  evaluation: ForecastEvaluation | null
  newsCount: number
  events: { date: string; name: string; kind: string }[]
  resultsPending: ResultsPending | null
  fundamentalCautions: string[]
  fundamentalStrengths: string[]
  dataOk: boolean | null
  explanation: string | null
  createdAt: string
  outcome: ForecastOutcome | null
  sizing?: ForecastSizing
}
export interface ForecastRun {
  id: number
  market: string
  universe: 'app' | 'all'
  status: 'QUEUED' | 'RUNNING' | 'DONE' | 'FAILED'
  asOf: string | null
  createdAt: string
  startedAt: string | null
  finishedAt: string | null
  progress: { done?: number; total?: number; symbol?: string }
  summary: { created?: number; skipped?: number; errors?: number; calls?: Record<string, number>; seconds?: number; stocks?: number }
  error: string
}
export interface ForecastSummary {
  resolved: number
  pending: number
  note?: string
  hitRate?: number
  hitRateCI?: [number, number]
  baseRate?: number
  upShare?: number
  brier?: number
  brierBase?: number
  skill?: number | null
  coverage80?: number
  mae?: number
  byTier?: Record<string, { n: number; hitRate: number; hitRateCI: [number, number] }>
  byConfidence?: ConfidenceBin[]
  buyCalls?: { n: number; filled: number; winRate: number | null; winRateCI: [number, number] | null; avgNetReturn: number | null; sumNetReturn: number | null; directionHitRate: number | null }
  avoidCalls?: { n: number; avgNextReturn: number | null; directionHitRate: number | null }
  waitCalls?: { n: number; avgNextReturn: number | null; avgAbsReturn: number | null; coverage80: number | null; directionHitRate: number | null }
}
export interface ForecastList {
  market: string
  universe: 'app' | 'all'
  asOf: string | null
  nextSession: string | null
  results: ForecastRow[]
  run: ForecastRun | null
  isAdmin: boolean
  killSwitch: boolean
  summary: ForecastSummary
  walkForward: WalkForwardSummary
  rules: Record<string, unknown>
  modelLabels: Record<string, string>
  features: { key: string; label: string }[]
  sessions: string[]
}
export interface NewsHeadline { headline: string; source: string; url: string; publishedAt: string; category: string; sentiment: 'positive' | 'neutral' | 'negative'; sessionDate: string }
export interface FundamentalsSummary {
  currency: string
  financialCompany: boolean
  source: string
  fetchedAt: string
  latestQuarter: Record<string, number | string | null> | null
  latestAnnual: Record<string, number | string | null> | null
  ttm: Record<string, number | string | null>
  ratios: Record<string, number | null>
  growth: Record<string, number | null>
  cautions: string[]
  strengths: string[]
  resultsPending: ResultsPending | null
  quartersStored: number
  annualsStored: number
}
export interface ForecastDetail extends ForecastRow {
  features: Record<string, number> | null
  featureLabels: Record<string, string>
  context: {
    news: NewsHeadline[]
    newsCount: number
    events: { date: string; name: string; kind: string }[]
    fundamentals: FundamentalsSummary | null
    freshness: { ok: boolean; issues: string[]; lastBar: string | null; expectedSession: string }
  }
  folds: { from: string; to: string; n: number; hits: number; hitRate: number | null }[] | null
  ensemble: ForecastDist | null
  history: Pick<ForecastRow, 'asOf' | 'nextSession' | 'close' | 'probUp' | 'call' | 'tier' | 'levels' | 'outcome'>[]
  record: { scored: number; hitRate: number | null; hitRateCI: [number, number] | null; coverage80: number | null; buyCalls: number; buyFilled: number; buyNet: number }
}

// --- ML lab (Jansen, Machine Learning for Algorithmic Trading) ---------------------------------
export interface MLStudyParam { key: string; label: string; type: 'int' | 'text'; default: number | string }
export interface MLCatalogEntry { kind: string; chapter: string; label: string; description: string; params: MLStudyParam[]; seconds: string }
export interface MLCatalog { studies: MLCatalogEntry[]; chapters: { chapter: number; title: string; module: string }[]; isAdmin: boolean }
export interface MLTable { title: string; columns: string[]; rows: (string | number | null)[][] }
export interface MLSeries { title: string; lines: { name: string; points: [string, number | null][] }[] }
export interface MLStudyResult { headline: string; notes: string[]; tables: MLTable[]; series: MLSeries[]; raw?: Record<string, unknown>; seconds?: number; chapter?: string }
export interface MLStudy {
  id: number
  market: string
  kind: string
  params: Record<string, string | number>
  status: 'QUEUED' | 'RUNNING' | 'DONE' | 'FAILED'
  createdAt: string
  startedAt: string | null
  finishedAt: string | null
  startedBy: string | null
  progress: { stage?: string; done?: number | null; total?: number | null }
  headline: string | null
  seconds: number | null
  error: string
  result?: MLStudyResult
}

const m = (market: string) => `market=${market}`
// ---------------------------------------------------------------------------- stored backtests + evidence hub

export interface BacktestFamily {
  id: string
  label: string
  kind: string
  hypothesis: string
  entry: string
  exit: string
  grid: Record<string, (number | string)[]>
  defaults: Record<string, number | string>
}

export interface BacktestSpec {
  family: string
  params: Record<string, number | string>
  overlay: { regime: string; stop_atr: number; max_hold: number }
}

export interface WindowStats extends HoldoutStats {
  totalReturn?: number | null
  sessions?: number
  expectancy?: number | null
  expectancyGross?: number | null
  avgBars?: number | null
  benchmark?: { sharpe: number | null; cagr: number | null; maxDrawdown: number | null; maxDrawdownDuration: number | null; annVol: number | null; totalReturn: number | null }
  correlation?: number | null
  informationRatio?: number | null
}

export interface BacktestTrade {
  symbol: string
  entryDate: string
  entry: number
  exitDate: string | null
  exit: number | null
  reason: string
  fill: number
  netRet: number | null
  grossRet: number | null
  bars: number
  hitT1: boolean | null
}

export interface BacktestResultFull {
  market: string
  symbols: string[]
  spec: BacktestSpec
  description: Describe
  freeParameters: number
  start: string
  end: string
  splitDate: string
  oosFraction: number
  capital: number
  sessions: { total: number; development: number; holdout: number }
  costModel: { buyPct: number; sellPct: number; slippage: string; notionalPerSymbol: number; fills: string }
  benchmark: string
  overall: WindowStats
  dev: WindowStats
  holdout: WindowStats
  researchChecks: { gate: string; label: string; value: number | null; threshold: number | null; pass: boolean }[]
  byYear: { year: number; days: number; totalReturn: number | null; sharpe: number | null; maxDrawdown: number | null }[]
  byMonth: { month: number; days: number; meanDaily: number; totalReturn: number }[]
  equity: [string, number, number][]
  equityPoints: number
  trades: BacktestTrade[]
  tradesTotal: number
  tradesClosed: number
  perSymbol: { symbol: string; name: string; sector: string; sessions: number; trades: number; open: number; totalReturn: number | null; sharpe: number | null; maxDrawdown: number | null; winRate: number | null; expectancy: number | null }[]
  warnings: string[]
  notes: string[]
  seconds: number
}

export interface StoredBacktest {
  id: number
  createdAt: string
  market: string
  family: string
  label: string
  spec: BacktestSpec
  symbols: string[]
  start: string
  end: string
  oosFraction: number
  capital: number
  status: string
  error: string
  seconds: number
  note: string
  source: string
  mine: boolean
  summary: {
    holdoutSharpe: number | null
    holdoutReturn: number | null
    holdoutMaxDrawdown: number | null
    holdoutTrades: number | null
    holdoutWinRate: number | null
    devSharpe: number | null
    benchmarkHoldoutSharpe: number | null
    checksPassed: number
    checksTotal: number
  }
  result?: BacktestResultFull
}

export interface BacktestsIndex {
  market: string
  families: BacktestFamily[]
  overlays: Record<string, (string | number)[]>
  limits: { maxSymbols: number; minWindowDays: number; oosFraction: [number, number]; capital: [number, number] }
  universeFamilies: string[]
  results: StoredBacktest[]
}

export interface BacktestRequest {
  symbols: string[]
  spec: BacktestSpec
  start: string
  end: string
  oosFraction: number
  capital: number
  note?: string
  source?: 'page' | 'strategies'
}

export interface EvidenceRow {
  id: string
  module: string
  what: string
  kind: string
  route: string
  records: number
  scored: number | null
  headline: { label: string; value: number | null; unit: 'pct' | 'num' | 'count'; n: number; ci: [number, number] | null } | null
  period: { from: string | null; to: string | null } | null
  costs: boolean | null
  outOfSample: boolean | null
  liveScored: boolean
  stored: boolean
  updatedAt: string | null
  note: string
  extra: Record<string, unknown>
}

export interface Evidence {
  market: string
  generatedAt: string
  principle: string
  rows: EvidenceRow[]
  unstored: { id: string; module: string; route: string; what: string; fix: string }[]
}

export const quantApi = {
  mlCatalog: (market: string) => api<MLCatalog>(`/quant/ml/catalog?${m(market)}`),
  mlStudies: (market: string, kind?: string) => api<MLStudy[]>(`/quant/ml/studies?${m(market)}${kind ? `&kind=${kind}` : ''}`),
  mlStudy: (id: number) => api<MLStudy>(`/quant/ml/studies/${id}`),
  startMlStudy: (market: string, body: { kind: string; params: Record<string, string | number> }) => api<MLStudy>(`/quant/ml/studies?${m(market)}`, { method: 'POST', body }),
  forecast: (market: string, universe: 'app' | 'all', asOf?: string) => api<ForecastList>(`/quant/forecast?${m(market)}&universe=${universe}${asOf ? `&as_of=${asOf}` : ''}`),
  forecastRuns: (market: string) => api<ForecastRun[]>(`/quant/forecast/runs?${m(market)}`),
  startForecast: (market: string, universe: 'app' | 'all', force = false) => api<ForecastRun>(`/quant/forecast/runs?${m(market)}`, { method: 'POST', body: { universe, force } }),
  forecastDetail: (symbol: string) => api<ForecastDetail>(`/quant/forecast/${encodeURIComponent(symbol)}`),
  overview: (market: string) => api<Overview>(`/quant/overview?${m(market)}`),
  scan: (market: string, universe: 'app' | 'all', refresh = false) =>
    api<{ generatedAt: string; universeSize: number; cached?: boolean; activeStrategies: number; results: DecisionOut[]; latency: Calibration['latency'] }>(
      `/quant/scan?${m(market)}&universe=${universe}${refresh ? '&refresh=1' : ''}`,
    ),
  decision: (symbol: string) => api<DecisionOut>(`/quant/decision/${encodeURIComponent(symbol)}`),
  runs: (market: string) => api<Run[]>(`/quant/runs?${m(market)}`),
  startRun: (market: string, body: { budget: number; families?: string[] }) => api<Run>(`/quant/runs?${m(market)}`, { method: 'POST', body }),
  experiments: (market: string, status: string) => api<{ count: number; results: ExperimentRow[] }>(`/quant/experiments?${m(market)}${status ? `&status=${status}` : ''}`),
  experiment: (id: number) => api<ExperimentFull>(`/quant/experiments/${id}`),
  strategies: (market: string) => api<StrategyVersion[]>(`/quant/strategies?${m(market)}`),
  strategyAction: (id: number, action: 'approve' | 'retire' | 'rollback') => api<StrategyVersion>(`/quant/strategies/${id}/${action}`, { method: 'POST', body: {} }),
  calibration: (market: string) => api<Calibration>(`/quant/calibration?${m(market)}`),
  allocation: (market: string) => api<Allocation>(`/quant/allocation?${m(market)}`),
  backtests: (market: string) => api<BacktestsIndex>(`/quant/backtests?${m(market)}`),
  runBacktest: (market: string, body: BacktestRequest) => api<StoredBacktest>(`/quant/backtests?${m(market)}`, { method: 'POST', body }),
  backtest: (id: number) => api<StoredBacktest>(`/quant/backtests/${id}`),
  evidence: (market: string) => api<Evidence>(`/quant/evidence?${m(market)}`),
  risk: () => api<RiskProfile>('/quant/risk'),
  saveRisk: (body: Partial<RiskProfile>) => api<RiskProfile>('/quant/risk', { method: 'PUT', body }),
}
