// Shared domain types. The backend API (backend/) returns these same shapes.

export type Exchange = 'NSE' | 'BSE'
export type TradingStatus = 'ACTIVE' | 'HALTED' | 'SUSPENDED'

/** Provenance of a value shown in the UI. Every price/news block should carry one. */
export type DataSourceKind = 'live' | 'delayed' | 'cached' | 'demo'

export interface StockMeta {
  symbol: string
  name: string
  exchange: Exchange
  sector: string
  industry: string
  /** Beta vs the benchmark index (trailing year, computed by the backend) */
  beta: number
  /** Annualised volatility of daily returns (trailing year) */
  vol: number
  /** Last close */
  anchorPrice: number
  /** Typical daily share volume */
  avgVolume: number
  /** Market cap in ₹ crore when the instrument master has it */
  marketCapCr: number | null
  status: TradingStatus
  /** Corporate actions already applied to the historical series */
  corporateActions?: { date: string; type: 'SPLIT' | 'BONUS' | 'DIVIDEND'; detail: string }[]
}

export interface IndexMeta {
  symbol: string
  name: string
  exchange: Exchange
  anchorPrice: number
}

/** `time` is `YYYY-MM-DD` for daily bars, or epoch seconds (IST wall-clock encoded as UTC) for intraday bars. */
export interface Candle {
  time: string | number
  open: number
  high: number
  low: number
  close: number
  volume: number
}

export type Timeframe = '1D' | '5D' | '1M' | '3M' | '6M' | '1Y' | '5Y' | 'MAX'
export type Interval = '1m' | '5m' | '15m' | '1h' | '1d'

export type NewsCategory =
  | 'Company announcement'
  | 'Quarterly earnings'
  | 'Revenue & profit'
  | 'Management change'
  | 'Mergers & acquisitions'
  | 'Product / business launch'
  | 'Regulatory'
  | 'Government policy'
  | 'Sector development'
  | 'Global markets'
  | 'Institutional investment'
  | 'Market update'

export type Sentiment = 'positive' | 'neutral' | 'negative'

export interface NewsItem {
  id: string
  /** Tickers the item relates to; empty for market-wide items */
  symbols: string[]
  headline: string
  source: string
  /** ISO timestamp with +05:30 offset */
  publishedAt: string
  /** Trading session the item is attributed to (YYYY-MM-DD) */
  sessionDate: string
  category: NewsCategory
  sentiment: Sentiment
  summary: string
  url: string
  sourceKind: DataSourceKind
  /** How category/sentiment were assigned: 'rules' (keyword rules) or a model id */
  tagger?: string
}

export type Side = 'BUY' | 'SELL'
export type OrderType = 'MARKET' | 'LIMIT' | 'SL'
export type ProductType = 'CNC' | 'MIS'
export type OrderStatus = 'EXECUTED' | 'OPEN' | 'CANCELLED' | 'REJECTED'

export interface ChargeBreakdown {
  turnover: number
  brokerage: number
  exchangeTxn: number
  stt: number
  sebi: number
  stampDuty: number
  gst: number
  dp: number
  total: number
}

export interface AnalysisSnapshot {
  anchorDate: string
  holdingPeriod: number
  sampleSize: number
  medianReturn: number | null
  positiveFrequency: number | null
  benchmarkMedian: number | null
  matchDates: string[]
}

export interface Order {
  id: string
  symbol: string
  side: Side
  orderType: OrderType
  product: ProductType
  qty: number
  /** Execution price for executed orders */
  price: number | null
  limitPrice?: number
  triggerPrice?: number
  status: OrderStatus
  createdAt: string
  executedAt?: string
  /** Dataset session the order is attributed to */
  sessionDate: string
  charges: ChargeBreakdown
  stopLoss?: number
  target?: number
  rationale?: string
  lessons?: string
  analysis?: AnalysisSnapshot
  /** News visible at decision time */
  newsIds: string[]
  seeded?: boolean
  /** Idempotency key the order was submitted with */
  clientOrderId?: string
  /** Which price the server used for the fill */
  priceBasis?: string
  rejectReason?: string
  chargeProfile?: string
}

export type BrokerageRule = { mode: 'flat' | 'percent' | 'zero'; flat: number; percent: number; cap: number }

export interface ChargeConfig {
  profileName: string
  exchange: Exchange
  brokerage: { CNC: BrokerageRule; MIS: BrokerageRule }
  /** Percentages are % of turnover (0.1 means 0.1%) */
  sttDeliveryPct: number
  sttIntradaySellPct: number
  exchangeTxnPct: { NSE: number; BSE: number }
  sebiPerCrore: number
  stampDeliveryBuyPct: number
  stampIntradayBuyPct: number
  gstPct: number
  dpChargePerScrip: number
  lastReviewed: string
}

/** US equities: broker commission plus regulatory fees on sells (SEC fee, FINRA TAF). */
export interface UsChargeConfig {
  market: 'US'
  profileName: string
  commissionPerOrder: number
  commissionPerShare: number
  /** Minimum commission when a commission applies */
  commissionMin: number
  /** SEC Section 31 fee, $ per $1,000,000 of sell value */
  secFeePerMillion: number
  /** FINRA Trading Activity Fee, $ per share sold */
  tafPerShare: number
  /** FINRA TAF cap per trade ($) */
  tafMax: number
  lastReviewed: string
}

export type AnyChargeConfig = ChargeConfig | UsChargeConfig

export interface RiskThresholds {
  maxPositionPct: number
  maxSectorPct: number
  maxRiskPerTradePct: number
  maxPortfolioDrawdownPct: number
}
