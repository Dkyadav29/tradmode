import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { AlertTriangle, Loader2, RefreshCw } from 'lucide-react'
import { api, ApiError, SIGNED_OUT_EVENT, session } from '@/api/client'
import type { MePayload } from '@/api/types'
import { loadMarketData } from '@/data/bootstrap'
import { setCurrentMarket } from '@/lib/market'
import { useAppStore } from '@/store/useAppStore'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/primitives'
import { EmptyState } from '@/components/common'
import { AuthScreen } from './AuthScreen'

type Phase = { kind: 'checking' } | { kind: 'signed-out' } | { kind: 'loading'; label: string } | { kind: 'ready' } | { kind: 'error'; message: string }

/** Renders the app only once there is a valid session and market data is loaded. */
export function AuthGate({ children }: { children: ReactNode }) {
  const [phase, setPhase] = useState<Phase>(() => (session.has() ? { kind: 'checking' } : { kind: 'signed-out' }))
  const loadAccount = useAppStore((s) => s.loadAccount)
  const clearSession = useAppStore((s) => s.clearSession)

  const start = useCallback(
    async (me?: MePayload) => {
      try {
        setPhase({ kind: 'loading', label: 'Loading your account' })
        const profile = me ?? (await api<MePayload>('/me'))
        setPhase({ kind: 'loading', label: 'Loading market data' })
        setCurrentMarket(useAppStore.getState().market)
        await loadMarketData()
        await loadAccount(profile)
        setPhase({ kind: 'ready' })
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) {
          clearSession()
          setPhase({ kind: 'signed-out' })
        } else setPhase({ kind: 'error', message: e instanceof Error ? e.message : String(e) })
      }
    },
    [loadAccount, clearSession],
  )

  useEffect(() => {
    if (phase.kind === 'checking') void start()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    const onSignedOut = () => {
      clearSession()
      setPhase({ kind: 'signed-out' })
    }
    window.addEventListener(SIGNED_OUT_EVENT, onSignedOut)
    return () => window.removeEventListener(SIGNED_OUT_EVENT, onSignedOut)
  }, [clearSession])

  // Signing out from inside the app clears the store user; return to the sign-in screen.
  const user = useAppStore((s) => s.user)
  useEffect(() => {
    if (phase.kind === 'ready' && !user) setPhase({ kind: 'signed-out' })
  }, [user, phase.kind])

  if (phase.kind === 'ready') return <>{children}</>
  if (phase.kind === 'signed-out') return <AuthScreen onAuthed={(p) => void start(p)} />
  if (phase.kind === 'error') {
    return (
      <div className="flex min-h-screen items-center justify-center bg-background px-4">
        <Card className="w-full max-w-md">
          <EmptyState
            icon={<AlertTriangle />}
            title="Couldn't start TrdoMode"
            description={phase.message}
            action={
              <div className="flex gap-2">
                <Button size="sm" onClick={() => void start()}><RefreshCw /> Try again</Button>
                <Button size="sm" variant="outline" onClick={() => { clearSession(); setPhase({ kind: 'signed-out' }) }}>Sign out</Button>
              </div>
            }
          />
        </Card>
      </div>
    )
  }
  return (
    <div className="flex min-h-screen items-center justify-center bg-background">
      <div className="flex items-center gap-2 text-sm text-muted-foreground" aria-busy="true">
        <Loader2 className="size-4 animate-spin" />
        {phase.kind === 'loading' ? phase.label : 'Checking your session'}…
      </div>
    </div>
  )
}
