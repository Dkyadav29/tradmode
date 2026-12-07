import type { Interval, Timeframe } from '@/types'
import { INTERVALS, TIMEFRAMES, defaultInterval, supportedIntervals } from '@/data/provider'
import { Segmented } from '@/components/ui/primitives'
import { cn } from '@/lib/utils'
import { useAppStore, type Indicators } from '@/store/useAppStore'

const IND_LABELS: { key: keyof Indicators; label: string; title: string }[] = [
  { key: 'sma', label: 'SMA', title: 'Simple moving averages 20 & 50' },
  { key: 'ema', label: 'EMA', title: 'Exponential moving average 20' },
  { key: 'rsi', label: 'RSI', title: 'Relative Strength Index 14' },
  { key: 'macd', label: 'MACD', title: 'MACD 12·26·9' },
  { key: 'volume', label: 'Vol', title: 'Volume bars' },
]

export function ChartToolbar({ className }: { className?: string }) {
  const timeframe = useAppStore((s) => s.timeframe)
  const interval = useAppStore((s) => s.interval)
  const indicators = useAppStore((s) => s.indicators)
  const setChart = useAppStore((s) => s.setChart)
  const toggle = useAppStore((s) => s.toggleIndicator)
  const supported = supportedIntervals(timeframe)

  const setTf = (tf: Timeframe) => setChart({ timeframe: tf, interval: supportedIntervals(tf).includes(interval) ? interval : defaultInterval(tf) })

  return (
    <div className={cn('flex flex-wrap items-center gap-2', className)}>
      <Segmented<Timeframe> value={timeframe} onChange={setTf} options={TIMEFRAMES.map((t) => ({ value: t, label: t === 'MAX' ? 'Max' : t }))} />
      <Segmented<Interval>
        value={interval}
        onChange={(i) => setChart({ interval: i })}
        options={INTERVALS.map((i) => ({
          value: i,
          label: i,
          disabled: !supported.includes(i),
          title: supported.includes(i) ? undefined : 'Not available for this timeframe (1-minute bars are kept for the last 5 sessions)',
        }))}
      />
      <div className="inline-flex rounded-md border bg-muted/40 p-0.5">
        {IND_LABELS.map((x) => (
          <button
            key={x.key}
            title={x.title}
            aria-pressed={indicators[x.key]}
            onClick={() => toggle(x.key)}
            className={cn('h-6 rounded px-2 text-xs font-medium transition-colors', indicators[x.key] ? 'bg-background text-foreground shadow-sm' : 'text-muted-foreground hover:text-foreground')}
          >
            {x.label}
          </button>
        ))}
      </div>
    </div>
  )
}
