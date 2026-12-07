import { useCallback, useState } from 'react'
import { Activity, CalendarDays, DoorOpen, Gauge, Lock, Milestone, RefreshCw, Scale, ScrollText, ServerCog, ShieldCheck, Siren, SlidersHorizontal, Workflow } from 'lucide-react'
import { Badge, Card, CardBody, CardHeader } from '@/components/ui/primitives'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/overlays'
import { EmptyState, ErrorBoundary, LoadingState, PageHeader } from '@/components/common'
import { Button } from '@/components/ui/button'
import { useAppStore } from '@/store/useAppStore'
import { cn } from '@/lib/utils'
import { fnoApi } from '@/api/fno'
import { ErrorLine, useLoader } from '@/components/fno/shared'
import { Overview } from '@/components/fno/Overview'
import { ConfigPanel } from '@/components/fno/ConfigPanel'
import { Registrations } from '@/components/fno/Registrations'
import { Phases } from '@/components/fno/Phases'
import { Rollouts } from '@/components/fno/Rollouts'
import { Pipeline } from '@/components/fno/Pipeline'
import { Exits } from '@/components/fno/Exits'
import { Contracts } from '@/components/fno/Contracts'
import { ExecutionLog } from '@/components/fno/ExecutionLog'

const TABS = [
  { value: 'overview', label: 'Overview', icon: Gauge },
  { value: 'config', label: 'Configure', icon: SlidersHorizontal },
  { value: 'registrations', label: 'Registrations', icon: ServerCog },
  { value: 'phases', label: 'Phases', icon: Milestone },
  { value: 'rollouts', label: 'Rollouts', icon: Scale },
  { value: 'pipeline', label: 'Pipeline', icon: Workflow },
  { value: 'exits', label: 'Exits', icon: DoorOpen },
  { value: 'contracts', label: 'Contracts & events', icon: CalendarDays },
  { value: 'log', label: 'Execution log', icon: ScrollText },
  { value: 'vetoes', label: 'Vetoes', icon: Activity },
]

/** Admin only. The server enforces this (403 for every mutation); the page also refuses to render for other users. */
export default function LiveFno() {
  const user = useAppStore((s) => s.user)
  if (!user?.isAdmin) {
    return <EmptyState icon={<Lock />} title="Not available" description="The live F&O control room is restricted to admins (the risk owner)." />
  }
  return <ControlRoom />
}

function ControlRoom() {
  const { data: status, error, loading, reload } = useLoader(fnoApi.status)
  const [tab, setTab] = useState('overview')
  const reloadStatus = useCallback(async () => {
    await reload()
  }, [reload])
  const triggered = !!status?.killSwitch.anyTriggered

  return (
    <div className="space-y-3">
      <PageHeader
        title="Live F&O control room"
        description="Configuration, registrations, deployment phases, rollouts, pipeline, exits and the immutable execution log of the live futures & options layer (BRD v2.0)."
        badges={status ? (triggered ? <Badge tone="down"><Siren /> KILL SWITCH TRIGGERED</Badge> : <Badge tone="up"><ShieldCheck /> Kill switch armed</Badge>) : null}
        actions={<Button size="sm" variant="outline" onClick={() => void reload()} disabled={loading}><RefreshCw className={cn(loading && 'animate-spin')} /> Refresh</Button>}
      />
      <ErrorLine error={error} />
      {!status && loading && <LoadingState label="Loading live F&O state" rows={6} />}
      {status && (
        <Tabs value={tab} onValueChange={setTab}>
          <TabsList className="h-auto flex-wrap">
            {TABS.map((t) => (
              <TabsTrigger key={t.value} value={t.value}><t.icon /> {t.label}</TabsTrigger>
            ))}
          </TabsList>
          <div className="mt-3">
            <TabsContent value="overview"><ErrorBoundary label="Overview"><Overview status={status} reload={reloadStatus} onGoTo={setTab} /></ErrorBoundary></TabsContent>
            <TabsContent value="config"><ErrorBoundary label="Configuration"><ConfigPanel status={status} reloadStatus={reloadStatus} /></ErrorBoundary></TabsContent>
            <TabsContent value="registrations"><ErrorBoundary label="Registrations"><Registrations registrations={status.registrations} reload={reloadStatus} /></ErrorBoundary></TabsContent>
            <TabsContent value="phases"><ErrorBoundary label="Phases"><Phases reloadStatus={reloadStatus} /></ErrorBoundary></TabsContent>
            <TabsContent value="rollouts"><ErrorBoundary label="Rollouts"><Rollouts reloadStatus={reloadStatus} /></ErrorBoundary></TabsContent>
            <TabsContent value="pipeline"><ErrorBoundary label="Pipeline"><Pipeline status={status} reloadStatus={reloadStatus} /></ErrorBoundary></TabsContent>
            <TabsContent value="exits"><ErrorBoundary label="Exits"><Exits reloadStatus={reloadStatus} /></ErrorBoundary></TabsContent>
            <TabsContent value="contracts"><ErrorBoundary label="Contracts"><Contracts status={status} reloadStatus={reloadStatus} /></ErrorBoundary></TabsContent>
            <TabsContent value="log"><ErrorBoundary label="Execution log"><ExecutionLog vetoes={status.vetoes} /></ErrorBoundary></TabsContent>
            <TabsContent value="vetoes">
              <Card>
                <CardHeader title="Code-level vetoes (BRD §9)" subtitle="V01–V10 are the ten mandated vetoes; S-codes are the supplementary rejections the BRD specifies elsewhere. Every rejection in the execution log carries one of these codes." />
                <CardBody className="grid gap-2 text-[12px] sm:grid-cols-2 lg:grid-cols-3">
                  {status.vetoes.map((v) => (
                    <div key={v.code} className="rounded-md border p-2">
                      <div className="flex items-center gap-2"><span className={cn('font-mono font-semibold', v.mandated ? 'text-down' : 'text-muted-foreground')}>{v.code}</span>{v.transient && <Badge tone="warn">transient</Badge>}<span className="text-[10.5px] text-muted-foreground">BRD {v.brd}</span></div>
                      <div className="mt-0.5">{v.label}</div>
                      {v.transient && <div className="text-[11px] text-muted-foreground">One retry allowed after the cooldown; a second failure is S09.</div>}
                    </div>
                  ))}
                </CardBody>
              </Card>
            </TabsContent>
          </div>
        </Tabs>
      )}
    </div>
  )
}
