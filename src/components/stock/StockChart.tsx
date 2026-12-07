import { useEffect, useMemo, useRef, useState, type ButtonHTMLAttributes } from 'react'
import {
  createChart, CrosshairMode, LineStyle,
  type IChartApi, type ISeriesApi, type IPriceLine, type SeriesMarker, type Time, type LogicalRange, type MouseEventParams,
} from 'lightweight-charts'
import { Crosshair, Eraser, Magnet, Minus, TrendingUp } from 'lucide-react'
import type { Candle } from '@/types'
import { ema, macd, rsi, sma } from '@/lib/indicators'
import { chartColors } from '@/lib/chartTheme'
import { cn, fmtCompact, fmtNum, fmtPct, toneClass } from '@/lib/utils'
import { useAppStore, type Indicators } from '@/store/useAppStore'
import { marketInfo } from '@/lib/market'

export interface ChartPriceLine {
  price: number
  title: string
  tone: 'primary' | 'up' | 'down' | 'warn' | 'ai'
  dashed?: boolean
}

export interface ChartMarker {
  /** Session date (YYYY-MM-DD) */
  date: string
  text: string
  side?: 'BUY' | 'SELL'
  /** News markers are drawn as circles coloured by sentiment */
  sentiment?: 'positive' | 'neutral' | 'negative'
}

interface Props {
  candles: Candle[]
  /** Leading bars used only to warm up indicators; not displayed */
  warmup?: number
  intraday?: boolean
  indicators?: Indicators
  priceLines?: ChartPriceLine[]
  markers?: ChartMarker[]
  onSelect?: (c: Candle, prev: Candle | undefined) => void
  height?: number
  showTools?: boolean
  className?: string
  /** Forecast cone drawn after the last daily bar (daily charts only) */
  forecast?: ForecastPoint[]
}

export interface ForecastPoint {
  date: string
  mid: number
  lo: number
  hi: number
}

type Tool = 'none' | 'hline' | 'trend'
const DEFAULT_IND: Indicators = { sma: false, ema: false, rsi: false, macd: false, volume: true }
const t = (c: Candle) => c.time as Time
const PRICE_SCALE_WIDTH = 72

function fmtTime(time: Candle['time']) {
  if (typeof time === 'string') return time
  const d = new Date(time * 1000)
  return `${d.toISOString().slice(0, 10)} ${d.toISOString().slice(11, 16)} ${marketInfo().tzLabel}`
}

function baseOptions(height: number) {
  const c = chartColors()
  return {
    height,
    autoSize: true,
    layout: { background: { color: c.bg }, textColor: c.text, fontFamily: 'Inter, system-ui, sans-serif', fontSize: 11 },
    grid: { vertLines: { color: c.grid }, horzLines: { color: c.grid } },
    rightPriceScale: { borderColor: c.border, minimumWidth: PRICE_SCALE_WIDTH },
    timeScale: { borderColor: c.border, rightOffset: 4, minBarSpacing: 0.5 },
    crosshair: { mode: CrosshairMode.Normal },
    localization: { priceFormatter: (p: number) => fmtNum(p) },
  }
}

