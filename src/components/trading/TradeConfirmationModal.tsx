import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { CheckCircle2, Clock, FlaskConical, Loader2, Send, ShieldAlert, XCircle } from 'lucide-react'
import type { Order } from '@/types'
import { api, ApiError, clientId } from '@/api/client'
import { currentMarket } from '@/lib/market'
import type { Connection } from '@/pages/Brokers'
import { computeCharges } from '@/lib/charges'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent } from '@/components/ui/overlays'
import { Badge } from '@/components/ui/primitives'
import { Notice } from '@/components/common'
import { fmtDateTimeIST, fmtINR, fmtNum } from '@/lib/utils'
import { useAppStore, type OrderInput } from '@/store/useAppStore'
import { TransactionCostBreakdown } from './TransactionCostBreakdown'

const TYPE_LABEL = { MARKET: 'Market', LIMIT: 'Limit', SL: 'Stop-loss' } as const

export function TradeConfirmationModal({ input, estPrice, onClose }: { input: OrderInput | null; estPrice: number; onClose: (placed: boolean) => void }) {
  const cfg = useAppStore((s) => s.chargeConfig)
  const placeOrder = useAppStore((s) => s.placeOrder)
  const [result, setResult] = useState<{ order?: Order; error?: string; live?: { broker: string; brokerOrderId: string; status: string } } | null>(null)
  const [busy, setBusy] = useState(false)
  // Destination: the paper account, or a connected broker with live orders switched on (same market).
  const [liveBrokers, setLiveBrokers] = useState<Connection[]>([])
  const [dest, setDest] = useState<'paper' | number>('paper')
  const [understood, setUnderstood] = useState(false)
  // One idempotency key per confirmation: a retried or double-clicked submit can never create two orders.
  const clientOrderId = useMemo(() => (input ? clientId('ord') : ''), [input])

  useEffect(() => {
    if (!input) return
    setResult(null)
    setDest('paper')
    setUnderstood(false)
    api<Connection[]>('/brokers')
      .then((cs) => setLiveBrokers(cs.filter((c) => c.liveTrading && c.status === 'CONNECTED' && c.market === currentMarket())))
      .catch(() => setLiveBrokers([]))
  }, [input])

  if (!input) return null
  const charges = computeCharges(cfg, { side: input.side, product: input.product, qty: input.qty, price: estPrice })
  const close = () => {
    if (!busy) onClose(!!result?.order)
  }
  const live = dest === 'paper' ? null : liveBrokers.find((b) => b.id === dest) ?? null
  const confirm = async () => {
    setBusy(true)
    if (live) {
      try {
        const r = await api<{ order: { brokerOrderId: string; status: string } }>(`/brokers/${live.id}/orders`, {
          method: 'POST',
          body: { clientOrderId: clientOrderId.replace(/^ord_/, 'live_'), symbol: input.symbol, side: input.side, orderType: input.orderType, product: input.product, qty: input.qty, limitPrice: input.limitPrice ?? null, triggerPrice: input.triggerPrice ?? null, confirm: true },
        })
        setResult({ live: { broker: live.brokerName, brokerOrderId: r.order.brokerOrderId, status: r.order.status } })
      } catch (e) {
        setResult({ error: e instanceof ApiError || e instanceof Error ? e.message : String(e) })
      }
      setBusy(false)
      return
    }
    const r = await placeOrder(input, clientOrderId)
    setBusy(false)
    setResult(r.ok ? { order: r.order } : { error: r.error })
  }

  return (
    <Dialog open={!!input} onOpenChange={(o) => !o && close()}>
      <DialogContent
        title={result?.live ? 'Live order sent' : result?.order ? 'Simulated order recorded' : live ? `Confirm LIVE ${input.side.toLowerCase()}` : `Confirm simulated ${input.side.toLowerCase()}`}
        description={live ? `This sends a real order to ${live.brokerName}${live.environment === 'paper' ? ' (paper environment)' : ' with real money'}.` : 'Paper-trading simulation. No order is sent to any broker or exchange.'}
      >
        {!result && (
          <div className="space-y-3 p-4">
            <div className="grid grid-cols-2 gap-x-4 gap-y-1.5 text-[12.5px]">
              <KV k="Instrument" v={<span className="font-semibold">{input.symbol}</span>} />
              <KV k="Side" v={<Badge tone={input.side === 'BUY' ? 'up' : 'down'}>{input.side}</Badge>} />
              <KV k="Order type" v={TYPE_LABEL[input.orderType]} />
              <KV k="Product" v={input.product === 'CNC' ? 'Delivery (CNC)' : 'Intraday (MIS)'} />
              <KV k="Quantity" v={<span className="num">{input.qty}</span>} />
              <KV k="Est. price" v={<span className="num">{fmtNum(estPrice)}</span>} />
              {input.triggerPrice && <KV k="Trigger" v={<span className="num">{fmtNum(input.triggerPrice)}</span>} />}
              {input.stopLoss && <KV k="Stop-loss" v={<span className="num text-down">{fmtNum(input.stopLoss)}</span>} />}
              {input.target && <KV k="Target" v={<span className="num text-up">{fmtNum(input.target)}</span>} />}
            </div>
            <div className="rounded-md border p-2.5">
              <TransactionCostBreakdown {...(input.side === 'BUY' ? { buy: charges } : { sell: charges })} hideZero />
              <div className="mt-2 flex justify-between border-t pt-1.5 text-[13px] font-semibold">
                <span>{input.side === 'BUY' ? 'Total estimated cost' : 'Estimated proceeds'}</span>
                <span className="num">{fmtINR(input.side === 'BUY' ? charges.turnover + charges.total : charges.turnover - charges.total)}</span>
              </div>
            </div>
            {input.rationale && <div className="rounded-md bg-muted/40 p-2 text-xs"><span className="text-muted-foreground">Rationale: </span>{input.rationale}</div>}
            {liveBrokers.length > 0 && (
              <div className="space-y-1.5 rounded-md border p-2.5">
                <div className="text-[11px] font-medium text-muted-foreground">Send to</div>
                <div className="flex flex-wrap gap-1.5">
                  <button onClick={() => setDest('paper')} aria-pressed={dest === 'paper'} className={`rounded-md border px-2 py-1 text-xs ${dest === 'paper' ? 'border-primary bg-primary/15 text-primary' : 'text-muted-foreground'}`}>Paper account (simulated)</button>
                  {liveBrokers.map((b) => (
                    <button key={b.id} onClick={() => setDest(b.id)} aria-pressed={dest === b.id} className={`rounded-md border px-2 py-1 text-xs ${dest === b.id ? 'border-down bg-down-soft text-down' : 'text-muted-foreground'}`}>
                      {b.brokerName} · {b.environment === 'paper' ? 'broker paper' : 'LIVE'}
                    </button>
                  ))}
                </div>
                {live && (
                  <label className="flex items-start gap-2 text-xs">
                    <input type="checkbox" className="mt-0.5" checked={understood} onChange={(e) => setUnderstood(e.target.checked)} />
                    <span>I understand this places a real order with {live.brokerName} (limit {live.maxOrderValue.toLocaleString()} per order, {live.liveOrdersToday}/{live.maxOrdersPerDay} today). Charges shown above are TrdoMode estimates; the broker's contract note is final.</span>
                  </label>
                )}
              </div>
            )}
            {!live && <Notice tone="info">The server fills at the latest exchange price it holds (refreshed during market hours), so the fill can differ from this estimate. Real executions also differ because of slippage, partial fills, circuit limits and current charge schedules.</Notice>}
            <div className="flex justify-end gap-2">
              <Button variant="outline" onClick={close} disabled={busy}>Cancel</Button>
              {live ? (
                <Button variant="destructive" disabled={busy || !understood} onClick={() => void confirm()}>
                  {busy ? <Loader2 className="animate-spin" /> : <ShieldAlert />} Send LIVE {input.side.toLowerCase()} to {live.brokerName.split(' ')[0]}
                </Button>
              ) : (
                <Button variant={input.side === 'BUY' ? 'buy' : 'sell'} disabled={busy} onClick={() => void confirm()}>
                  {busy ? <Loader2 className="animate-spin" /> : <FlaskConical />} Confirm simulated {input.side.toLowerCase()}
                </Button>
              )}
            </div>
          </div>
        )}

        {result?.live && (
          <div className="space-y-3 p-4">
            <div className="flex items-start gap-2 rounded-md border bg-muted/30 p-3 text-[13px]">
              <Send className="mt-0.5 size-4 text-primary" />
              <div>
                <div className="font-semibold">Sent to {result.live.broker} · {result.live.status}</div>
                <div className="text-xs text-muted-foreground">Broker order ID {result.live.brokerOrderId || '—'}. Track fills and cancel it in Broker Accounts; the broker's order book is the final record.</div>
              </div>
            </div>
            <div className="flex flex-wrap justify-end gap-2">
              <Button variant="outline" asChild><Link to="/brokers">Open Broker Accounts</Link></Button>
              <Button onClick={() => onClose(false)}>Done</Button>
            </div>
          </div>
        )}

        {result?.error && (
          <div className="space-y-3 p-4">
            <div className="flex items-start gap-2 rounded-md border border-down/40 bg-down-soft p-3 text-[13px]">
              <XCircle className="mt-0.5 size-4 shrink-0 text-down" />
              <div>
                <div className="font-semibold">Order not accepted</div>
                <div className="text-xs text-muted-foreground">{result.error}</div>
              </div>
            </div>
            <div className="flex justify-end">
              <Button variant="outline" onClick={close}>Close</Button>
            </div>
          </div>
        )}

        {result?.order && (
          <div className="space-y-3 p-4">
            <div className="flex items-start gap-2 rounded-md border bg-muted/30 p-3">
              {result.order.status === 'EXECUTED' ? <CheckCircle2 className="mt-0.5 size-4 text-up" /> : <Clock className="mt-0.5 size-4 text-warn" />}
              <div className="text-[13px]">
                <div className="font-semibold">{result.order.status === 'EXECUTED' ? 'Executed (simulated)' : 'Open (simulated, resting)'}</div>
                <div className="text-xs text-muted-foreground">Order ID {result.order.id}</div>
              </div>
            </div>
            <div className="grid grid-cols-2 gap-x-4 gap-y-1.5 text-[12.5px]">
              <KV k="Status" v={<Badge tone={result.order.status === 'EXECUTED' ? 'up' : 'warn'}>{result.order.status}</Badge>} />
              <KV k="Timestamp" v={fmtDateTimeIST(result.order.createdAt)} />
              <KV k="Quantity" v={<span className="num">{result.order.qty}</span>} />
              <KV k="Execution price" v={<span className="num">{result.order.price !== null ? fmtNum(result.order.price) : 'Pending'}</span>} />
              <KV k="Estimated charges" v={<span className="num">{fmtINR(result.order.charges.total)}</span>} />
              <KV k="Session" v={result.order.sessionDate} />
            </div>
            {result.order.priceBasis && <p className="text-[11px] text-muted-foreground">Fill price: {result.order.priceBasis}</p>}
            <div className="flex flex-wrap justify-end gap-2">
              <Button variant="outline" asChild><Link to="/journal">Open journal</Link></Button>
              <Button variant="outline" asChild><Link to="/portfolio">View portfolio</Link></Button>
              <Button onClick={close}>Done</Button>
            </div>
          </div>
        )}
      </DialogContent>
    </Dialog>
  )
}

function KV({ k, v }: { k: string; v: ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-2 border-b border-border/50 py-0.5">
      <span className="text-muted-foreground">{k}</span>
      <span>{v}</span>
    </div>
  )
}
