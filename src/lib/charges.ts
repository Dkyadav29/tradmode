// Indian equity transaction-charge estimator. All rates come from a user-editable
// ChargeConfig; the defaults are illustrative and must be validated against the
// broker's current schedule and prevailing regulations before relying on them.

import type { AnyChargeConfig, ChargeBreakdown, ChargeConfig, Exchange, ProductType, Side, UsChargeConfig } from '@/types'
import type { MarketCode } from './market'

export const DEFAULT_CHARGE_CONFIG: ChargeConfig = {
  profileName: 'Example discount broker',
  exchange: 'NSE',
  brokerage: {
    CNC: { mode: 'zero', flat: 20, percent: 0.1, cap: 20 },
    MIS: { mode: 'percent', flat: 20, percent: 0.03, cap: 20 },
  },
  sttDeliveryPct: 0.1,
  sttIntradaySellPct: 0.025,
  exchangeTxnPct: { NSE: 0.00297, BSE: 0.00375 },
  sebiPerCrore: 10,
  stampDeliveryBuyPct: 0.015,
  stampIntradayBuyPct: 0.003,
  gstPct: 18,
  dpChargePerScrip: 15.34,
  lastReviewed: 'Statutory rates as published; broker/DP charges assumed, unverified (2026-12-02)',
}

const r2 = (v: number) => Math.round(v * 100) / 100

export interface ChargeInput {
  side: Side
  product: ProductType
  qty: number
  price: number
  exchange?: Exchange
}

export const US_DEFAULT_CHARGE_CONFIG: UsChargeConfig = {
  market: 'US',
  profileName: 'Commission-free US broker (example)',
  commissionPerOrder: 0,
  commissionPerShare: 0,
  commissionMin: 0,
  secFeePerMillion: 27.8,
  tafPerShare: 0.000166,
  tafMax: 8.3,
  lastReviewed: 'Unverified example values',
}

/** Round up to the next cent (same expression as ceil_cent in charges.py). */
const ceilCent = (v: number) => (v > 0 ? Math.ceil(v * 100 - 1e-9) / 100 : 0)

export const isUsConfig =(cfg: AnyChargeConfig): cfg is UsChargeConfig => (cfg as UsChargeConfig).market === 'US'

/** US equities: commission + SEC fee and FINRA TAF on sells. Mirrors compute_charges_us in backend/apps/trading/charges.py. */
export function computeChargesUS(cfg: UsChargeConfig, side: Side, qty: number, price: number): ChargeBreakdown {
  const turnover = Math.max(0, qty * price)
  if (!turnover) return { turnover: 0, brokerage: 0, exchangeTxn: 0, stt: 0, sebi: 0, stampDuty: 0, gst: 0, dp: 0, total: 0 }
  let commission = cfg.commissionPerOrder + cfg.commissionPerShare * qty
  if (commission > 0) commission = Math.max(commission, cfg.commissionMin)
  const sec = side === 'SELL' ? (turnover * cfg.secFeePerMillion) / 1e6 : 0
  const taf = side === 'SELL' ? Math.min(qty * cfg.tafPerShare, cfg.tafMax) : 0
  // Regulatory fees are rounded *up* to the next cent, as brokers pass them through.
  const parts = { brokerage: r2(commission), exchangeTxn: ceilCent(taf), stt: 0, sebi: ceilCent(sec), stampDuty: 0, gst: 0, dp: 0 }
  const total = r2(Object.values(parts).reduce((a, b) => a + b, 0))
  return { turnover: r2(turnover), ...parts, total }
}

export function computeCharges(cfg: AnyChargeConfig, input: ChargeInput): ChargeBreakdown {
  if (isUsConfig(cfg)) return computeChargesUS(cfg, input.side, input.qty, input.price)
  return computeChargesIN(cfg, input)
}

