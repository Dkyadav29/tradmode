// Generates backend/apps/trading/tests/fixtures/parity.json by running the
// frontend's own charge and ledger code (src/lib/charges.ts, src/lib/portfolio.ts)
// over 500 random trade sequences. The Django test suite replays the same inputs
// through the Python port and requires identical results.
//
//   npm run parity:fixtures

import { writeFileSync, mkdirSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { gzipSync } from 'node:zlib'
import type { AnyChargeConfig, BrokerageRule, ChargeConfig, Order, ProductType, Side, UsChargeConfig } from '../../src/types'
import { DEFAULT_CHARGE_CONFIG, US_DEFAULT_CHARGE_CONFIG, computeCharges } from '../../src/lib/charges'
import { derivePortfolio } from '../../src/lib/portfolio'
import { mulberry32 } from '../../src/lib/random'

const SEQUENCES = 500
const US_SEQUENCES = 200
const rng = mulberry32(20261108)
const pick = <T,>(xs: T[]) => xs[Math.floor(rng() * xs.length)]
const round2 = (x: number) => Math.round(x * 100) / 100

function randomRule(): BrokerageRule {
  return { mode: pick(['zero', 'flat', 'percent'] as const), flat: round2(rng() * 40), percent: Math.round(rng() * 1000) / 10000, cap: pick([0, 20, round2(rng() * 50)]) }
}

function randomConfig(i: number): ChargeConfig {
  if (i % 5 === 0) return DEFAULT_CHARGE_CONFIG
  return {
    ...DEFAULT_CHARGE_CONFIG,
    profileName: `random-${i}`,
    exchange: pick(['NSE', 'BSE'] as const),
    brokerage: { CNC: randomRule(), MIS: randomRule() },
    sttDeliveryPct: Math.round(rng() * 2000) / 10000,
    sttIntradaySellPct: Math.round(rng() * 500) / 10000,
    exchangeTxnPct: { NSE: Math.round(rng() * 500) / 100000, BSE: Math.round(rng() * 500) / 100000 },
    sebiPerCrore: Math.round(rng() * 2000) / 100,
    stampDeliveryBuyPct: Math.round(rng() * 300) / 10000,
    stampIntradayBuyPct: Math.round(rng() * 100) / 10000,
    gstPct: pick([18, 12, 0, 28]),
    dpChargePerScrip: round2(rng() * 30),
  }
}

function randomUsConfig(i: number): UsChargeConfig {
  if (i % 5 === 0) return US_DEFAULT_CHARGE_CONFIG
  return {
    ...US_DEFAULT_CHARGE_CONFIG,
    profileName: `us-random-${i}`,
    commissionPerOrder: pick([0, 0, 1, 4.95, round2(rng() * 10)]),
    commissionPerShare: pick([0, 0.005, Math.round(rng() * 100) / 10000]),
    commissionMin: pick([0, 1, round2(rng() * 5)]),
    secFeePerMillion: round2(rng() * 60),
    tafPerShare: Math.round(rng() * 300) / 1_000_000,
    tafMax: round2(rng() * 10),
  }
}

const SYMBOLS = ['AAA', 'BBB', 'CCC', 'DDD']
const out = []
for (let s = 0; s < SEQUENCES + US_SEQUENCES; s++) {
  const us = s >= SEQUENCES
  const cfg: AnyChargeConfig = us ? randomUsConfig(s) : randomConfig(s)
  const initialCash = pick([100000, 500000, 1000000, 2500000])
  const held = new Map<string, number>()
  const orders: Order[] = []
  const n = 3 + Math.floor(rng() * 40)
  let day = 0
  for (let k = 0; k < n; k++) {
    if (rng() < 0.6) day += 1 + Math.floor(rng() * 4)
    const symbol = pick(SYMBOLS)
    const product: ProductType = us || rng() < 0.7 ? 'CNC' : 'MIS'
    const key = `${symbol}|${product}`
    const have = held.get(key) ?? 0
    const side: Side = have > 0 && rng() < 0.45 ? 'SELL' : 'BUY'
    const qty = side === 'SELL' ? 1 + Math.floor(rng() * have) : 1 + Math.floor(rng() * 300)
    const price = round2(20 + rng() * 4000)
    held.set(key, have + (side === 'BUY' ? qty : -qty))
    const date = new Date(Date.UTC(2025, 0, 1 + day)).toISOString().slice(0, 10)
    const executedAt = `${date}T${String(9 + Math.floor(rng() * 6)).padStart(2, '0')}:${String(Math.floor(rng() * 60)).padStart(2, '0')}:00+05:30`
    orders.push({
      id: `o${s}_${k}`, symbol, side, orderType: 'MARKET', product, qty, price, status: 'EXECUTED',
      createdAt: executedAt, executedAt, sessionDate: date, charges: computeCharges(cfg, { side, product, qty, price }), newsIds: [],
    })
  }
  const pf = derivePortfolio(orders, initialCash)
  out.push({
    cfg,
    initialCash,
    orders,
    expected: {
      ...pf,
      positions: pf.positions.map(({ orders: os, ...p }) => ({ ...p, orderIds: os.map((o) => o.id) })),
    },
  })
}

const target = resolve(process.cwd(), 'backend/apps/trading/tests/fixtures/parity.json.gz')
mkdirSync(dirname(target), { recursive: true })
writeFileSync(target, gzipSync(JSON.stringify(out), { level: 9 }))
console.log(`Wrote ${out.length} sequences (${out.reduce((a, x) => a + x.orders.length, 0)} orders) to ${target}`)
