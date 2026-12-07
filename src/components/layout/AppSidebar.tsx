import { NavLink, useNavigate } from 'react-router-dom'
import {
  Atom, BarChart3, BookOpenText, BrainCircuit, Briefcase, CandlestickChart, FileText, Filter, FlaskConical, Gauge, HeartPulse, LayoutDashboard, Link2, Newspaper, OctagonX, Radar, PanelLeftClose, PanelLeftOpen, Settings, ShieldAlert,
} from 'lucide-react'
import { cn, fmtINR, toneClass } from '@/lib/utils'
import { usePortfolio } from '@/hooks/usePortfolio'
import { useAppStore } from '@/store/useAppStore'

export const NAV = [
  { to: '/', label: 'Dashboard', icon: LayoutDashboard },
  { to: '/markets', label: 'Markets', icon: BarChart3 },
  { to: '/screener', label: 'Stock Screener', icon: Filter },
  { to: '/strategies', label: 'Strategy Scanner', icon: Radar },
  { to: '/trade', label: 'Manual Trading', icon: CandlestickChart },
  { to: '/analysis', label: 'AI Historical Analysis', icon: BrainCircuit, ai: true },
  { to: '/quant', label: 'Quant Lab', icon: Atom, ai: true },
  { to: '/portfolio', label: 'Portfolio', icon: Briefcase },
  { to: '/journal', label: 'Trade Journal', icon: BookOpenText },
  { to: '/news', label: 'Market News', icon: Newspaper },
  { to: '/backtest', label: 'Backtesting', icon: FlaskConical },
  { to: '/risk', label: 'Risk Analysis', icon: ShieldAlert },
  { to: '/reports', label: 'Reports', icon: FileText },
  { to: '/brokers', label: 'Broker Accounts', icon: Link2 },
  { to: '/settings', label: 'Settings', icon: Settings },
]

/** Shown only to admins (Django staff); the API returns 403 to everyone else. */
const ADMIN_NAV = [{ to: '/admin/fno', label: 'Live F&O Control', icon: OctagonX, ai: false }]
/** Shown only to the Super Admin (Django superuser); the API also returns 403 to everyone else. */
const SUPER_ADMIN_NAV = [
  { to: '/admin/ai-monitor', label: 'AI Model Monitoring', icon: Gauge, ai: true },
  { to: '/admin/heartbeat', label: 'System Heartbeat', icon: HeartPulse, ai: false },
]

export function SidebarNav({ collapsed, onNavigate }: { collapsed?: boolean; onNavigate?: () => void }) {
  const isAdmin = useAppStore((s) => !!s.user?.isAdmin)
  const isSuperAdmin = useAppStore((s) => !!s.user?.isSuperAdmin)
  const items = [...NAV, ...(isAdmin ? ADMIN_NAV : []), ...(isSuperAdmin ? SUPER_ADMIN_NAV : [])]
  return (
    <nav className="flex flex-col gap-0.5 p-2" aria-label="Primary">
      {items.map(({ to, label, icon: Icon, ai }) => (
        <NavLink
          key={to}
          to={to}
          end={to === '/'}
          onClick={onNavigate}
          title={collapsed ? label : undefined}
          className={({ isActive }) =>
            cn(
              'group flex h-8 items-center gap-2.5 rounded-md px-2.5 text-[13px] font-medium text-muted-foreground transition-colors hover:bg-accent hover:text-foreground',
              isActive && (ai ? 'bg-ai-soft text-ai' : 'bg-accent text-foreground'),
              collapsed && 'justify-center px-0',
            )
          }
        >
          <Icon className="size-4 shrink-0" />
          {!collapsed && <span className="truncate">{label}</span>}
        </NavLink>
      ))}
    </nav>
  )
}

