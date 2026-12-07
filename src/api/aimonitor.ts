// AI Model Monitoring API (backend apps/aimonitor). Super Admin only: every endpoint returns 403 to anyone else.
import { api, apiDownload, apiUpload } from './client'

export interface PerfStats {
  total: number
  up: number
  down: number
  completed: number
  pending: number
  correct: number
  incorrect: number
  accuracy: number | null
  baselineAccuracy?: number
  randomAccuracy?: number
  edge?: number
  pValue?: number
  avgActualReturn?: number
  avgSignedReturn?: number
  winRate?: number
  lossRate?: number
  profitFactor?: number | null
  maxDrawdown?: number
  stopHitPct?: number
  targetHitPct?: number
  targetFirstPct?: number
  stopFirstPct?: number
  rangeCoverage?: number
}

export interface ModelHealth {
  label: string
  level: 'good' | 'warn' | 'bad' | 'info'
  reason: string
}

export interface ModelPerf {
  model: string
  label: string
  isBaseline: boolean
  overall: PerfStats
  trend: { recent: number | null; previous: number | null; change: number | null; declining: boolean; recentN?: number; previousN?: number }
  health: ModelHealth
  byHorizon: Record<string, PerfStats>
}

export interface MonitorSummary {
  totals: PerfStats
  models: ModelPerf[]
  comparison: {
    rankedBy: string
    best: string | null
    worst: string | null
    beatBaseline: string[]
    belowBaseline: string[]
    profitable: string[]
    declining: string[]
    needsRetraining: string[]
    minSamples: number
  }
  range: { from: string | null; to: string | null }
  generatedAt: string
}

export interface PredictionRow {
  id: number
  asOf: string
  symbol: string
  model: string
  horizon: number
  direction: 'UP' | 'DOWN'
  probUp: number
  median: number | null
  p10: number
  p90: number
  entry: number
  stopLoss: number
  target: number
  status: 'PENDING' | 'COMPLETED'
  exitDate: string | null
  exitPrice: number | null
  actualReturn: number | null
  signedReturn: number | null
  correct: boolean | null
  stopHit: boolean | null
  targetHit: boolean | null
  firstHit: 'TARGET' | 'STOP' | 'NONE' | null
}

export interface RecordingRun {
  id: number
  market: string
  asOf: string
  source: string
  createdAt: string
  stocks: number
  created: number
  skipped: number
}

export interface MonitorFilters {
  from?: string
  to?: string
  symbol?: string
  model?: string
  direction?: string
  status?: string
  horizon?: string
}

const qs = (f: MonitorFilters & { page?: number; pageSize?: number; format?: string }) => {
  const p = new URLSearchParams()
  for (const [k, v] of Object.entries(f) as [string, string | number | undefined][]) if (v !== undefined && v !== '') p.set(k, String(v))
  const s = p.toString()
  return s ? `?${s}` : ''
}

const BASE = '/admin/ai-monitor'
export const monitorSummary = (f: MonitorFilters) => api<MonitorSummary>(`${BASE}/summary${qs(f)}`)
export const monitorPredictions = (f: MonitorFilters, page = 1, pageSize = 100) =>
  api<{ count: number; page: number; pageSize: number; results: PredictionRow[] }>(`${BASE}/predictions${qs({ ...f, page, pageSize })}`)
export const monitorStocks = (f: MonitorFilters) => api<{ results: (PerfStats & { symbol: string })[] }>(`${BASE}/stocks${qs(f)}`)
export const monitorRuns = () => api<RecordingRun[]>(`${BASE}/runs`)
export const monitorExport = (f: MonitorFilters, format: 'csv' | 'xlsx') =>
  apiDownload(`${BASE}/export${qs({ ...f, format })}`, `ai-model-monitoring-${new Date().toISOString().slice(0, 10)}.${format}`)

// ---------------------------------------------------------------- Live picks check (apps/quant/live_tracker via aimonitor views)
export type LiveCheckStatus = 'TARGET' | 'STOP' | 'OPEN' | 'NOT_FILLED' | 'NO_TRADES' | 'NO_QUOTE' | 'RUNNING'

export interface LiveCheckPlan {
  symbol: string
  name: string
  sector: string
  probUp: number | null
  tier: string | null
  prevClose: number | null
  entry: number
  stop: number
  target: number
  open: number | null
  high: number | null
  low: number | null
  last: number | null
  dayPct: number | null
  status: LiveCheckStatus
  fillPx: number | null
  fillTime: string | null
  exitPx: number | null
  exitTime: string | null
  grossPct: number | null
  netPct: number | null
  aboveTargetPct: number | null
  bestPct: number | null
  worstPct: number | null
  closeVsFillPct: number | null
  toTargetPct?: number | null
  sessionN?: number
  touchedOn?: string | null
  scorerOutcome: string | null
  scorerNetPct: number | null
  volumeVsNormal: number | null
  newsCount: number
  reasons: string[]
}

export interface LiveCheckReport {
  generatedLocal: string
  session: string
  asOf: string
  state: string
  final: boolean
  historical: boolean
  priceSource: string
  lines: string[]
  plans: LiveCheckPlan[]
  swing: LiveCheckPlan[]
  swingAsOf: string | null
  swingHorizon: number | null
  context: { summary: { plans: number; target: number; stop: number; open: number; notFilled: number; noData: number; filled: number; netSum: number | null; netAvg: number | null } }
}

