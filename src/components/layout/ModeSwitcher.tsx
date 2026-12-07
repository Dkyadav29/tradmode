import { useNavigate } from 'react-router-dom'
import { BrainCircuit, CandlestickChart } from 'lucide-react'
import { cn } from '@/lib/utils'
import { useAppStore, type Mode } from '@/store/useAppStore'

/** Persistent toggle between the two workspaces. The selected stock is shared. */
export function ModeSwitcher({ className }: { className?: string }) {
  const mode = useAppStore((s) => s.mode)
  const setMode = useAppStore((s) => s.setMode)
  const navigate = useNavigate()
  const go = (m: Mode) => {
    setMode(m)
    navigate(m === 'manual' ? '/trade' : '/analysis')
  }
  return (
    <div className={cn('inline-flex rounded-md border bg-muted/40 p-0.5', className)} role="radiogroup" aria-label="Workspace mode">
      <button
        role="radio"
        aria-checked={mode === 'manual'}
        onClick={() => go('manual')}
        className={cn('inline-flex h-7 items-center gap-1.5 rounded px-2.5 text-xs font-medium transition-colors', mode === 'manual' ? 'bg-background text-foreground shadow-sm' : 'text-muted-foreground hover:text-foreground')}
      >
        <CandlestickChart className="size-3.5" />
        <span>Manual</span>
      </button>
      <button
        role="radio"
        aria-checked={mode === 'ai'}
        onClick={() => go('ai')}
        className={cn('inline-flex h-7 items-center gap-1.5 rounded px-2.5 text-xs font-medium transition-colors', mode === 'ai' ? 'bg-ai text-ai-foreground shadow-sm' : 'text-muted-foreground hover:text-foreground')}
      >
        <BrainCircuit className="size-3.5" />
        <span>AI Analysis</span>
      </button>
    </div>
  )
}
