// Technical indicators. Every output value at index i uses only inputs at indices <= i.

export function sma(values: number[], period: number): number[] {
  const out = new Array<number>(values.length).fill(NaN)
  let sum = 0
  for (let i = 0; i < values.length; i++) {
    sum += values[i]
    if (i >= period) sum -= values[i - period]
    if (i >= period - 1) out[i] = sum / period
  }
  return out
}

export function ema(values: number[], period: number): number[] {
  const out = new Array<number>(values.length).fill(NaN)
  const k = 2 / (period + 1)
  let prev = NaN
  for (let i = 0; i < values.length; i++) {
    if (i === period - 1) {
      let s = 0
      for (let j = 0; j < period; j++) s += values[j]
      prev = s / period
      out[i] = prev
    } else if (i >= period) {
      prev = values[i] * k + prev * (1 - k)
      out[i] = prev
    }
  }
  return out
}

/** Wilder's RSI */
export function rsi(values: number[], period = 14): number[] {
  const out = new Array<number>(values.length).fill(NaN)
  let gain = 0
  let loss = 0
  for (let i = 1; i < values.length; i++) {
    const ch = values[i] - values[i - 1]
    const g = Math.max(ch, 0)
    const l = Math.max(-ch, 0)
    if (i <= period) {
      gain += g
      loss += l
      if (i === period) {
        gain /= period
        loss /= period
        out[i] = loss === 0 ? 100 : 100 - 100 / (1 + gain / loss)
      }
    } else {
      gain = (gain * (period - 1) + g) / period
      loss = (loss * (period - 1) + l) / period
      out[i] = loss === 0 ? 100 : 100 - 100 / (1 + gain / loss)
    }
  }
  return out
}

export function macd(values: number[], fast = 12, slow = 26, signal = 9) {
  const f = ema(values, fast)
  const s = ema(values, slow)
  const line = values.map((_, i) => f[i] - s[i])
  const firstValid = line.findIndex((v) => Number.isFinite(v))
  const sig = new Array<number>(values.length).fill(NaN)
  if (firstValid >= 0) {
    const e = ema(line.slice(firstValid), signal)
    e.forEach((v, j) => (sig[firstValid + j] = v))
  }
  const hist = line.map((v, i) => v - sig[i])
  return { line, signal: sig, hist }
}

/** Rolling population standard deviation of the last `period` values. */
export function rollingStd(values: number[], period: number): number[] {
  const out = new Array<number>(values.length).fill(NaN)
  for (let i = period - 1; i < values.length; i++) {
    let s = 0
    let s2 = 0
    for (let j = i - period + 1; j <= i; j++) {
      s += values[j]
      s2 += values[j] * values[j]
    }
    const m = s / period
    out[i] = Math.sqrt(Math.max(0, s2 / period - m * m))
  }
  return out
}

/** Bollinger bands: SMA(period) ± k·σ. */
export function bollinger(values: number[], period = 20, k = 2) {
  const mid = sma(values, period)
  const sd = rollingStd(values, period)
  return { mid, upper: mid.map((m, i) => m + k * sd[i]), lower: mid.map((m, i) => m - k * sd[i]) }
}

/** Highest value over the `period` bars *before* i (excludes bar i). */
export function priorHighest(values: number[], period: number): number[] {
  const out = new Array<number>(values.length).fill(NaN)
  for (let i = period; i < values.length; i++) {
    let m = -Infinity
    for (let j = i - period; j < i; j++) m = Math.max(m, values[j])
    out[i] = m
  }
  return out
}

/** Lowest value over the `period` bars *before* i (excludes bar i). */
export function priorLowest(values: number[], period: number): number[] {
  const out = new Array<number>(values.length).fill(NaN)
  for (let i = period; i < values.length; i++) {
    let m = Infinity
    for (let j = i - period; j < i; j++) m = Math.min(m, values[j])
    out[i] = m
  }
  return out
}

function trueRange(highs: number[], lows: number[], closes: number[]) {
  return highs.map((h, i) => (i === 0 ? h - lows[i] : Math.max(h - lows[i], Math.abs(h - closes[i - 1]), Math.abs(lows[i] - closes[i - 1]))))
}

/** Wilder smoothing (RMA), seeded with the simple average of the first `period` values. */
function rma(values: number[], period: number, start = 0): number[] {
  const out = new Array<number>(values.length).fill(NaN)
  if (values.length < start + period) return out
  let s = 0
  for (let j = start; j < start + period; j++) s += values[j]
  let prev = s / period
  out[start + period - 1] = prev
  for (let i = start + period; i < values.length; i++) {
    prev = (prev * (period - 1) + values[i]) / period
    out[i] = prev
  }
  return out
}

