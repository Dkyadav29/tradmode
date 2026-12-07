import * as React from 'react'
import { AlertTriangle, Database, FlaskConical, Inbox, Info, Loader2 } from 'lucide-react'
import type { DataSourceKind } from '@/types'
import { Badge, Card, Skeleton } from '@/components/ui/primitives'
import { cn, fmtDateTimeIST, fmtPct, fmtSigned, toneClass } from '@/lib/utils'
import { DATA_SOURCE } from '@/data/provider'
import { useAppStore } from '@/store/useAppStore'

const SOURCE_LABEL: Record<DataSourceKind, string> = { live: 'Live', delayed: 'Delayed', cached: 'Stored', demo: 'Demo data' }

/** Provenance of the prices on screen. Defaults to the source of the loaded market dataset. */
export function DataSourceBadge({ kind, className, showAsOf }: { kind?: DataSourceKind; className?: string; showAsOf?: boolean }) {
  useAppStore((s) => s.tickVersion) // re-render when live ticks switch the source to Live
  const k = kind ?? DATA_SOURCE.kind
  const isCurrent = kind === undefined || kind === DATA_SOURCE.kind
  const tone = k === 'live' ? 'up' : k === 'demo' ? 'warn' : 'muted'
  const title = isCurrent ? [DATA_SOURCE.label, DATA_SOURCE.asOf && `as of ${fmtDateTimeIST(DATA_SOURCE.asOf)}`, DATA_SOURCE.note].filter(Boolean).join(' · ') : undefined
  return (
    <Badge tone={tone} className={className} title={title}>
      <Database />
      {SOURCE_LABEL[k]}
      {showAsOf && isCurrent && DATA_SOURCE.asOf && <span className="font-normal opacity-80">· {fmtDateTimeIST(DATA_SOURCE.asOf)}</span>}
    </Badge>
  )
}

export function PaperBadge({ className }: { className?: string }) {
  return (
    <Badge tone="primary" className={className} title="Simulated orders only. Nothing is sent to a broker or exchange.">
      <FlaskConical />
      Paper trading
    </Badge>
  )
}

export function Change({ value, pct, className, showAbs = true }: { value?: number; pct: number; className?: string; showAbs?: boolean }) {
  return (
    <span className={cn('num whitespace-nowrap', toneClass(pct), className)}>
      {showAbs && value !== undefined && `${fmtSigned(value)} `}
      {showAbs && value !== undefined ? `(${fmtPct(pct)})` : fmtPct(pct)}
    </span>
  )
}

export function Stat({ label, value, sub, tone, className, title }: { label: React.ReactNode; value: React.ReactNode; sub?: React.ReactNode; tone?: number; className?: string; title?: string }) {
  return (
    <div className={cn('min-w-0', className)} title={title}>
      <div className="truncate text-[11px] text-muted-foreground">{label}</div>
      <div className={cn('num truncate text-[15px] font-semibold leading-tight', tone !== undefined && toneClass(tone))}>{value}</div>
      {sub && <div className="truncate text-[11px] text-muted-foreground">{sub}</div>}
    </div>
  )
}

export function EmptyState({ icon, title, description, action, className }: { icon?: React.ReactNode; title: string; description?: React.ReactNode; action?: React.ReactNode; className?: string }) {
  return (
    <div className={cn('flex flex-col items-center justify-center gap-2 px-6 py-10 text-center', className)}>
      <div className="rounded-full bg-muted p-2.5 text-muted-foreground [&_svg]:size-5">{icon ?? <Inbox />}</div>
      <div className="text-[13px] font-semibold">{title}</div>
      {description && <div className="max-w-md text-xs text-muted-foreground">{description}</div>}
      {action && <div className="mt-1">{action}</div>}
    </div>
  )
}

export function LoadingState({ rows = 4, label = 'Loading', className }: { rows?: number; label?: string; className?: string }) {
  return (
    <div className={cn('space-y-2 p-3', className)} aria-busy="true" aria-label={label}>
      <div className="flex items-center gap-2 text-xs text-muted-foreground">
        <Loader2 className="size-3.5 animate-spin" />
        {label}…
      </div>
      {Array.from({ length: rows }, (_, i) => (
        <Skeleton key={i} className="h-5" style={{ width: `${92 - i * 9}%` }} />
      ))}
    </div>
  )
}

export function Notice({ tone = 'info', title, children, className }: { tone?: 'info' | 'warn' | 'ai'; title?: React.ReactNode; children: React.ReactNode; className?: string }) {
  const styles = {
    info: 'border-primary/30 bg-primary/5',
    warn: 'border-warn/40 bg-warn/5',
    ai: 'border-ai/30 bg-ai/5',
  }[tone]
  const Icon = tone === 'warn' ? AlertTriangle : Info
  return (
    <div className={cn('flex gap-2 rounded-md border px-3 py-2 text-xs', styles, className)}>
      <Icon className={cn('mt-0.5 size-3.5 shrink-0', tone === 'warn' ? 'text-warn' : tone === 'ai' ? 'text-ai' : 'text-primary')} />
      <div className="min-w-0 text-muted-foreground">
        {title && <div className="mb-0.5 font-semibold text-foreground">{title}</div>}
        {children}
      </div>
    </div>
  )
}

export function PageHeader({ title, description, actions, badges }: { title: string; description?: React.ReactNode; actions?: React.ReactNode; badges?: React.ReactNode }) {
  return (
    <div className="mb-3 flex flex-wrap items-end justify-between gap-2">
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="text-lg font-semibold tracking-tight">{title}</h1>
          {badges}
        </div>
        {description && <p className="mt-0.5 text-xs text-muted-foreground">{description}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  )
}

/** Error boundary so one broken widget can't blank the page. */
export class ErrorBoundary extends React.Component<{ children: React.ReactNode; label?: string }, { error: Error | null }> {
  state = { error: null as Error | null }
  static getDerivedStateFromError(error: Error) {
    return { error }
  }
  render() {
    if (this.state.error) {
      return (
        <Card className="m-1 border-down/40">
          <EmptyState
            icon={<AlertTriangle />}
            title={`${this.props.label ?? 'This panel'} failed to render`}
            description={this.state.error.message}
            action={
              <button className="text-xs text-primary hover:underline" onClick={() => this.setState({ error: null })}>
                Try again
              </button>
            }
          />
        </Card>
      )
    }
    return this.props.children
  }
}

export function SentimentBadge({ s }: { s: 'positive' | 'neutral' | 'negative' }) {
  return <Badge tone={s === 'positive' ? 'up' : s === 'negative' ? 'down' : 'muted'}>{s}</Badge>
}
