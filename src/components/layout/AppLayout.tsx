import { useEffect } from 'react'
import { Outlet, useLocation } from 'react-router-dom'
import { AppSidebar } from './AppSidebar'
import { TopNavbar } from './TopNavbar'
import { ErrorBoundary, LoadingState } from '@/components/common'
import { useAppStore } from '@/store/useAppStore'
import { useLiveUpdates } from '@/hooks/useLiveUpdates'
import { useLiveTicks } from '@/hooks/useLiveTicks'

export function AppLayout() {
  const theme = useAppStore((s) => s.theme)
  const market = useAppStore((s) => s.market)
  const switching = useAppStore((s) => s.switchingMarket)
  const setMode = useAppStore((s) => s.setMode)
  const { pathname } = useLocation()
  useLiveUpdates()
  useLiveTicks()

  useEffect(() => {
    document.documentElement.classList.toggle('dark', theme === 'dark')
  }, [theme])

  // Keep the mode toggle in sync when the user navigates via the sidebar.
  useEffect(() => {
    if (pathname.startsWith('/trade')) setMode('manual')
    else if (pathname.startsWith('/analysis')) setMode('ai')
    window.scrollTo(0, 0)
  }, [pathname, setMode])

  return (
    <div className="flex min-h-screen">
      <AppSidebar />
      <div className="flex min-w-0 flex-1 flex-col">
        <TopNavbar />
        <main className="mx-auto w-full max-w-[1680px] flex-1 p-3 md:p-4">
          {switching ? (
            <LoadingState label="Switching market" rows={6} />
          ) : (
            // Re-mount the page on a market switch so every screen starts from that market's data.
            <ErrorBoundary label="This page" key={`${market}:${pathname}`}>
              <Outlet />
            </ErrorBoundary>
          )}
        </main>
      </div>
    </div>
  )
}