export function Logo({ collapsed }: { collapsed?: boolean }) {
  return (
    <div className="flex items-center gap-2">
      <svg viewBox="0 0 32 32" className="size-7 shrink-0" aria-hidden>
        <rect width="32" height="32" rx="7" className="fill-secondary" />
        <path d="M7 21l6-7 4 4 8-9" stroke="hsl(var(--up))" strokeWidth="3" fill="none" strokeLinecap="round" strokeLinejoin="round" />
        <circle cx="25" cy="9" r="2.5" fill="hsl(var(--ai))" />
      </svg>
      {!collapsed && (
        <div className="leading-tight">
          <div className="text-[14px] font-semibold tracking-tight">TrdoMode</div>
          <div className="text-[10px] text-muted-foreground">Paper trading · Research</div>
        </div>
      )}
    </div>
  )
}

/** Paper-trading account at a glance; opens the trading screen. */
function PaperTradingPanel({ collapsed }: { collapsed: boolean }) {
  const pf = usePortfolio()
  const navigate = useNavigate()
  const open = pf.orders.filter((o) => o.status === 'OPEN').length
  if (collapsed) {
    return (
      <button onClick={() => navigate('/trade')} title={`Paper Trading · equity ${fmtINR(pf.equity, true)}`} className="mb-2 flex h-9 w-full items-center justify-center rounded-md border border-primary/40 bg-primary/10 text-primary hover:bg-primary/20" aria-label="Open Paper Trading">
        <FlaskConical className="size-4" />
      </button>
    )
  }
  return (
    <button onClick={() => navigate('/trade')} className="mb-2 w-full rounded-md border border-primary/40 bg-primary/10 p-2 text-left transition-colors hover:bg-primary/20" aria-label="Open Paper Trading">
      <div className="flex items-center justify-between">
        <span className="inline-flex items-center gap-1.5 text-[12px] font-semibold text-primary"><FlaskConical className="size-3.5" /> Paper Trading</span>
        <span className="text-[10px] text-muted-foreground">Open ›</span>
      </div>
      <div className="mt-1 grid grid-cols-2 gap-x-2 text-[10.5px] leading-tight">
        <span className="text-muted-foreground">Equity</span>
        <span className="num text-right text-foreground">{fmtINR(pf.equity, true)}</span>
        <span className="text-muted-foreground">Cash</span>
        <span className="num text-right text-foreground">{fmtINR(pf.cash, true)}</span>
        <span className="text-muted-foreground">Today</span>
        <span className={cn('num text-right', toneClass(pf.dayChange))}>{fmtINR(pf.dayChange, true)}</span>
      </div>
      <div className="mt-1 text-[10px] text-muted-foreground">{pf.holdings.length} holding{pf.holdings.length === 1 ? '' : 's'}{open ? ` · ${open} open order${open === 1 ? '' : 's'}` : ''}</div>
    </button>
  )
}

export function AppSidebar() {
  const collapsed = useAppStore((s) => s.sidebarCollapsed)
  const toggle = useAppStore((s) => s.toggleSidebar)
  return (
    <aside className={cn('sticky top-0 hidden h-screen shrink-0 flex-col border-r bg-panel lg:flex', collapsed ? 'w-[56px]' : 'w-[216px]')}>
      <div className={cn('flex h-12 items-center border-b px-3', collapsed && 'justify-center px-0')}>
        <Logo collapsed={collapsed} />
      </div>
      <div className="flex-1 overflow-y-auto">
        <SidebarNav collapsed={collapsed} />
      </div>
      <div className="border-t p-2">
        <PaperTradingPanel collapsed={collapsed} />
        {!collapsed && (
          <p className="mb-2 px-1 text-[10.5px] leading-snug text-muted-foreground">
            Real prices, simulated money. Not investment advice.
          </p>
        )}
        <button
          onClick={toggle}
          className={cn('flex h-7 w-full items-center gap-2 rounded-md px-2 text-xs text-muted-foreground hover:bg-accent hover:text-foreground', collapsed && 'justify-center px-0')}
          aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
        >
          {collapsed ? <PanelLeftOpen className="size-4" /> : <PanelLeftClose className="size-4" />}
          {!collapsed && 'Collapse'}
        </button>
      </div>
    </aside>
  )
}