export interface LiveCheckJob {
  status: 'IDLE' | 'RUNNING' | 'DONE' | 'FAILED'
  session: string | null
  startedAt: string | null
  finishedAt: string | null
  startedBy: string | null
  error: string | null
}

export interface LiveCheckState {
  session: string
  market: string
  isTradingDay: boolean
  marketState: string
  defaultSession: string
  job: LiveCheckJob
  report: LiveCheckReport | null
  hasExcel: boolean
}

const dateQs = (date?: string) => (date ? `?date=${encodeURIComponent(date)}` : '')
export const liveCheckState = (date?: string) => api<LiveCheckState>(`${BASE}/live-check${dateQs(date)}`)
export const liveCheckStart = (date?: string) => api<{ session: string; job: LiveCheckJob }>(`${BASE}/live-check`, { method: 'POST', body: { date } })
export const liveCheckExport = (date: string) => apiDownload(`${BASE}/live-check/export${dateQs(date)}`, `TrdoMode-Live-Picks-${date}.xlsx`)

// ---- Tomorrow plan with memory (apps.quant.learning: predict -> self-verify -> remember -> learn) ----
export interface LearningOutcome {
  status: LiveCheckStatus | string
  open: number | null
  high: number | null
  low: number | null
  close: number | null
  fillPx: number | null
  exitPx: number | null
  grossPct: number | null
  netPct: number | null
  aboveTargetPct: number | null
  bestPct: number | null
  worstPct: number | null
  closeVsFillPct: number | null
  dayPct: number | null
  openGapPct: number | null
  features: { fillTime?: string | null; exitTime?: string | null; nifty50Pct?: number | null; beta?: number | null; volumeVsNormal?: number | null; newsCount?: number | null; priceSource?: string | null } | null
  reasons: string[]
  verifiedAt: string | null
}
export interface LearningRow {
  symbol: string
  name: string
  sector: string
  call: string
  modelCall: string
  source: string
  tier: string
  probUp: number
  prevClose: number
  entry: number
  stop: number
  target: number
  modelEntry: number
  modelStop: number
  modelTarget: number
  expectedOpen: number | null
  expectedClose: number | null
  evalHitRate: number | null
  basis: string
  notes: string[]
  lessonsUsed: number
  lessonId: number
  stockRecord: { filled: number; plans: number; winRate: number | null; winCI: [number | null, number | null]; avgNet: number | null } | null
  riskPct: number | null
  rewardPct: number | null
  outcome: LearningOutcome | null
}
export interface LearningTier {
  plans: number
  filled: number
  sessions: number
  winRate: number | null
  winCI: [number | null, number | null]
  avgNet: number | null
}
export interface LearningMemory {
  before: string | null
  plans: number
  lessons: number
  inherited: number
  sessions: number
  filled: number
  notFilled: number
  targetFirst: number
  stopFirst: number
  closed: number
  wins: number
  winRate: number | null
  winCI: [number | null, number | null]
  avgNet: number | null
  netSum: number | null
  mfeRatioMedian: number | null
  maeRatioP90: number | null
  notFilledRate: number | null
  rulesActive: boolean
  rules: { minGlobalN: number; minStockN: number; minSessions: number }
  byTier: Record<string, LearningTier>
  stocksWithRecord: number
}
export interface LearningJob {
  status: 'IDLE' | 'RUNNING' | 'DONE' | 'FAILED'
  mode: string | null
  session: string | null
  startedAt: string | null
  finishedAt: string | null
  startedBy: string | null
  error: string | null
  log: string[]
}
export interface LearningSession {
  session: string
  plans: number
  buy: number
  verified: number
  target: number
  stop: number
  closed: number
  notFilled: number
  uploaded: number
  hasExcel: boolean
}
export interface LearningState {
  session: string
  market: string
  isTradingDay: boolean
  nextSession: string
  lastCompleted: string
  sessions: LearningSession[]
  job: LearningJob
  memory: LearningMemory
  plan: { session: string; asOf: string; rows: LearningRow[]; verified: number } | null
  hasExcel: boolean
  rules: string[]
}
export interface LearningUploadResult {
  session: string
  added: number
  updated: number
  unchanged: number
  skipped: number
  errors: string[]
  rows: number
  filename: string
  job: LearningJob | null
}
const sessionQs = (session?: string) => (session ? `?session=${encodeURIComponent(session)}` : '')
export const learningState = (session?: string) => api<LearningState>(`${BASE}/learning${sessionQs(session)}`)
export const learningRun = (opts: { forecast?: boolean; verifyOnly?: boolean } = {}) => api<{ job: LearningJob }>(`${BASE}/learning`, { method: 'POST', body: opts })
export const learningExport = (session: string) => apiDownload(`${BASE}/learning/export${sessionQs(session)}`, `TrdoMode-Tomorrow-${session}.xlsx`)
export const learningUpload = (file: File, session?: string) => {
  const form = new FormData()
  form.append('file', file)
  if (session) form.append('session', session)
  return apiUpload<LearningUploadResult>(`${BASE}/learning/upload`, form)
}
