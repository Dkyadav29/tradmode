import { useState, type FormEvent } from 'react'
import { Loader2, LogIn, UserPlus } from 'lucide-react'
import { api, session } from '@/api/client'
import type { AuthPayload } from '@/api/types'
import { Card, CardBody, Field, Input, Segmented } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { Notice } from '@/components/common'
import { Logo } from '@/components/layout/AppSidebar'

type Tab = 'login' | 'register'

export function AuthScreen({ onAuthed }: { onAuthed: (p: AuthPayload) => void }) {
  const [tab, setTab] = useState<Tab>('login')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [name, setName] = useState('')
  const [accept, setAccept] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setError(null)
    if (tab === 'register' && !accept) {
      setError('Please accept the privacy notice to create an account.')
      return
    }
    setBusy(true)
    try {
      const body = tab === 'login' ? { email, password } : { email, password, name, acceptPrivacy: accept }
      const p = await api<AuthPayload>(tab === 'login' ? '/auth/login' : '/auth/register', { method: 'POST', body, auth: false })
      session.set(p.access, p.refresh)
      onAuthed(p)
    } catch (err) {
      setError(err instanceof Error ? (tab === 'login' && /credentials|active account/i.test(err.message) ? 'Email or password is incorrect.' : err.message) : String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-background px-4 py-10">
      <div className="w-full max-w-[400px] space-y-4">
        <div className="flex justify-center">
          <Logo />
        </div>
        <Card>
          <CardBody className="space-y-4 p-5">
            <div>
              <h1 className="text-base font-semibold tracking-tight">{tab === 'login' ? 'Sign in' : 'Create your account'}</h1>
              <p className="mt-0.5 text-xs text-muted-foreground">Paper trading and historical analysis on NSE/BSE market data.</p>
            </div>
            <Segmented
              value={tab}
              onChange={(t) => {
                setTab(t)
                setError(null)
              }}
              options={[
                { value: 'login', label: 'Sign in' },
                { value: 'register', label: 'Create account' },
              ]}
            />
            <form className="space-y-3" onSubmit={submit} noValidate>
              {tab === 'register' && (
                <Field label="Name">
                  <Input autoComplete="name" value={name} onChange={(e) => setName(e.target.value)} maxLength={120} />
                </Field>
              )}
              <Field label="Email">
                <Input type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
              </Field>
              <Field label="Password" hint={tab === 'register' ? 'At least 10 characters; not a common password' : undefined}>
                <Input type="password" autoComplete={tab === 'login' ? 'current-password' : 'new-password'} required value={password} onChange={(e) => setPassword(e.target.value)} />
              </Field>
              {tab === 'register' && (
                <label className="flex items-start gap-2 text-xs text-muted-foreground">
                  <input type="checkbox" className="mt-0.5" checked={accept} onChange={(e) => setAccept(e.target.checked)} />
                  <span>
                    I agree that TrdoMode stores my email, simulated orders and journal notes to run my paper-trading account, and that I can delete
                    my account and this data at any time from Settings.
                  </span>
                </label>
              )}
              {error && <div role="alert" className="rounded-md border border-down/40 bg-down-soft px-3 py-2 text-xs">{error}</div>}
              <Button type="submit" className="w-full" disabled={busy || !email || !password}>
                {busy ? <Loader2 className="animate-spin" /> : tab === 'login' ? <LogIn /> : <UserPlus />}
                {tab === 'login' ? 'Sign in' : 'Create account'}
              </Button>
            </form>
          </CardBody>
        </Card>
        <Notice tone="info">Orders are simulated — nothing is sent to a broker or exchange. Nothing here is investment advice.</Notice>
      </div>
    </div>
  )
}
