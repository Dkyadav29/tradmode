// Small helpers shared by the Live F&O control-room panels.
import { Fragment, useCallback, useEffect, useState, type ReactNode } from 'react'
import { Plus, Trash2 } from 'lucide-react'
import { ApiError } from '@/api/client'
import { Badge, Input } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'

export const when = (s: string | null | undefined) => (s ? new Date(s).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', hour12: false }) : '—')
export const nowIso = () => new Date().toISOString()

export const STAGE_TONE: Record<string, 'up' | 'warn' | 'down' | 'muted'> = {
  ACK: 'up', FILL: 'up', RELEASED: 'warn', SHADOW: 'muted', SIGNAL: 'muted', VETO: 'down', REJECTED: 'down', KILL: 'down', EXIT: 'warn', CANCELLED: 'muted',
}

export const fmtN = (v: unknown, digits = 2): string => {
  if (typeof v === 'number') return Number.isFinite(v) ? v.toLocaleString('en-IN', { maximumFractionDigits: digits }) : '—'
  if (v === null || v === undefined || v === '') return '—'
  return String(v)
}

/** Human message for an API failure, including the first field-level detail the server sent. */
export function errMsg(e: unknown): string {
  if (e instanceof ApiError) {
    const d = e.data as { details?: unknown } | null
    const det = d && typeof d === 'object' ? d.details : undefined
    if (det && typeof det === 'object') {
      const parts = Object.entries(det as Record<string, unknown>).map(([k, v]) => `${k}: ${Array.isArray(v) ? v.join(' ') : typeof v === 'object' ? JSON.stringify(v) : String(v)}`)
      if (parts.length && parts.join(' · ') !== e.message) return `${e.message} (${parts.join(' · ')})`
    }
    return e.message
  }
  return e instanceof Error ? e.message : String(e)
}

/** Load once and on demand. `deps` re-run the loader when they change. */
export function useLoader<T>(fn: () => Promise<T>, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const reload = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      setData(await fn())
    } catch (e) {
      setError(errMsg(e))
    } finally {
      setLoading(false)
    }
  }, deps)
  useEffect(() => {
    void reload()
  }, [reload])
  return { data, error, loading, reload, setData }
}

/** Run a mutation with busy / error / success state. Returns undefined when it failed. */
export function useAction() {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [ok, setOk] = useState<string | null>(null)
  const run = useCallback(async <T,>(fn: () => Promise<T>, success?: string): Promise<T | undefined> => {
    setBusy(true)
    setError(null)
    setOk(null)
    try {
      const r = await fn()
      if (success) setOk(success)
      return r
    } catch (e) {
      setError(errMsg(e))
      return undefined
    } finally {
      setBusy(false)
    }
  }, [])
  const clear = useCallback(() => {
    setError(null)
    setOk(null)
  }, [])
  return { busy, error, ok, run, clear, setError }
}

export function ErrorLine({ error, ok, className }: { error?: string | null; ok?: string | null; className?: string }) {
  if (!error && !ok) return null
  return (
    <div role={error ? 'alert' : 'status'} className={cn('rounded-md border px-3 py-2 text-[12px]', error ? 'border-down/40 bg-down-soft/40 text-down' : 'border-up/40 bg-up-soft/40 text-up', className)}>
      {error ?? ok}
    </div>
  )
}

export function JsonBlock({ value, className }: { value: unknown; className?: string }) {
  return <pre className={cn('max-h-72 overflow-auto rounded border bg-muted/40 p-2 text-[11px] leading-snug', className)}>{JSON.stringify(value, null, 2)}</pre>
}

export function Pairs({ items, className }: { items: [string, ReactNode][]; className?: string }) {
  return (
    <dl className={cn('grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-[12px]', className)}>
      {items.map(([k, v]) => (
        <Fragment key={k}>
          <dt className="whitespace-nowrap text-muted-foreground">{k}</dt>
          <dd className="num min-w-0 break-words">{v}</dd>
        </Fragment>
      ))}
    </dl>
  )
}