/** Average True Range (Wilder). */
export function atr(highs: number[], lows: number[], closes: number[], period = 14): number[] {
  return rma(trueRange(highs, lows, closes), period)
}

/** ADX with +DI / −DI (Wilder). */
export function adx(highs: number[], lows: number[], closes: number[], period = 14) {
  const n = closes.length
  const plusDM = new Array<number>(n).fill(0)
  const minusDM = new Array<number>(n).fill(0)
  for (let i = 1; i < n; i++) {
    const up = highs[i] - highs[i - 1]
    const down = lows[i - 1] - lows[i]
    plusDM[i] = up > down && up > 0 ? up : 0
    minusDM[i] = down > up && down > 0 ? down : 0
  }
  const tr = rma(trueRange(highs, lows, closes), period, 1)
  const pdm = rma(plusDM, period, 1)
  const mdm = rma(minusDM, period, 1)
  const plusDI = tr.map((t, i) => (t ? (100 * pdm[i]) / t : NaN))
  const minusDI = tr.map((t, i) => (t ? (100 * mdm[i]) / t : NaN))
  const dx = plusDI.map((p, i) => {
    const s = p + minusDI[i]
    return s ? (100 * Math.abs(p - minusDI[i])) / s : NaN
  })
  const first = dx.findIndex((v) => Number.isFinite(v))
  const adxLine = first >= 0 ? rma(dx, period, first) : new Array<number>(n).fill(NaN)
  return { adx: adxLine, plusDI, minusDI }
}

/** Slow stochastic: %K = SMA(raw %K, smooth), %D = SMA(%K, 3). */
export function stochastic(highs: number[], lows: number[], closes: number[], period = 14, smooth = 3) {
  const raw = closes.map((c, i) => {
    if (i < period - 1) return NaN
    let hi = -Infinity
    let lo = Infinity
    for (let j = i - period + 1; j <= i; j++) {
      hi = Math.max(hi, highs[j])
      lo = Math.min(lo, lows[j])
    }
    return hi === lo ? 50 : ((c - lo) / (hi - lo)) * 100
  })
  const smoothNaN = (xs: number[], p: number) => {
    const first = xs.findIndex((v) => Number.isFinite(v))
    const out = new Array<number>(xs.length).fill(NaN)
    if (first < 0) return out
    sma(xs.slice(first), p).forEach((v, j) => (out[first + j] = v))
    return out
  }
  const k = smoothNaN(raw, smooth)
  return { k, d: smoothNaN(k, 3) }
}

/** Rate of change over `period` bars, as a fraction (0.05 = +5%). */
export function roc(values: number[], period: number): number[] {
  return values.map((v, i) => (i >= period ? v / values[i - period] - 1 : NaN))
}

/** Supertrend direction: +1 up-trend, −1 down-trend (NaN during warm-up). */
export function supertrend(highs: number[], lows: number[], closes: number[], period = 10, mult = 3) {
  const a = atr(highs, lows, closes, period)
  const n = closes.length
  const dir = new Array<number>(n).fill(NaN)
  let upper = NaN
  let lower = NaN
  for (let i = 0; i < n; i++) {
    if (!Number.isFinite(a[i])) continue
    const mid = (highs[i] + lows[i]) / 2
    const bu = mid + mult * a[i]
    const bl = mid - mult * a[i]
    const prevUpper = upper
    const prevLower = lower
    upper = Number.isFinite(prevUpper) && bu > prevUpper && closes[i - 1] <= prevUpper ? prevUpper : bu
    lower = Number.isFinite(prevLower) && bl < prevLower && closes[i - 1] >= prevLower ? prevLower : bl
    const prevDir = Number.isFinite(dir[i - 1]) ? dir[i - 1] : 1
    dir[i] = prevDir === 1 ? (closes[i] < lower ? -1 : 1) : closes[i] > upper ? 1 : -1
  }
  return dir
}

export function logReturns(closes: number[]) {
  const out: number[] = []
  for (let i = 1; i < closes.length; i++) out.push(Math.log(closes[i] / closes[i - 1]))
  return out
}

/** Annualised volatility of the trailing `window` daily log returns ending at i. */
export function rollingVol(closes: number[], i: number, window: number) {
  if (i < window) return NaN
  let s = 0
  let s2 = 0
  for (let j = i - window + 1; j <= i; j++) {
    const r = Math.log(closes[j] / closes[j - 1])
    s += r
    s2 += r * r
  }
  const m = s / window
  return Math.sqrt(Math.max(0, s2 / window - m * m)) * Math.sqrt(252)
}

export function maxDrawdown(values: number[]) {
  let peak = -Infinity
  let mdd = 0
  for (const v of values) {
    peak = Math.max(peak, v)
    mdd = Math.min(mdd, v / peak - 1)
  }
  return mdd
}
