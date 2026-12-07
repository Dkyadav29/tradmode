import { Loader2 } from 'lucide-react'
import { loadMarketData } from '@/data/bootstrap'
import { MARKETS, type MarketCode } from '@/lib/market'
import { cn } from '@/lib/utils'
import { useAppStore } from '@/store/useAppStore'

/** India / US toggle. Switches prices, paper account (₹ or $), charges, calendar and news. */
export function MarketSwitcher({ className }: { className?: string }) {
  const market = useAppStore((s) => s.market)
  const switching = useAppStore((s) => s.switchingMarket)
  const setMarket = useAppStore((s) => s.setMarket)
  return (
    <div className={cn('inline-flex items-center rounded-md border bg-muted/40 p-0.5', className)} role="radiogroup" aria-label="Market">
      {(Object.keys(MARKETS) as MarketCode[]).map((code) => {
        const m = MARKETS[code]
        const active = market === code
        return (
          <button
            key={code}
            role="radio"
            aria-checked={active}
            disabled={switching}
            onClick={() => void setMarket(code, loadMarketData)}
            title={`${m.name} · ${m.exchanges} · prices in ${m.currency} · ${m.open}–${m.close} ${m.tzLabel}`}
            className={cn('inline-flex h-7 items-center gap-1.5 rounded px-2 text-xs font-medium transition-colors', active ? 'bg-background text-foreground shadow-sm' : 'text-muted-foreground hover:text-foreground')}
          >
            {switching && !active && <Loader2 className="size-3.5 animate-spin" />}
            <span>{code === 'IN' ? 'India ₹' : 'US $'}</span>
          </button>
        )
      })}
    </div>
  )
}
