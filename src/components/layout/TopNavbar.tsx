import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Bell, CheckCheck, LogOut, Menu, Moon, RotateCcw, Settings, Sun, Trash2, User } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger, Popover, PopoverContent, PopoverTrigger } from '@/components/ui/overlays'
import { StockSearch } from '@/components/stock/StockSearch'
import { MarketTicker } from './MarketTicker'
import { ModeSwitcher } from './ModeSwitcher'
import { MarketSwitcher } from './MarketSwitcher'
import { marketInfo } from '@/lib/market'
import { Logo, SidebarNav } from './AppSidebar'
import { DataSourceBadge } from '@/components/common'
import { marketSession } from '@/data/calendar'
import { useAppStore } from '@/store/useAppStore'
import { cn, fmtDateTimeIST } from '@/lib/utils'

function MarketStatus() {
  const market = useAppStore((st) => st.market)
  const [s, setS] = useState(() => marketSession())
  useEffect(() => {
    setS(marketSession()) // recompute immediately when the market switches
    const t = setInterval(() => setS(marketSession()), 30_000)
    return () => clearInterval(t)
  }, [market])
  const dot = s.state === 'OPEN' ? 'bg-up' : s.state === 'PRE_OPEN' ? 'bg-warn' : 'bg-muted-foreground'
  return (
    <div className="hidden items-center gap-1.5 whitespace-nowrap text-[11px] md:flex" title={`${s.detail}. Session status uses the exchange's local time (${marketInfo().tzLabel}) and holiday list.`}>
      <span className={cn('size-1.5 rounded-full', dot, s.state === 'OPEN' && 'animate-pulse')} />
      <span className="font-medium">{s.label}</span>
      <span className="hidden text-muted-foreground xl:inline">· {s.detail}</span>
    </div>
  )
}

function Notifications() {
  const items = useAppStore((s) => s.notifications)
  const markAllRead = useAppStore((s) => s.markAllRead)
  const clear = useAppStore((s) => s.clearNotifications)
  const unread = items.filter((n) => !n.read).length
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button variant="ghost" size="icon" aria-label={`Notifications (${unread} unread)`} className="relative">
          <Bell />
          {unread > 0 && <span className="absolute right-1 top-1 flex size-3.5 items-center justify-center rounded-full bg-down text-[9px] font-bold text-white">{unread > 9 ? '9+' : unread}</span>}
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-[340px] p-0">
        <div className="flex items-center justify-between border-b px-3 py-2">
          <span className="text-[13px] font-semibold">Notifications</span>
          <div className="flex gap-1">
            <Button variant="ghost" size="xs" onClick={markAllRead} disabled={!unread}>
              <CheckCheck /> Mark read
            </Button>
            <Button variant="ghost" size="xs" onClick={clear} disabled={!items.length}>
              <Trash2 /> Clear
            </Button>
          </div>
        </div>
        <div className="max-h-[360px] overflow-y-auto">
          {items.length === 0 && <div className="px-3 py-8 text-center text-xs text-muted-foreground">No notifications</div>}
          {items.map((n) => (
            <div key={n.id} className={cn('border-b px-3 py-2 last:border-0', !n.read && 'bg-accent/40')}>
              <div className="flex items-center gap-1.5">
                <span className={cn('size-1.5 rounded-full', n.tone === 'success' ? 'bg-up' : n.tone === 'warn' ? 'bg-warn' : 'bg-primary')} />
                <span className="text-xs font-medium">{n.title}</span>
              </div>
              <div className="mt-0.5 text-[11px] text-muted-foreground">{n.body}</div>
              <div className="mt-0.5 text-[10px] text-muted-foreground">{fmtDateTimeIST(n.time)}</div>
            </div>
          ))}
        </div>
      </PopoverContent>
    </Popover>
  )
}

