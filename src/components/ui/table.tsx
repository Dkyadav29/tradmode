import * as React from 'react'
import { ArrowDown, ArrowUp, ArrowUpDown } from 'lucide-react'
import { cn } from '@/lib/utils'

export const Table = ({ className, ...p }: React.TableHTMLAttributes<HTMLTableElement>) => (
  <div className="w-full overflow-x-auto">
    <table className={cn('w-full border-collapse text-[12.5px]', className)} {...p} />
  </div>
)
export const THead = (p: React.HTMLAttributes<HTMLTableSectionElement>) => <thead {...p} />
export const TBody = (p: React.HTMLAttributes<HTMLTableSectionElement>) => <tbody {...p} />
export const TR = ({ className, ...p }: React.HTMLAttributes<HTMLTableRowElement>) => <tr className={cn('border-b border-border/60 last:border-0 hover:bg-accent/40', className)} {...p} />
export const TH = ({ className, ...p }: React.ThHTMLAttributes<HTMLTableCellElement>) => (
  <th className={cn('h-8 whitespace-nowrap px-2.5 text-left text-[11px] font-medium uppercase tracking-wide text-muted-foreground', className)} {...p} />
)
export const TD = ({ className, ...p }: React.TdHTMLAttributes<HTMLTableCellElement>) => <td className={cn('whitespace-nowrap px-2.5 py-1.5', className)} {...p} />

export type SortDir = 'asc' | 'desc'
export interface SortState<K extends string> {
  key: K
  dir: SortDir
}

export function useSort<T, K extends string>(rows: T[], initial: SortState<K>, accessors: Record<K, (r: T) => number | string>) {
  const [sort, setSort] = React.useState<SortState<K>>(initial)
  const sorted = React.useMemo(() => {
    const get = accessors[sort.key]
    return [...rows].sort((a, b) => {
      const x = get(a)
      const y = get(b)
      const c = typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y))
      return sort.dir === 'asc' ? c : -c
    })
    // accessors are static per call site
  }, [rows, sort])
  const toggle = (key: K) => setSort((s) => (s.key === key ? { key, dir: s.dir === 'asc' ? 'desc' : 'asc' } : { key, dir: 'desc' }))
  return { sorted, sort, toggle }
}

export function SortTH<K extends string>({ k, sort, onSort, children, className }: { k: K; sort: SortState<K>; onSort: (k: K) => void; children: React.ReactNode; className?: string }) {
  const active = sort.key === k
  const Icon = !active ? ArrowUpDown : sort.dir === 'asc' ? ArrowUp : ArrowDown
  return (
    <TH className={className} aria-sort={active ? (sort.dir === 'asc' ? 'ascending' : 'descending') : 'none'}>
      <button type="button" onClick={() => onSort(k)} className={cn('inline-flex items-center gap-1 uppercase hover:text-foreground', active && 'text-foreground', className?.includes('text-right') && 'flex-row-reverse')}>
        {children}
        <Icon className="size-3 opacity-70" />
      </button>
    </TH>
  )
}