function computeChargesIN(cfg: ChargeConfig, { side, product, qty, price, exchange }: ChargeInput): ChargeBreakdown {
  const turnover = Math.max(0, qty * price)
  if (!turnover) return { turnover: 0, brokerage: 0, exchangeTxn: 0, stt: 0, sebi: 0, stampDuty: 0, gst: 0, dp: 0, total: 0 }
  const rule = cfg.brokerage[product]
  const brokerage =
    rule.mode === 'zero' ? 0 : rule.mode === 'flat' ? rule.flat : rule.cap > 0 ? Math.min((turnover * rule.percent) / 100, rule.cap) : (turnover * rule.percent) / 100
  const stt = product === 'CNC' ? (turnover * cfg.sttDeliveryPct) / 100 : side === 'SELL' ? (turnover * cfg.sttIntradaySellPct) / 100 : 0
  const exchangeTxn = (turnover * cfg.exchangeTxnPct[exchange ?? cfg.exchange]) / 100
  const sebi = (turnover * cfg.sebiPerCrore) / 1e7
  const stampDuty = side === 'BUY' ? (turnover * (product === 'CNC' ? cfg.stampDeliveryBuyPct : cfg.stampIntradayBuyPct)) / 100 : 0
  const gst = ((brokerage + exchangeTxn + sebi) * cfg.gstPct) / 100
  const dp = product === 'CNC' && side === 'SELL' ? cfg.dpChargePerScrip : 0
  const parts = { brokerage: r2(brokerage), exchangeTxn: r2(exchangeTxn), stt: r2(stt), sebi: r2(sebi), stampDuty: r2(stampDuty), gst: r2(gst), dp: r2(dp) }
  const total = r2(Object.values(parts).reduce((a, b) => a + b, 0))
  return { turnover: r2(turnover), ...parts, total }
}

export function addCharges(a: ChargeBreakdown, b: ChargeBreakdown): ChargeBreakdown {
  return {
    turnover: r2(a.turnover + b.turnover),
    brokerage: r2(a.brokerage + b.brokerage),
    exchangeTxn: r2(a.exchangeTxn + b.exchangeTxn),
    stt: r2(a.stt + b.stt),
    sebi: r2(a.sebi + b.sebi),
    stampDuty: r2(a.stampDuty + b.stampDuty),
    gst: r2(a.gst + b.gst),
    dp: r2(a.dp + b.dp),
    total: r2(a.total + b.total),
  }
}

export interface RoundTrip {
  buy: ChargeBreakdown
  sell: ChargeBreakdown
  grossBuy: number
  grossSell: number
  grossPnl: number
  totalCharges: number
  netPnl: number
}

export function roundTrip(cfg: AnyChargeConfig, product: ProductType, qty: number, buyPrice: number, sellPrice: number): RoundTrip {
  const buy = computeCharges(cfg, { side: 'BUY', product, qty, price: buyPrice })
  const sell = computeCharges(cfg, { side: 'SELL', product, qty, price: sellPrice })
  const grossBuy = qty * buyPrice
  const grossSell = qty * sellPrice
  const totalCharges = r2(buy.total + sell.total)
  return { buy, sell, grossBuy, grossSell, grossPnl: grossSell - grossBuy, totalCharges, netPnl: grossSell - grossBuy - totalCharges }
}

/** Sell price at which a round trip nets zero after charges (bisection; charges are piecewise-linear). */
export function breakevenPrice(cfg: AnyChargeConfig, product: ProductType, qty: number, buyPrice: number) {
  if (qty <= 0 || buyPrice <= 0) return NaN
  let lo = buyPrice
  let hi = buyPrice * 1.2 + 100 / qty
  for (let i = 0; i < 50; i++) {
    const mid = (lo + hi) / 2
    if (roundTrip(cfg, product, qty, buyPrice, mid).netPnl < 0) lo = mid
    else hi = mid
  }
  return hi
}

export type ChargeLabel = { key: keyof Omit<ChargeBreakdown, 'turnover' | 'total'>; label: string; hint: string }

export const US_CHARGE_LABELS: ChargeLabel[] = [
  { key: 'brokerage', label: 'Commission', hint: 'Per configured broker profile' },
  { key: 'sebi', label: 'SEC fee', hint: 'Section 31 fee on sell value' },
  { key: 'exchangeTxn', label: 'FINRA TAF', hint: 'Trading activity fee per share sold (capped)' },
]

/** Charge line items for a market. */
export const chargeLabels = (market: MarketCode): ChargeLabel[] => (market === 'US' ? US_CHARGE_LABELS : CHARGE_LABELS)

export const CHARGE_LABELS: ChargeLabel[] = [
  { key: 'brokerage', label: 'Brokerage', hint: 'Per configured broker profile' },
  { key: 'exchangeTxn', label: 'Exchange transaction charges', hint: '% of turnover, by exchange' },
  { key: 'stt', label: 'Securities transaction tax (STT)', hint: 'Delivery: both sides · Intraday: sell side' },
  { key: 'gst', label: 'GST', hint: 'On brokerage + exchange + SEBI charges' },
  { key: 'sebi', label: 'SEBI turnover fees', hint: 'Per crore of turnover' },
  { key: 'stampDuty', label: 'Stamp duty', hint: 'Buy side only' },
  { key: 'dp', label: 'Other fees (DP charge)', hint: 'Delivery sell, per scrip' },
]