export function StockChart({ candles, warmup = 0, intraday = false, indicators = DEFAULT_IND, priceLines = [], markers = [], onSelect, height = 420, showTools = true, className, forecast }: Props) {
  const theme = useAppStore((s) => s.theme)
  const mainRef = useRef<HTMLDivElement>(null)
  const rsiRef = useRef<HTMLDivElement>(null)
  const macdRef = useRef<HTMLDivElement>(null)
  const chart = useRef<IChartApi | null>(null)
  const series = useRef<{ candle?: ISeriesApi<'Candlestick'>; vol?: ISeriesApi<'Histogram'>; sma20?: ISeriesApi<'Line'>; sma50?: ISeriesApi<'Line'>; ema20?: ISeriesApi<'Line'>; fcMid?: ISeriesApi<'Line'>; fcLo?: ISeriesApi<'Line'>; fcHi?: ISeriesApi<'Line'> }>({})
  const sub = useRef<{ rsi?: IChartApi; macd?: IChartApi }>({})
  const priceLineRefs = useRef<IPriceLine[]>([])
  const drawings = useRef<{ lines: IPriceLine[]; trends: ISeriesApi<'Line'>[] }>({ lines: [], trends: [] })
  const pending = useRef<{ time: Time; price: number } | null>(null)
  const [hover, setHover] = useState<Candle | null>(null)
  const [tool, setTool] = useState<Tool>('none')
  const [magnet, setMagnet] = useState(false)
  const [drawCount, setDrawCount] = useState(0)
  const rendered = useRef<{ key: string; first: string; len: number } | null>(null)
  const subSeries = useRef<{ rsi?: ISeriesApi<'Line'>; hist?: ISeriesApi<'Histogram'>; macd?: ISeriesApi<'Line'>; signal?: ISeriesApi<'Line'> }>({})
  const toolRef = useRef<Tool>('none')
  toolRef.current = tool
  const onSelectRef = useRef(onSelect)
  onSelectRef.current = onSelect

  const visible = useMemo(() => candles.slice(warmup), [candles, warmup])
  const byTime = useMemo(() => new Map(visible.map((c, i) => [String(c.time), i])), [visible])
  const visibleRef = useRef(visible)
  visibleRef.current = visible
  const byTimeRef = useRef(byTime)
  byTimeRef.current = byTime

  const ind = useMemo(() => {
    const closes = candles.map((c) => c.close)
    const cut = <T,>(xs: T[]) => xs.slice(warmup)
    const m = macd(closes)
    return { sma20: cut(sma(closes, 20)), sma50: cut(sma(closes, 50)), ema20: cut(ema(closes, 20)), rsi: cut(rsi(closes, 14)), macdLine: cut(m.line), macdSignal: cut(m.signal), macdHist: cut(m.hist) }
  }, [candles, warmup])

  // Create main chart (recreated on theme change so every color token is refreshed).
  useEffect(() => {
    if (!mainRef.current) return
    const c = chartColors()
    const ch = createChart(mainRef.current, { ...baseOptions(height), timeScale: { ...baseOptions(height).timeScale, timeVisible: intraday, secondsVisible: false } })
    const candle = ch.addCandlestickSeries({ upColor: c.up, downColor: c.down, borderUpColor: c.up, borderDownColor: c.down, wickUpColor: c.up, wickDownColor: c.down })
    const vol = ch.addHistogramSeries({ priceScaleId: 'vol', priceFormat: { type: 'volume' }, lastValueVisible: false, priceLineVisible: false })
    ch.priceScale('vol').applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } })
    candle.priceScale().applyOptions({ scaleMargins: { top: 0.06, bottom: 0.22 } })
    const line = (color: string) => ch.addLineSeries({ color, lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false })
    const fc = (style: LineStyle, width: 1 | 2, title: string) =>
      ch.addLineSeries({ color: c.ai, lineWidth: width, lineStyle: style, priceLineVisible: false, lastValueVisible: true, crosshairMarkerVisible: true, title })
    series.current = { candle, vol, sma20: line(c.warn), sma50: line(c.primary), ema20: line(c.ai), fcMid: fc(LineStyle.Dashed, 2, 'Median'), fcHi: fc(LineStyle.Dotted, 1, 'High 90%'), fcLo: fc(LineStyle.Dotted, 1, 'Low 10%') }
    chart.current = ch
    rendered.current = null
    drawings.current = { lines: [], trends: [] }
    setDrawCount(0)

    const onMove = (p: MouseEventParams) => {
      const d = p.time !== undefined ? (p.seriesData.get(candle) as { open: number } | undefined) : undefined
      if (!d) return setHover(null)
      const i = byTimeRef.current.get(String(p.time))
      setHover(i !== undefined ? visibleRef.current[i] : null)
    }
    const onClick = (p: MouseEventParams) => {
      if (!p.point || p.time === undefined) return
      const price = candle.coordinateToPrice(p.point.y)
      if (toolRef.current === 'hline' && price !== null) {
        drawings.current.lines.push(candle.createPriceLine({ price, color: chartColors().fg, lineWidth: 1, lineStyle: LineStyle.Dotted, axisLabelVisible: true, title: 'H-line' }))
        setDrawCount((n) => n + 1)
        return
      }
      if (toolRef.current === 'trend' && price !== null) {
        if (!pending.current) {
          pending.current = { time: p.time, price }
          return
        }
        const a = pending.current
        pending.current = null
        if (a.time === p.time) return
        const pts = [a, { time: p.time, price }].sort((x, y) => (String(x.time) < String(y.time) ? -1 : 1))
        const s = ch.addLineSeries({ color: chartColors().ai, lineWidth: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false })
        s.setData(pts.map((q) => ({ time: q.time, value: q.price })))
        drawings.current.trends.push(s)
        setDrawCount((n) => n + 1)
        return
      }
      const i = byTimeRef.current.get(String(p.time))
      if (i !== undefined) onSelectRef.current?.(visibleRef.current[i], visibleRef.current[i - 1])
    }
    ch.subscribeCrosshairMove(onMove)
    ch.subscribeClick(onClick)
    return () => {
      ch.unsubscribeCrosshairMove(onMove)
      ch.unsubscribeClick(onClick)
      ch.remove()
      chart.current = null
      priceLineRefs.current = []
    }
  }, [theme, height, intraday])

  // Data + overlays. Live ticks only move the last candle (or add one): update it in place so the
  // user's zoom/scroll is kept; anything else (new symbol, timeframe, indicators) redraws fully.
  useEffect(() => {
    const s = series.current
    if (!s.candle || !chart.current) return
    const c = chartColors()
    const n = visible.length
    const key = [indicators.volume, indicators.sma, indicators.ema, theme, height, intraday].join('|')
    const first = n ? String(t(visible[0])) : ''
    const prev = rendered.current
    if (prev && n > 1 && prev.key === key && prev.first === first && (n === prev.len || n === prev.len + 1)) {
      for (const i of n === prev.len ? [n - 1] : [n - 2, n - 1]) {
        const k = visible[i]
        const time = t(k)
        s.candle.update({ time, open: k.open, high: k.high, low: k.low, close: k.close })
        if (indicators.volume) s.vol!.update({ time, value: k.volume, color: k.close >= k.open ? c.upSoft : c.downSoft })
        const line = (ser: ISeriesApi<'Line'> | undefined, xs: number[], on: boolean) => {
          if (on && ser && Number.isFinite(xs[i])) ser.update({ time, value: xs[i] })
        }
        line(s.sma20, ind.sma20, indicators.sma)
        line(s.sma50, ind.sma50, indicators.sma)
        line(s.ema20, ind.ema20, indicators.ema)
      }
    } else {
      s.candle.setData(visible.map((k) => ({ time: t(k), open: k.open, high: k.high, low: k.low, close: k.close })))
      s.vol!.setData(indicators.volume ? visible.map((k) => ({ time: t(k), value: k.volume, color: k.close >= k.open ? c.upSoft : c.downSoft })) : [])
      const lineData = (xs: number[], on: boolean) => (on ? visible.map((k, i) => (Number.isFinite(xs[i]) ? { time: t(k), value: xs[i] } : { time: t(k) })) : [])
      s.sma20!.setData(lineData(ind.sma20, indicators.sma))
      s.sma50!.setData(lineData(ind.sma50, indicators.sma))
      s.ema20!.setData(lineData(ind.ema20, indicators.ema))
      chart.current.timeScale().fitContent()
    }
    rendered.current = { key, first, len: n }
  }, [visible, ind, indicators.volume, indicators.sma, indicators.ema, theme, height, intraday])

  // Forecast cone: median path and 10–90% range after the last daily bar.
  useEffect(() => {
    const s = series.current
    if (!s.fcMid || !s.fcLo || !s.fcHi || !chart.current) return
    const pts = !intraday && forecast?.length ? forecast : []
    s.fcMid.setData(pts.map((p) => ({ time: p.date as Time, value: p.mid })))
    s.fcHi.setData(pts.map((p) => ({ time: p.date as Time, value: p.hi })))
    s.fcLo.setData(pts.map((p) => ({ time: p.date as Time, value: p.lo })))
    chart.current.timeScale().fitContent()
  }, [forecast, intraday, theme, height])

  // Trade markers. Intraday bars get the marker on the session's last bar.
  useEffect(() => {
    const s = series.current.candle
    if (!s) return
    const c = chartColors()
    const out: SeriesMarker<Time>[] = []
    for (const m of markers) {
      let time: Time | undefined
      if (!intraday) time = byTime.has(m.date) ? (m.date as Time) : undefined
      else {
        const bars = visible.filter((k) => new Date((k.time as number) * 1000).toISOString().slice(0, 10) === m.date)
        time = bars.length ? t(bars[bars.length - 1]) : undefined
      }
      if (time === undefined) continue
      if (m.side) out.push({ time, position: m.side === 'BUY' ? 'belowBar' : 'aboveBar', color: m.side === 'BUY' ? c.up : c.down, shape: m.side === 'BUY' ? 'arrowUp' : 'arrowDown', text: m.text })
      else out.push({ time, position: 'aboveBar', color: m.sentiment === 'positive' ? c.up : m.sentiment === 'negative' ? c.down : c.text, shape: 'circle', text: m.text })
    }
    out.sort((a, b) => (String(a.time) < String(b.time) ? -1 : String(a.time) > String(b.time) ? 1 : 0))
    s.setMarkers(out)
  }, [markers, byTime, visible, intraday, theme, height])

  // Order-ticket price lines (entry / target / stop)
  useEffect(() => {
    const s = series.current.candle
    if (!s) return
    priceLineRefs.current.forEach((l) => s.removePriceLine(l))
    const c = chartColors()
    priceLineRefs.current = priceLines
      .filter((l) => Number.isFinite(l.price) && l.price > 0)
      .map((l) => s.createPriceLine({ price: l.price, color: c[l.tone], lineWidth: 1, lineStyle: l.dashed ? LineStyle.Dashed : LineStyle.Solid, axisLabelVisible: true, title: l.title }))
  }, [priceLines, theme, height, intraday])

  useEffect(() => {
    chart.current?.applyOptions({ crosshair: { mode: magnet ? CrosshairMode.Magnet : CrosshairMode.Normal } })
  }, [magnet, theme])

  // Indicator sub-panes, time-synced with the main chart by logical range.
  useEffect(() => {
    const main = chart.current
    if (!main) return
    const c = chartColors()
    const make = (el: HTMLDivElement) => {
      // Attribution is shown once, on the main pane.
      const ch = createChart(el, { ...baseOptions(110), layout: { ...baseOptions(110).layout, attributionLogo: false }, timeScale: { ...baseOptions(110).timeScale, visible: false }, handleScroll: false, handleScale: false })
      return ch
    }
    if (indicators.rsi && rsiRef.current) {
      const ch = make(rsiRef.current)
      const l = ch.addLineSeries({ color: c.ai, lineWidth: 1, priceLineVisible: false })
      l.createPriceLine({ price: 70, color: c.down, lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: false, title: '70' })
      l.createPriceLine({ price: 30, color: c.up, lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: false, title: '30' })
      sub.current.rsi = ch
      subSeries.current.rsi = l
    }
    if (indicators.macd && macdRef.current) {
      const ch = make(macdRef.current)
      subSeries.current.hist = ch.addHistogramSeries({ priceLineVisible: false, lastValueVisible: false })
      subSeries.current.macd = ch.addLineSeries({ color: c.primary, lineWidth: 1, priceLineVisible: false })
      subSeries.current.signal = ch.addLineSeries({ color: c.warn, lineWidth: 1, priceLineVisible: false })
      sub.current.macd = ch
    }
    const sync = (r: LogicalRange | null) => {
      if (!r) return
      sub.current.rsi?.timeScale().setVisibleLogicalRange(r)
      sub.current.macd?.timeScale().setVisibleLogicalRange(r)
    }
    main.timeScale().subscribeVisibleLogicalRangeChange(sync)
    sync(main.timeScale().getVisibleLogicalRange())
    return () => {
      main.timeScale().unsubscribeVisibleLogicalRangeChange(sync)
      sub.current.rsi?.remove()
      sub.current.macd?.remove()
      sub.current = {}
      subSeries.current = {}
    }
  }, [indicators.rsi, indicators.macd, theme, height, intraday])

  // Indicator pane data (refreshed without recreating the panes).
  useEffect(() => {
    const ss = subSeries.current
    if (!ss.rsi && !ss.hist) return
    const c = chartColors()
    const ws = (xs: number[]) => visible.map((k, i) => (Number.isFinite(xs[i]) ? { time: t(k), value: xs[i] } : { time: t(k) }))
    ss.rsi?.setData(ws(ind.rsi))
    ss.hist?.setData(visible.map((k, i) => (Number.isFinite(ind.macdHist[i]) ? { time: t(k), value: ind.macdHist[i], color: ind.macdHist[i] >= 0 ? c.upSoft : c.downSoft } : { time: t(k) })))
    ss.macd?.setData(ws(ind.macdLine))
    ss.signal?.setData(ws(ind.macdSignal))
    const r = chart.current?.timeScale().getVisibleLogicalRange()
    if (r) {
      sub.current.rsi?.timeScale().setVisibleLogicalRange(r)
      sub.current.macd?.timeScale().setVisibleLogicalRange(r)
    }
  }, [visible, ind, indicators.rsi, indicators.macd, theme, height, intraday])

  const clearDrawings = () => {
    const s = series.current.candle
    drawings.current.lines.forEach((l) => s?.removePriceLine(l))
    drawings.current.trends.forEach((l) => chart.current?.removeSeries(l))
    drawings.current = { lines: [], trends: [] }
    pending.current = null
    setDrawCount(0)
  }

  const shown = hover ?? visible[visible.length - 1]
  const shownIdx = shown ? byTime.get(String(shown.time)) ?? -1 : -1
  const prevClose = shownIdx > 0 ? visible[shownIdx - 1].close : shown?.open
  const chg = shown && prevClose ? shown.close / prevClose - 1 : 0

  return (
    <div className={cn('relative', className)}>
      {shown && (
        <div className="pointer-events-none absolute left-2 top-1.5 z-10 flex flex-wrap items-center gap-x-2.5 gap-y-0.5 rounded bg-card/80 px-1.5 py-0.5 text-[11px] backdrop-blur-sm">
          <span className="text-muted-foreground">{fmtTime(shown.time)}</span>
          <span>O <span className="num">{fmtNum(shown.open)}</span></span>
          <span>H <span className="num">{fmtNum(shown.high)}</span></span>
          <span>L <span className="num">{fmtNum(shown.low)}</span></span>
          <span>C <span className="num">{fmtNum(shown.close)}</span></span>
          <span className={cn('num', toneClass(chg))}>{fmtPct(chg)}</span>
          <span className="text-muted-foreground">Vol <span className="num">{fmtCompact(shown.volume)}</span></span>
          {indicators.sma && <span className="text-warn">SMA20</span>}
          {indicators.sma && <span className="text-primary">SMA50</span>}
          {indicators.ema && <span className="text-ai">EMA20</span>}
        </div>
      )}
      {showTools && (
        <div className="absolute left-2 top-9 z-10 flex flex-col gap-0.5 rounded-md border bg-card/90 p-0.5 backdrop-blur-sm">
          <ToolBtn active={tool === 'none' && !magnet} title="Crosshair (click a candle to inspect)" onClick={() => { setTool('none'); setMagnet(false) }}><Crosshair /></ToolBtn>
          <ToolBtn active={magnet} title="Magnet crosshair (snaps to OHLC)" onClick={() => setMagnet((m) => !m)}><Magnet /></ToolBtn>
          <ToolBtn active={tool === 'hline'} title="Horizontal line: click on chart" onClick={() => setTool(tool === 'hline' ? 'none' : 'hline')}><Minus /></ToolBtn>
          <ToolBtn active={tool === 'trend'} title="Trend line: click two points" onClick={() => { pending.current = null; setTool(tool === 'trend' ? 'none' : 'trend') }}><TrendingUp /></ToolBtn>
          <ToolBtn title={`Clear drawings (${drawCount})`} disabled={!drawCount} onClick={clearDrawings}><Eraser /></ToolBtn>
        </div>
      )}
      {tool !== 'none' && (
        <div className="absolute bottom-8 left-1/2 z-10 -translate-x-1/2 rounded bg-ai px-2 py-0.5 text-[11px] text-ai-foreground">
          {tool === 'hline' ? 'Click to place a horizontal line' : pending.current ? 'Click the second point' : 'Click the first point of the trend line'}
        </div>
      )}
      <div ref={mainRef} style={{ height }} className="w-full" />
      {indicators.rsi && (
        <div className="relative border-t">
          <span className="absolute left-2 top-1 z-10 text-[10px] font-medium text-ai">RSI 14</span>
          <div ref={rsiRef} style={{ height: 110 }} />
        </div>
      )}
      {indicators.macd && (
        <div className="relative border-t">
          <span className="absolute left-2 top-1 z-10 text-[10px] font-medium"><span className="text-primary">MACD</span> <span className="text-warn">Signal</span> 12·26·9</span>
          <div ref={macdRef} style={{ height: 110 }} />
        </div>
      )}
    </div>
  )
}

function ToolBtn({ active, children, ...p }: ButtonHTMLAttributes<HTMLButtonElement> & { active?: boolean }) {
  return (
    <button type="button" aria-pressed={active} className={cn('flex size-6 items-center justify-center rounded text-muted-foreground hover:bg-accent hover:text-foreground disabled:opacity-40 [&_svg]:size-3.5', active && 'bg-accent text-foreground')} {...p}>
      {children}
    </button>
  )
}
