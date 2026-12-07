import { useEffect, useMemo, useRef, useState } from 'react'
import { Search, Star } from 'lucide-react'
import { getStock, STOCKS } from '@/data/stocks'
import { getDaily, getQuote } from '@/data/provider'
import { loadStock, searchInstruments, type InstrumentHit } from '@/data/bootstrap'
import { cn, fmtNum } from '@/lib/utils'
import { Change } from '@/components/common'
import { Badge } from '@/components/ui/primitives'
import { useAppStore } from '@/store/useAppStore'

type Row = Pick<InstrumentHit, 'symbol' | 'name' | 'exchange' | 'sector' | 'status' | 'loaded'>

interface Props {
  onSelect: (symbol: string) => void
  placeholder?: string
  className?: string
  /** Register Ctrl/⌘+K to focus */
  hotkey?: boolean
  autoFocus?: boolean
}

export function StockSearch({ onSelect, placeholder = 'Search stocks…', className, hotkey, autoFocus }: Props) {
  const [q, setQ] = useState('')
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(0)
  const inputRef = useRef<HTMLInputElement>(null)
  const boxRef = useRef<HTMLDivElement>(null)
  const watchlist = useAppStore((s) => s.watchlist)

  const [remote, setRemote] = useState<InstrumentHit[]>([])
  const [searching, setSearching] = useState(false)
  const [loadingSym, setLoadingSym] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  // Every listed stock is searchable on the server; local matches show instantly.
  useEffect(() => {
    const t = q.trim()
    setError(null)
    if (!t) {
      setRemote([])
      return
    }
    const ctl = new AbortController()
    const timer = setTimeout(() => {
      setSearching(true)
      searchInstruments(t, ctl.signal)
        .then(setRemote)
        .catch(() => !ctl.signal.aborted && setRemote([]))
        .finally(() => !ctl.signal.aborted && setSearching(false))
    }, 200)
    return () => {
      clearTimeout(timer)
      ctl.abort()
    }
  }, [q])

  const results = useMemo((): Row[] => {
    const t = q.trim().toLowerCase()
    const local: Row[] = (t ? STOCKS.filter((s) => s.symbol.toLowerCase().includes(t) || s.name.toLowerCase().includes(t) || s.sector.toLowerCase().includes(t)) : STOCKS)
      .map((s) => ({ symbol: s.symbol, name: s.name, exchange: s.exchange, sector: s.sector, status: s.status, loaded: true }))
    if (!t) return local.slice(0, 10)
    const seen = new Set(local.map((r) => r.symbol))
    // Server order is best-match first; keep an exact symbol match on top.
    const merged = [...local, ...remote.filter((r) => !seen.has(r.symbol)).map((r) => ({ ...r, loaded: !!getStock(r.symbol) }))]
    merged.sort((a, b) => Number(b.symbol.toLowerCase() === t) - Number(a.symbol.toLowerCase() === t))
    return merged.slice(0, 15)
  }, [q, remote])

  useEffect(() => setActive(0), [q])

  useEffect(() => {
    if (!hotkey) return
    const h = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        inputRef.current?.focus()
        setOpen(true)
      }
    }
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  }, [hotkey])

  useEffect(() => {
    const h = (e: MouseEvent) => {
      if (boxRef.current && !boxRef.current.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', h)
    return () => document.removeEventListener('mousedown', h)
  }, [])

  const choose = async (s: string) => {
    if (loadingSym) return
    if (!getStock(s) || !getDaily(s).length) {
      setLoadingSym(s)
      setError(null)
      try {
        await loadStock(s)
      } catch (e) {
        setError(e instanceof Error ? e.message : `Could not load ${s}.`)
        return
      } finally {
        setLoadingSym(null)
      }
    }
    onSelect(s)
    setQ('')
    setOpen(false)
    inputRef.current?.blur()
  }

  return (
    <div ref={boxRef} className={cn('relative', className)}>
      <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
      <input
        ref={inputRef}
        value={q}
        autoFocus={autoFocus}
        onChange={(e) => {
          setQ(e.target.value)
          setOpen(true)
        }}
        onFocus={() => setOpen(true)}
        onKeyDown={(e) => {
          if (e.key === 'ArrowDown') {
            e.preventDefault()
            setActive((a) => Math.min(results.length - 1, a + 1))
          } else if (e.key === 'ArrowUp') {
            e.preventDefault()
            setActive((a) => Math.max(0, a - 1))
          } else if (e.key === 'Enter' && results[active]) choose(results[active].symbol)
          else if (e.key === 'Escape') {
            setOpen(false)
            inputRef.current?.blur()
          }
        }}
        placeholder={placeholder}
        aria-label="Search stocks"
        role="combobox"
        aria-expanded={open}
        aria-controls="stock-search-list"
        className="h-8 w-full rounded-md border border-input bg-background/60 pl-8 pr-12 text-[13px] placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
      />
      {hotkey && <kbd className="pointer-events-none absolute right-2 top-1/2 hidden -translate-y-1/2 rounded border bg-muted px-1 text-[10px] text-muted-foreground sm:block">Ctrl K</kbd>}
      {open && (
        <div id="stock-search-list" role="listbox" className="absolute left-0 right-0 top-full z-50 mt-1 max-h-[360px] min-w-[300px] overflow-y-auto rounded-md border bg-popover p-1 shadow-xl">
          {error && <div className="px-3 py-2 text-xs text-down">{error}</div>}
          {results.length === 0 && <div className="px-3 py-6 text-center text-xs text-muted-foreground">{searching ? 'Searching all NSE stocks…' : `No stock matches “${q}”.`}</div>}
          {results.map((s, i) => {
            const quote = s.loaded ? getQuote(s.symbol) : null
            return (
              <button
                key={s.symbol}
                role="option"
                aria-selected={i === active}
                onMouseEnter={() => setActive(i)}
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => choose(s.symbol)}
                className={cn('flex w-full items-center gap-2 rounded px-2 py-1.5 text-left', i === active && 'bg-accent')}
              >
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-1.5">
                    <span className="text-[13px] font-semibold">{s.symbol}</span>
                    <Badge tone="outline">{s.exchange}</Badge>
                    {watchlist.includes(s.symbol) && <Star className="size-3 fill-warn text-warn" />}
                    {s.status !== 'ACTIVE' && <Badge tone="down">{s.status}</Badge>}
                  </div>
                  <div className="truncate text-[11px] text-muted-foreground">{s.name}{s.sector ? ` · ${s.sector}` : ''}</div>
                </div>
                <div className="text-right">
                  {quote ? (
                    <>
                      <div className="num text-[12.5px]">{fmtNum(quote.last)}</div>
                      <Change pct={quote.changePct} showAbs={false} className="text-[11px]" />
                    </>
                  ) : (
                    <div className="text-[11px] text-muted-foreground">{loadingSym === s.symbol ? 'Loading…' : 'Open'}</div>
                  )}
                </div>
              </button>
            )
          })}
          <div className="border-t px-2 pt-1.5 text-[10.5px] text-muted-foreground">
            All NSE-listed stocks{searching ? ' · searching…' : ''} · stocks outside the app list show daily prices (no live ticks)
          </div>
        </div>
      )}
    </div>
  )
}
