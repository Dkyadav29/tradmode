// Live F&O execution layer API (backend apps/fno). Admin-only for every mutation; the server returns 403 to everyone else.
import { api } from './client'

export interface FnoKillSwitch {
  id: number
  scope: string
  triggered: boolean
  triggeredAt: string | null
  triggeredBy: string | null
  reason: string
  pendingCancelled: number
  cancelErrors: string[]
  resetAt: string | null
  resetBy: string | null
  resetNote: string
  triggerCount: number
}

export type FnoHosting = 'broker_hosted' | 'broker_integrated' | 'independent_vps'
export type FnoRegistrationStatus = 'INACTIVE' | 'ACTIVE' | 'SUSPENDED'

export interface FnoRegistration {
  id: number
  connectionId: number
  broker: string
  brokerStatus: string
  algoId: string
  strategyName: string
  segment: string
  hosting: FnoHosting
  staticIp: string | null
  ipWhitelistedAt: string | null
  oauth2faTestedAt: string | null
  exchangeRegistered: boolean
  status: FnoRegistrationStatus
  killSwitch: FnoKillSwitch | null
  note: string
  createdAt: string
}

export interface FnoRegistrationInput {
  connectionId: number
  algoId: string
  strategyName: string
  hosting: FnoHosting
  staticIp: string | null
  ipWhitelisted: boolean
  oauth2faTested: boolean
  exchangeRegistered: boolean
  status: FnoRegistrationStatus
  note: string
}

export interface FnoDrill {
  id: number
  registrationId: number | null
  triggeredAt: string
  operator: string
  pendingBefore: number
  pendingCancelled: number
  postTriggerAttemptRejected: boolean
  rejectionCode: string
  brokerSession: boolean
  passed: boolean
  notes: string
}

export type FnoRolloutStage = 'SHADOW' | 'PARTIAL' | 'FULL' | 'ROLLED_BACK' | 'REJECTED'

export interface FnoRollout {
  id: number
  modelVersion: string
  strategyId: number | null
  previousId: number | null
  stage: FnoRolloutStage
  isCurrent: boolean
  backtestExpectancy: number
  ci: [number, number]
  priorRegimeCheck: Record<string, unknown> | null
  stageStartedAt: string
  sessions: number
  trades: number
  realisedExpectancy: number | null
  gateBreaches: number
  killSwitchTriggers: number
  marginBreaches: number
  weeklyReviews: { week: string; deflatedPerformance: number; by?: string; at?: string }[]
  gate: { ok: boolean; next: string | null; reasons: string[] }
  history: Record<string, unknown>[]
  sizeMultiplier: number
  note: string
  createdAt: string
}

export interface FnoRolloutInput {
  modelVersion: string
  backtestExpectancy: number
  ciLow: number
  ciHigh: number
  strategyId?: number | null
  previousId?: number | null
  priorRegimeMetrics?: Record<string, number> | null
  priorRegimeThresholds?: Record<string, number> | null
  note?: string
}

export interface FnoVeto {
  code: string
  brd: string
  label: string
  transient: boolean
  mandated: boolean
}

/** Pre-trade veto parameters (FnoConfig). Hard-coded BRD constants (OPS cap, lot table, cost schedule) are not here on purpose. */
export interface FnoConfig {
  risk_per_trade_pct: number
  daily_loss_limit_pct: number
  portfolio_heat_cap_pct: number
  min_cash_ratio_pct: number
  trading_capital: number
  directional_prob_threshold: number
  regime_confidence_threshold: number
  breadth_long_min_pct: number
  breadth_short_max_pct: number
  oi_rise_tolerance_pct: number
  divergence_threshold: number
  vix_bands: Record<string, number>
  vix_reduce_factor: number
  event_vix_sessions: number
  data_staleness_limit_sec: number
  margin_quote_max_age_sec: number
  signal_latency_limit_sec: Record<string, number>
  expiry_force_close_time: string
  retry_cooldown_sec: number
  max_retries_per_session: number
  riskOwner: string | null
  updatedAt: string | null
}

export type FnoConfigChanges = Partial<Omit<FnoConfig, 'updatedAt'>>

export interface FnoConfigChange {
  ts: string
  by: string | null
  note: string
  before: Record<string, unknown>
  after: Record<string, unknown>
}

export interface FnoStatus {
  isAdmin: boolean
  config: FnoConfig
  opsCap: { cap: number; windowSec: number; segments: Record<string, number> }
  killSwitch: { global: FnoKillSwitch; anyTriggered: boolean }
  registrations: FnoRegistration[]
  phase: { phase: number; name: string; sizeMultiplier: number }
  rollouts: FnoRollout[]
  drills: FnoDrill[]
  contracts: { count: number; underlyings: string[]; lotRevisions: { underlying: string; lotSize: number; effectiveFrom: string; circular: string }[] }
  openExitPlans: number
  records: { total: number; vetoesToday: number; chain: { ok: boolean; checked: number; brokenAt: number | null } }
  vetoes: FnoVeto[]
  signoff: { items: { key: string; label: string; ok: boolean }[]; missing: string[] }
}

