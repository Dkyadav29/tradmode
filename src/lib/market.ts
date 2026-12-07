// The market the app is currently showing (India or US). Formatting, calendar and
// charge helpers read from here so every screen follows the top-bar toggle.

export type MarketCode = 'IN' | 'US'

export interface MarketInfo {
  code: MarketCode
  name: string
  flag: string
  exchanges: string
  currency: 'INR' | 'USD'
  currencySymbol: string
  locale: string
  timezone: string
  tzLabel: string
  preOpen: string
  open: string
  close: string
  benchmark: string
  benchmarkName: string
  /** Intraday product (MIS) exists only in Indian markets */
  hasIntraday: boolean
  defaultSymbol: string
  /** Minimum price increment */
  tick: number
}

export const MARKETS: Record<MarketCode, MarketInfo> = {
  IN: {
    code: 'IN', name: 'India', flag: '🇮🇳', exchanges: 'NSE · BSE', currency: 'INR', currencySymbol: '₹', locale: 'en-IN',
    timezone: 'Asia/Kolkata', tzLabel: 'IST', preOpen: '09:00', open: '09:15', close: '15:30',
    benchmark: 'NIFTY50', benchmarkName: 'NIFTY 50', hasIntraday: true, defaultSymbol: 'RELIANCE', tick: 0.05,
  },
  US: {
    code: 'US', name: 'United States', flag: '🇺🇸', exchanges: 'NYSE · Nasdaq', currency: 'USD', currencySymbol: '$', locale: 'en-US',
    timezone: 'America/New_York', tzLabel: 'ET', preOpen: '04:00', open: '09:30', close: '16:00',
    benchmark: 'SPX', benchmarkName: 'S&P 500', hasIntraday: false, defaultSymbol: 'AAPL', tick: 0.01,
  },
}

let current: MarketCode = 'IN'

export const currentMarket = () => current
export const marketInfo = () => MARKETS[current]
export const cur = () => MARKETS[current].currencySymbol
/** Round a price to the market's tick size */
export const toTick = (p: number) => {
  const t = MARKETS[current].tick
  return Math.round(Math.round(p / t) * t * 100) / 100
}

export function setCurrentMarket(m: MarketCode) {
  current = MARKETS[m] ? m : 'IN'
}