function ProfileMenu() {
  const navigate = useNavigate()
  const user = useAppStore((s) => s.user)
  const resetAccount = useAppStore((s) => s.resetAccount)
  const signOut = useAppStore((s) => s.signOut)
  const [confirm, setConfirm] = useState(false)
  const [busy, setBusy] = useState(false)
  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button variant="ghost" size="icon" aria-label="Profile menu">
            <span className="flex size-6 items-center justify-center rounded-full bg-primary/20 text-[11px] font-semibold text-primary">{user?.initials ?? '?'}</span>
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent>
          <DropdownMenuLabel>
            <div className="max-w-[220px] truncate text-[13px] font-medium text-foreground">{user?.name || user?.email}</div>
            <div className="max-w-[220px] truncate">{user?.name ? `${user.email} · ` : ''}Paper-trading account</div>
          </DropdownMenuLabel>
          <DropdownMenuSeparator />
          <DropdownMenuItem onSelect={() => navigate('/portfolio')}>
            <User /> Portfolio
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={() => navigate('/settings')}>
            <Settings /> Settings
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={() => setConfirm(true)}>
            <RotateCcw /> Reset paper account
          </DropdownMenuItem>
          <DropdownMenuSeparator />
          <DropdownMenuItem onSelect={() => void signOut()}>
            <LogOut /> Sign out
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <Dialog open={confirm} onOpenChange={setConfirm}>
        <DialogContent title="Reset paper account?" description="Starts a fresh ledger with the full starting cash. Current positions, orders and journal entries will no longer be shown (they are kept in the audit history).">
          <div className="flex justify-end gap-2 p-4">
            <Button variant="outline" onClick={() => setConfirm(false)}>Cancel</Button>
            <Button
              variant="destructive"
              disabled={busy}
              onClick={async () => {
                setBusy(true)
                try {
                  await resetAccount()
                } finally {
                  setBusy(false)
                  setConfirm(false)
                }
              }}
            >
              Reset
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </>
  )
}

export function TopNavbar() {
  const theme = useAppStore((s) => s.theme)
  const setTheme = useAppStore((s) => s.setTheme)
  const selectSymbol = useAppStore((s) => s.selectSymbol)
  const mode = useAppStore((s) => s.mode)
  const navigate = useNavigate()
  const [mobileNav, setMobileNav] = useState(false)

  return (
    <header className="sticky top-0 z-40 border-b bg-panel/95 backdrop-blur">
      <div className="flex h-12 items-center gap-2 px-3">
        <Button variant="ghost" size="icon" className="lg:hidden" onClick={() => setMobileNav(true)} aria-label="Open navigation">
          <Menu />
        </Button>
        <div className="lg:hidden">
          <Logo collapsed />
        </div>
        <StockSearch
          hotkey
          className="w-full max-w-[280px]"
          placeholder={marketInfo().code === 'US' ? 'Search AAPL, NVDA, banks…' : 'Search RELIANCE, TCS, banks…'}
          onSelect={(s) => {
            selectSymbol(s)
            navigate(mode === 'ai' ? '/analysis' : '/trade')
          }}
        />
        <MarketTicker className="mx-2 hidden min-w-0 flex-1 2xl:flex" />
        <div className="ml-auto flex items-center gap-1.5">
          <MarketSwitcher className="hidden sm:inline-flex" />
          <MarketStatus />
          <DataSourceBadge className="hidden sm:inline-flex" showAsOf />
          <ModeSwitcher className="hidden sm:inline-flex" />
          <Notifications />
          <Button variant="ghost" size="icon" onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')} aria-label="Toggle theme">
            {theme === 'dark' ? <Sun /> : <Moon />}
          </Button>
          <ProfileMenu />
        </div>
      </div>
      <div className="flex items-center gap-2 border-t px-3 py-1 2xl:hidden">
        <MarketTicker className="min-w-0 flex-1" />
        <MarketSwitcher className="sm:hidden" />
        <ModeSwitcher className="sm:hidden" />
      </div>
      <Dialog open={mobileNav} onOpenChange={setMobileNav}>
        <DialogContent title={<Logo />} className="!left-0 !top-0 h-full max-h-none !translate-x-0 !translate-y-0 rounded-none sm:max-w-[260px]">
          <SidebarNav onNavigate={() => setMobileNav(false)} />
        </DialogContent>
      </Dialog>
    </header>
  )
}