export interface FnoRecord {
  id: number
  ts: string
  orderRef: string
  stage: string
  algoId: string
  modelVersion: string
  rolloutStage: string
  phase: number
  signalTs: string | null
  featureHash: string
  symbol: string
  order: Record<string, unknown>
  vetoCode: string
  reason: string
  brokerAck: Record<string, unknown>
  fillPrice: number | null
  filledQty: number | null
  data: Record<string, unknown>
  prevHash: string
  hash: string
}

export interface FnoChainCheck { ok: boolean; checked: number; brokenAt: number | null }

export interface FnoContract {
  symbol: string
  underlying: string
  exchange: string
  type: 'FUT' | 'CE' | 'PE'
  expiry: string
  strike: number
  lotSize: number
  tickSize: number
  isIndex: boolean
  circularLot: number | null
  loadedAt: string
  source: string
}

export interface FnoContractsPage {
  count: number
  results: FnoContract[]
  frontSeries?: Record<string, string | string[] | null>
}

export interface FnoLoadResult { created: number; updated: number; skipped: number }

export type FnoEventKind = 'RBI' | 'BUDGET' | 'FED' | 'MACRO' | 'ELECTION' | 'OTHER' | string

export interface FnoEvent {
  id: number
  date: string
  name: string
  kind: FnoEventKind
  weight: number
  blackoutSessionsBefore: number
  blackoutSessionOf: boolean
}

export type FnoEventInput = Omit<FnoEvent, 'id'>

export interface FnoPhaseGate {
  key: string
  label: string
  automatic: boolean
  passed: boolean
  passedAt: string | null
  passedBy: string | null
  evidence: Record<string, unknown>
}

export interface FnoPhases {
  phase: number
  name: string
  enteredAt: string
  entrySignedBy: string | null
  sizeMultiplier: number
  phases: { phase: number; name: string; duration: string; gates: FnoPhaseGate[] }[]
  signoffs: { phase: number; kind: 'exit' | 'entry'; by: string | null; at: string; note: string }[]
  canAdvance: { ok: boolean; from: number; to: number | null; missing: string[] }
  signoffConditions: { items: { key: string; label: string; ok: boolean }[]; missing: string[] }
  history: { at: string; from: number; to: number; by: string | null }[]
}

export interface FnoExitPlan {
  id: number
  orderRef: string
  symbol: string
  side: 'BUY' | 'SELL'
  filledQty: number
  entryPrice: number
  stop: number
  target: number | null
  maxHoldUntil: string
  expiryForceCloseAt: string | null
  status: 'OPEN' | 'CLOSING' | 'CLOSED'
  createdAt: string
  closedAt: string | null
  closeReason: string
  exitOrderRef: string
  adjustments: Record<string, unknown>[]
}

export interface FnoLegInput { symbol: string; side: 'BUY' | 'SELL'; role: 'primary' | 'hedge'; price?: number | null }

export interface FnoMicroInput {
  asOf: string
  spot: number
  callOiAbove?: { strike: number; oi: number; oiSessionOpen: number } | null
  putOiBelow?: { strike: number; oi: number; oiSessionOpen: number } | null
  breadthAdvPct?: number | null
  divergenceScore?: number | null
  source?: string
}

/** Signal payload accepted by POST /fno/evaluate and /fno/submit (pipeline.signal_from_dict). */
export interface FnoSignalInput {
  underlying: string
  direction: 'LONG' | 'SHORT'
  legs: FnoLegInput[]
  entry: number
  stop: number
  target?: number | null
  prob: number
  regime: string
  regimeConf: number
  metaViable: boolean
  metaNetExpected?: number | null
  modelVersion: string
  signalTs?: string
  strategy?: string
  maxHoldSessions?: number
  instrumentClass: 'index_options' | 'stock_futures' | 'index_futures' | 'stock_options'
  micro?: FnoMicroInput | null
  vix?: number | null
  eventStrategyActive?: boolean
  expiryHoldValidated?: boolean
  retryAllowed?: boolean
  orderType?: 'LIMIT' | 'MARKET'
  pointValue?: number
  signalKey?: string
  features?: Record<string, unknown>
  featureHash?: string
}

export interface FnoStep { step: number; name: string; ok: boolean; veto: string | null; reason: string | null; data: Record<string, unknown> }

export interface FnoPipelineResult {
  orderRef: string
  mode: string
  released: boolean
  veto: string | null
  reason: string | null
  steps: FnoStep[]
  orders: Record<string, unknown>[]
  size: Record<string, unknown> | null
  margin: Record<string, unknown> | null
  acks: Record<string, unknown>[]
  exitPlans: number[]
  retryAfter: string | null
}

/** The subset of a Broker Accounts connection the F&O screens need. */
export interface FnoBrokerConnection {
  id: number
  broker: string
  brokerName: string
  market: string
  status: 'PENDING' | 'CONNECTED' | 'EXPIRED' | 'ERROR'
  environment: 'live' | 'paper'
  accountId: string
  liveTrading: boolean
}