export function Check({ ok, label, detail }: { ok: boolean; label: ReactNode; detail?: ReactNode }) {
  return (
    <div className="flex items-start gap-2 text-[12px]">
      <Badge tone={ok ? 'up' : 'down'} className="mt-0.5 w-8 justify-center">{ok ? 'OK' : 'NO'}</Badge>
      <div className="min-w-0">
        <div>{label}</div>
        {detail && <div className="text-[11px] text-muted-foreground">{detail}</div>}
      </div>
    </div>
  )
}

export function Help({ children, className }: { children: ReactNode; className?: string }) {
  return <p className={cn('text-[11px] leading-snug text-muted-foreground', className)}>{children}</p>
}

/** Confirmation phrase the operator must type before an irreversible or live action. */
export function TypedConfirm({ phrase, value, onChange, id }: { phrase: string; value: string; onChange: (v: string) => void; id?: string }) {
  return (
    <div>
      <label htmlFor={id} className="mb-1 block text-[11px] font-medium text-muted-foreground">
        Type <span className="font-mono text-foreground">{phrase}</span> to confirm
      </label>
      <Input id={id} value={value} onChange={(e) => onChange(e.target.value)} autoComplete="off" spellCheck={false} className="font-mono" />
    </div>
  )
}

/** Key → number editor for JSON parameters such as VIX bands or latency limits. Remount (key=) to reset. */
export function MapEditor({ value, onChange, keyLabel = 'Key', valueLabel = 'Value', suggestions = [], step = 0.1 }: { value: Record<string, number>; onChange: (v: Record<string, number>) => void; keyLabel?: string; valueLabel?: string; suggestions?: string[]; step?: number }) {
  const [rows, setRows] = useState<{ k: string; v: string }[]>(() => Object.entries(value).map(([k, v]) => ({ k, v: String(v) })))
  const push = (next: { k: string; v: string }[]) => {
    setRows(next)
    const out: Record<string, number> = {}
    for (const r of next) {
      const n = Number(r.v)
      if (r.k.trim() && r.v.trim() !== '' && Number.isFinite(n)) out[r.k.trim()] = n
    }
    onChange(out)
  }
  const listId = `map-${keyLabel.replace(/\W+/g, '-')}`
  return (
    <div className="space-y-1">
      {suggestions.length > 0 && <datalist id={listId}>{suggestions.map((s) => <option key={s} value={s} />)}</datalist>}
      {rows.map((r, i) => (
        <div key={i} className="flex items-center gap-1.5">
          <Input aria-label={keyLabel} list={suggestions.length ? listId : undefined} value={r.k} placeholder={keyLabel} onChange={(e) => push(rows.map((x, j) => (j === i ? { ...x, k: e.target.value } : x)))} className="h-7 text-[12px]" />
          <Input aria-label={valueLabel} type="number" step={step} value={r.v} placeholder={valueLabel} onChange={(e) => push(rows.map((x, j) => (j === i ? { ...x, v: e.target.value } : x)))} className="h-7 w-28 text-[12px]" />
          <Button size="icon-sm" variant="ghost" aria-label="Remove row" onClick={() => push(rows.filter((_, j) => j !== i))}><Trash2 /></Button>
        </div>
      ))}
      <Button size="xs" variant="outline" onClick={() => push([...rows, { k: '', v: '' }])}><Plus /> Add</Button>
    </div>
  )
}

export function Toggle({ checked, onChange, label, id }: { checked: boolean; onChange: (v: boolean) => void; label: ReactNode; id?: string }) {
  return (
    <label htmlFor={id} className="inline-flex cursor-pointer items-center gap-2 text-[12px]">
      <input id={id} type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} className="size-3.5 accent-primary" />
      <span>{label}</span>
    </label>
  )
}

/** Parse a number input; '' or garbage → null. */
export const num = (s: string): number | null => {
  if (s.trim() === '') return null
  const n = Number(s)
  return Number.isFinite(n) ? n : null
}
