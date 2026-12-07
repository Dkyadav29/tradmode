// System heartbeat API (backend apps/core/heartbeat.py). Super Admin only: every endpoint returns 403 to anyone else.
// Everything comes from what scripts/nightly/run_all.ps1 itself writes (lock, transcript, summary); nothing is inferred.
import { api, apiDownload } from './client'

const BASE = '/admin/heartbeat'

export type StepStatus = 'OK' | 'FAILED' | 'SKIPPED' | 'RUNNING' | 'PENDING'
export type RunState = 'RUNNING' | 'INTERRUPTED' | 'DONE' | 'FAILED' | 'NEVER'

export interface HeartbeatStep {
  key: string | null
  stage: string
  name: string
  status: StepStatus
  startedAt: string | null
  seconds: number | null
  elapsed: number | null
  typicalSeconds: number | null
  note: string
  lastLine: string
  module: string
  reads: string[]
  writes: string[]
  what: string
}

export interface HeartbeatRun {
  date: string
  market: string
  startedAt: string | null
  finishedAt: string | null
  seconds: number | null
  pid: number | null
  args: string
  ok: number
  failed: number
  skipped: number
  logPath: string | null
  summaryPath: string | null
}

export interface TaskInfo {
  name: string
  registered: boolean
  status?: string
  state?: string
  nextRun?: string
  lastRun?: string
  lastResult?: string
  lastResultText?: string
  schedule?: string
  startTime?: string
  command?: string
  note?: string
}

export interface FreshnessRow {
  dataset: string
  latest: string | null
  detail: string
  writtenBy: string
  readBy: string[]
  /** live row total of the table, so the page can show it growing while a run writes */
  count: number | null
}

export interface HistoryRun {
  date: string
  market: string | null
  startedAt: string | null
  finishedAt: string | null
  seconds: number | null
  tradingDay: boolean | null
  lastSession: string | null
  ok: number | null
  failed: number | null
  skipped: number | null
  failedSteps: string[]
  status: 'DONE' | 'FAILED'
  summaryPath: string
}

export interface HeartbeatStatus {
  now: string
  state: RunState
  run: HeartbeatRun | null
  lock: { pid: number; startedAt: string | null; alive: boolean; ageMinutes: number | null; stale: boolean; path: string } | null
  current: { name: string; startedAt: string | null; elapsed: number | null; lastLine: string } | null
  progress: { done: number; total: number; etaSeconds: number | null }
  stages: { key: string; label: string }[]
  steps: HeartbeatStep[]
  tasks: TaskInfo[]
  freshness: FreshnessRow[]
  script: string
  history: HistoryRun[]
}

export interface RunOptions {
  noIngest?: boolean
  noPicks?: boolean
  noForecast?: boolean
  noScan?: boolean
  noResearch?: boolean
  noStudies?: boolean
  noMonitoring?: boolean
  allStudies?: boolean
  force?: boolean
  researchBudget?: number
  studies?: string
}

export const heartbeatStatus = () => api<HeartbeatStatus>(`${BASE}/status`)
export const heartbeatLog = (lines = 300) => api<{ date: string | null; path: string | null; lines: string[]; total?: number }>(`${BASE}/log?lines=${lines}`)
export const heartbeatHistory = () => api<{ runs: HistoryRun[] }>(`${BASE}/history`)
export const heartbeatStart = (opts: RunOptions) => api<{ pid: number; args: string[]; lockSeen: boolean; exited: number | null }>(`${BASE}/run`, { method: 'POST', body: opts })

// ---------------------------------------------------------------------------- self-learning memory
export type BrainRegion = 'frontal' | 'parietal' | 'temporal' | 'occipital' | 'cerebellum'
export interface LearningRule {
  key: string
  label: string
  region: BrainRegion
  trigger: string
  /** progress toward the rule's threshold, 0..1 (readiness, not accuracy) */
  readiness: number
  ready: boolean
  /** how many times the rule would fire on today's numbers if it were ready */
  wouldAct: number
  evidence: string
}
export interface PlanRow {
  session: string
  asOf: string | null
  symbol: string
  tier: string
  call: string
  modelCall: string
  source: string
  status: string
  filled: boolean
  probUp: number | null
  prevClose: number | null
  entry: number
  stop: number
  target: number
  modelEntry: number | null
  modelStop: number | null
  modelTarget: number | null
  fill: number | null
  exit: number | null
  gross: number | null
  net: number | null
  best: number | null
  worst: number | null
  openGap: number | null
  dayReturn: number | null
  /** best point reached as a share of the planned reward (the take-profit rule's number) */
  bestOfReward: number | null
  /** worst point as a share of the planned risk (the stop rules' number) */
  worstOfRisk: number | null
  adjusted: boolean
  adjustments: string
  verifiedAt: string | null
}
export interface StockRecord {
  symbol: string
  plans: number
  filled: number
  wins: number
  winRate: number | null
  winCI: [number | null, number | null]
  avgNet: number | null
  targetFirst: number
  stopFirst: number
  notFilled: number
  bestOfRewardMedian: number | null
  wouldDemote: boolean
  sessions: number
}
export interface LearningState {
  plans: PlanRow[]
  byStock: StockRecord[]
  byTier: Record<string, { plans: number; filled: number; sessions: number; wins: number; winRate: number | null; winCI: [number | null, number | null]; avgNet: number | null; mfeRatioMedian: number | null; maeRatioP90: number | null; stopFirstRate: number | null; notFilledRate: number | null }>
  market: string
  thresholds: { minGlobalN: number; minStockN: number; minSessions: number }
  memory: { plans: number; lessons: number; inherited: number; filled: number; sessions: number; wins: number; winRate: number | null; winCI: [number | null, number | null]; avgNet: number | null; stocks: number; stocksWithRecord: number; verified: number; stored: number }
  readiness: { overall: number; filledPct: number; sessionsPct: number; binding: string; rulesActive: boolean }
  rules: LearningRule[]
  lessons: string[]
  latestPlan: { session: string | null; plans: number; buy: number; changed: number }
  sessions: { session: string; plans: number; buy: number; verified: number; target: number; stop: number; closed: number; notFilled: number; uploaded: number; hasExcel: boolean }[]
  rulesText: string[]
}
export const heartbeatLearning = () => api<LearningState>(`${BASE}/learning`)
export const heartbeatMemoryExport = (format: 'xlsx' | 'json') =>
  apiDownload(`${BASE}/learning/export?format=${format}`, `TrdoMode-Memory-${new Date().toISOString().slice(0, 10)}.${format}`)
export interface BrainAnswer {
  question: string
  /** every version of the question the speech engine offered; `question` is the one answered */
  heard?: string[]
  intent: string
  answer: string
  /** the answer as it should be spoken (name pronounced, signs read out) */
  speak?: string
  kind?: string
  rows: Record<string, string | number | null>[]
  region?: BrainRegion
  symbol?: string
  at: string
}
export const heartbeatAsk = (question: string, alternatives: string[] = []) => api<BrainAnswer>(`${BASE}/ask`, { method: 'POST', body: { question, alternatives } })