const qs = (q: Record<string, string | number | boolean | undefined | null>) => {
  const p = new URLSearchParams()
  for (const [k, v] of Object.entries(q)) if (v !== undefined && v !== null && v !== '') p.set(k, String(v))
  const s = p.toString()
  return s ? `?${s}` : ''
}

export const fnoApi = {
  status: () => api<FnoStatus>('/fno/status'),
  vetoes: () => api<FnoVeto[]>('/fno/vetoes'),

  config: () => api<{ config: FnoConfig; changes: FnoConfigChange[] }>('/fno/config'),
  updateConfig: (changes: FnoConfigChanges, note: string) =>
    api<{ config: FnoConfig; change: { before: Record<string, unknown>; after: Record<string, unknown> } }>('/fno/config', { method: 'PUT', body: { changes, note } }),

  contracts: (q: { underlying?: string; type?: string; active?: '0' | '1'; limit?: number } = {}) => api<FnoContractsPage>(`/fno/contracts${qs(q)}`),
  loadContractsCsv: (csv: string, source = 'kite') => api<FnoLoadResult>('/fno/contracts', { method: 'POST', body: { csv, source } }),
  seedLotRevisions: () => api<{ lotRevisionsCreated: number }>('/fno/contracts', { method: 'POST', body: { seedLotRevisions: true } }),

  registrations: () => api<FnoRegistration[]>('/fno/registrations'),
  saveRegistration: (body: FnoRegistrationInput) => api<FnoRegistration>('/fno/registrations', { method: 'POST', body }),
  connections: () => api<FnoBrokerConnection[]>('/brokers'),

  killSwitch: (body: { action: 'trigger' | 'reset' | 'drill'; registrationId?: number; reason?: string; note?: string; notes?: string; revokeSession?: boolean; keepTriggered?: boolean }) =>
    api<{ switch?: FnoKillSwitch; drill?: FnoDrill; result?: unknown }>('/fno/killswitch', { method: 'POST', body }),

  evaluate: (registrationId: number, signal: FnoSignalInput, useBrokerMargin: boolean) =>
    api<FnoPipelineResult>('/fno/evaluate', { method: 'POST', body: { registrationId, signal, useBrokerMargin } }),
  submit: (registrationId: number, signal: FnoSignalInput) => api<FnoPipelineResult>('/fno/submit', { method: 'POST', body: { registrationId, signal, confirm: true } }),

  records: (q: { limit?: number; stage?: string; veto?: string; orderRef?: string } = {}) => api<{ count: number; results: FnoRecord[] }>(`/fno/records${qs({ limit: 50, ...q })}`),
  verifyChain: () => api<FnoChainCheck>('/fno/records/verify'),

  events: () => api<{ events: FnoEvent[]; todayBlackout: string | null }>('/fno/events'),
  saveEvent: (body: FnoEventInput) => api<{ id: number }>('/fno/events', { method: 'POST', body }),
  deleteEvent: (id: number) => api<{ deleted: number }>('/fno/events', { method: 'DELETE', body: { id } }),

  rollouts: () => api<FnoRollout[]>('/fno/rollouts'),
  createRollout: (body: FnoRolloutInput) => api<FnoRollout>('/fno/rollouts', { method: 'POST', body }),
  rolloutAction: (id: number, action: 'session' | 'advance' | 'review' | 'rollback', body: Record<string, unknown> = {}) =>
    api<FnoRollout & { review?: Record<string, unknown> }>(`/fno/rollouts/${id}/${action}`, { method: 'POST', body }),

  phases: () => api<FnoPhases>('/fno/phases'),
  phaseAction: (body: { action: 'gate'; phase: number; key: string; evidence?: Record<string, unknown>; passed?: boolean } | { action: 'signoff'; phase: number; kind: 'exit' | 'entry'; note: string } | { action: 'advance' }) =>
    api<FnoPhases>('/fno/phases', { method: 'POST', body }),

  exits: (status?: string) => api<FnoExitPlan[]>(`/fno/exits${qs({ status })}`),
  exitSweep: (prices: Record<string, number>, dryRun: boolean) => api<{ results: Record<string, unknown>[] }>('/fno/exits', { method: 'POST', body: { action: 'sweep', prices, dryRun } }),
  exitTighten: (planId: number, stop?: number | null, target?: number | null) => api<FnoExitPlan>('/fno/exits', { method: 'POST', body: { action: 'tighten', planId, stop, target } }),
  exitClose: (planId: number, reason: string, dryRun: boolean) => api<Record<string, unknown>>('/fno/exits', { method: 'POST', body: { action: 'close', planId, reason, dryRun, confirm: true } }),
  exitMarkClosed: (planId: number, fillPrice?: number | null) => api<FnoExitPlan>('/fno/exits', { method: 'POST', body: { action: 'mark_closed', planId, fillPrice } }),
}
