import { useState } from 'react'
import { Link } from 'react-router-dom'
import { Ban } from 'lucide-react'
import { Badge } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { Table, TBody, TD, TH, THead, TR } from '@/components/ui/table'
import { EmptyState } from '@/components/common'
import { Segmented } from '@/components/ui/primitives'
import { fmtDateTimeIST, fmtINR, fmtNum } from '@/lib/utils'
import { useAppStore } from '@/store/useAppStore'

/** Recent simulated orders, optionally scoped to one symbol, with cancel for open orders. */
export function OrderBook({ symbol, limit = 8 }: { symbol?: string; limit?: number }) {
  const orders = useAppStore((s) => s.orders)
  const cancel = useAppStore((s) => s.cancelOrder)
  const [scope, setScope] = useState<'symbol' | 'all'>(symbol ? 'symbol' : 'all')
  const rows = [...orders]
    .filter((o) => scope === 'all' || o.symbol === symbol)
    .sort((a, b) => b.createdAt.localeCompare(a.createdAt))
    .slice(0, limit)

  return (
    <div>
      {symbol && (
        <div className="flex justify-end px-3 pt-2">
          <Segmented value={scope} onChange={setScope} size="xs" options={[{ value: 'symbol', label: symbol }, { value: 'all', label: 'All' }]} />
        </div>
      )}
      {rows.length === 0 ? (
        <EmptyState title="No simulated orders yet" description="Orders you confirm in the ticket appear here." />
      ) : (
        <Table>
          <THead>
            <TR>
              <TH>Time</TH>
              <TH>Symbol</TH>
              <TH>Side</TH>
              <TH>Type</TH>
              <TH className="text-right">Qty</TH>
              <TH className="text-right">Price</TH>
              <TH className="text-right">Charges</TH>
              <TH>Status</TH>
              <TH />
            </TR>
          </THead>
          <TBody>
            {rows.map((o) => (
              <TR key={o.id}>
                <TD className="text-muted-foreground">{o.seeded ? `${o.sessionDate} (seed)` : fmtDateTimeIST(o.createdAt)}</TD>
                <TD className="font-medium"><Link className="hover:underline" to={`/journal/${o.id}`}>{o.symbol}</Link></TD>
                <TD><Badge tone={o.side === 'BUY' ? 'up' : 'down'}>{o.side}</Badge></TD>
                <TD className="text-muted-foreground">{o.orderType} · {o.product}</TD>
                <TD className="num text-right">{o.qty}</TD>
                <TD className="num text-right">{o.price !== null ? fmtNum(o.price) : <span className="text-muted-foreground">@ {fmtNum(o.limitPrice ?? o.triggerPrice ?? 0)}</span>}</TD>
                <TD className="num text-right">{fmtINR(o.charges.total)}</TD>
                <TD><Badge tone={o.status === 'EXECUTED' ? 'up' : o.status === 'OPEN' ? 'warn' : 'muted'}>{o.status}</Badge></TD>
                <TD className="text-right">
                  {o.status === 'OPEN' && (
                    <Button variant="ghost" size="xs" onClick={() => cancel(o.id)}>
                      <Ban /> Cancel
                    </Button>
                  )}
                </TD>
              </TR>
            ))}
          </TBody>
        </Table>
      )}
    </div>
  )
}
