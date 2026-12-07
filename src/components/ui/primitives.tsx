import * as React from 'react'
import { cn } from '@/lib/utils'

export const Card = ({ className, ...p }: React.HTMLAttributes<HTMLDivElement>) => (
  <div className={cn('rounded-lg border bg-card text-card-foreground', className)} {...p} />
)

export function CardHeader({ title, subtitle, actions, className, icon }: { title: React.ReactNode; subtitle?: React.ReactNode; actions?: React.ReactNode; className?: string; icon?: React.ReactNode }) {
  return (
    <div className={cn('flex flex-wrap items-center justify-between gap-2 border-b px-3 py-2', className)}>
      <div className="flex min-w-0 items-center gap-2">
        {icon && <span className="text-muted-foreground [&_svg]:size-4">{icon}</span>}
        <div className="min-w-0">
          <h3 className="truncate text-[13px] font-semibold leading-tight">{title}</h3>
          {subtitle && <p className="truncate text-[11px] text-muted-foreground">{subtitle}</p>}
        </div>
      </div>
      {actions && <div className="flex flex-wrap items-center gap-1.5">{actions}</div>}
    </div>
  )
}

export const CardBody = ({ className, ...p }: React.HTMLAttributes<HTMLDivElement>) => <div className={cn('p-3', className)} {...p} />

type BadgeTone = 'default' | 'up' | 'down' | 'ai' | 'warn' | 'muted' | 'outline' | 'primary'
const badgeTones: Record<BadgeTone, string> = {
  default: 'bg-secondary text-secondary-foreground',
  up: 'bg-up-soft text-up',
  down: 'bg-down-soft text-down',
  ai: 'bg-ai-soft text-ai',
  warn: 'bg-warn/15 text-warn',
  muted: 'bg-muted text-muted-foreground',
  outline: 'border text-muted-foreground',
  primary: 'bg-primary/15 text-primary',
}
export const Badge = ({ tone = 'default', className, ...p }: React.HTMLAttributes<HTMLSpanElement> & { tone?: BadgeTone }) => (
  <span className={cn('inline-flex items-center gap-1 whitespace-nowrap rounded px-1.5 py-0.5 text-[10.5px] font-medium leading-none [&_svg]:size-3', badgeTones[tone], className)} {...p} />
)

export const Input = React.forwardRef<HTMLInputElement, React.InputHTMLAttributes<HTMLInputElement>>(({ className, ...p }, ref) => (
  <input
    ref={ref}
    className={cn(
      'flex h-8 w-full rounded-md border border-input bg-background/60 px-2.5 text-[13px] placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:opacity-50 [color-scheme:light] dark:[color-scheme:dark]',
      className,
    )}
    {...p}
  />
))
Input.displayName = 'Input'

export const Textarea = React.forwardRef<HTMLTextAreaElement, React.TextareaHTMLAttributes<HTMLTextAreaElement>>(({ className, ...p }, ref) => (
  <textarea ref={ref} className={cn('flex min-h-[64px] w-full rounded-md border border-input bg-background/60 px-2.5 py-1.5 text-[13px] placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring', className)} {...p} />
))
Textarea.displayName = 'Textarea'

export const Select = React.forwardRef<HTMLSelectElement, React.SelectHTMLAttributes<HTMLSelectElement>>(({ className, children, ...p }, ref) => (
  <select ref={ref} className={cn('h-8 w-full rounded-md border border-input bg-background/60 px-2 text-[13px] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring [&>option]:bg-popover', className)} {...p}>
    {children}
  </select>
))
Select.displayName = 'Select'

export function Label({ className, children, hint, ...p }: React.LabelHTMLAttributes<HTMLLabelElement> & { hint?: React.ReactNode }) {
  return (
    <label className={cn('mb-1 flex items-center justify-between gap-2 text-[11px] font-medium text-muted-foreground', className)} {...p}>
      <span>{children}</span>
      {hint && <span className="font-normal">{hint}</span>}
    </label>
  )
}

export function Field({ label, hint, error, children, className }: { label: React.ReactNode; hint?: React.ReactNode; error?: string; children: React.ReactNode; className?: string }) {
  // Associate the label with a single form control child so it is announced and clickable.
  const autoId = React.useId()
  const single = React.isValidElement<{ id?: string }>(children) ? children : null
  const id = single?.props.id ?? autoId
  return (
    <div className={className}>
      <Label hint={hint} htmlFor={single ? id : undefined}>{label}</Label>
      {single ? React.cloneElement(single, { id }) : children}
      {error && <p className="mt-1 text-[11px] text-down">{error}</p>}
    </div>
  )
}

export const Skeleton = ({ className, ...p }: React.HTMLAttributes<HTMLDivElement>) => <div className={cn('animate-pulse rounded-md bg-muted', className)} {...p} />

export const Separator = ({ className }: { className?: string }) => <div className={cn('h-px w-full bg-border', className)} />

/** Compact segmented control */
export function Segmented<T extends string>({ value, options, onChange, size = 'sm', className, disabled }: { value: T; options: { value: T; label: React.ReactNode; disabled?: boolean; title?: string }[]; onChange: (v: T) => void; size?: 'sm' | 'xs'; className?: string; disabled?: boolean }) {
  return (
    <div className={cn('inline-flex rounded-md border bg-muted/40 p-0.5', className)} role="radiogroup">
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          role="radio"
          aria-checked={value === o.value}
          disabled={disabled || o.disabled}
          title={o.title}
          onClick={() => onChange(o.value)}
          className={cn(
            'rounded px-2 font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-40',
            size === 'sm' ? 'h-6 text-xs' : 'h-5 text-[11px]',
            value === o.value ? 'bg-background text-foreground shadow-sm' : 'text-muted-foreground hover:text-foreground',
          )}
        >
          {o.label}
        </button>
      ))}
    </div>
  )
}
