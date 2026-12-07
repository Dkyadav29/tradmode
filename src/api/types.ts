// Response shapes of the TrdoMode backend that are not already in src/types.

import type { AnyChargeConfig, DataSourceKind, IndexMeta, Order, RiskThresholds, StockMeta } from '@/types'

export interface SessionUser {
  id: number
  email: string
  name: string
  initials: string
  isAdmin: boolean
  /** Django superuser: the only role that may open AI Model Monitoring */
  isSuperAdmin?: boolean
  dateJoined: string
}

export interface AccountInfo {
  mode: 'paper'
  startingCash: number
  startingCashUsd: number
  ledgerEpoch: number
  privacyVersion: string
  privacyAcceptedAt: string | null
}

export interface MePayload {
  user: SessionUser
  account: AccountInfo
}

export interface AuthPayload extends MePayload {
  access: string
  refresh: string
}

export interface MarketState {
  state: 'OPEN' | 'PRE_OPEN' | 'CLOSED'
  label: string
  detail: string
  date: string
}

export interface SourceInfo {
  kind: DataSourceKind
  provider: string
  label: string
  asOf: string | null
  lastSession: string | null
  lastFeedAt: string | null
  note: string
  market: MarketState
}

/** Daily rows are [open, high, low, close, volume] aligned to `days`; intraday rows are [time, o, h, l, c, v]. */
export interface DatasetPayload {
  version: number
  days: string[]
  instruments: StockMeta[]
  indices: IndexMeta[]
  benchmark: string | null
  daily: Record<string, [number, number, number, number, number][]>
  intraday: Record<string, [number, number, number, number, number, number][]>
  intradaySessions: string[]
  excluded: { symbol: string; reason: string }[]
}

export interface BootstrapPayload {
  source: SourceInfo
  holidays: { date: string; name: string }[]
  dataset: DatasetPayload
}

export interface ChargeSettings {
  market?: 'IN' | 'US'
  config: AnyChargeConfig
  source: { kind: 'custom' | 'schedule' | 'builtin'; name: string; effectiveFrom?: string; note?: string }
  default: AnyChargeConfig
}

export interface OrderResponse {
  order: Order
  replayed?: boolean
}

export type { RiskThresholds }
