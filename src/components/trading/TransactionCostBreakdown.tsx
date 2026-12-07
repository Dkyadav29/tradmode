import { Link } from 'react-router-dom'
import type { ChargeBreakdown } from '@/types'
import { chargeLabels } from '@/lib/charges'
import { currentMarket } from '@/lib/market'
import { Badge } from '@/components/ui/primitives'
import { cn, fmtINR, toneClass } from '@/lib/utils'
import { useAppStore } from '@/store/useAppStore'

interface Props {
  buy?: ChargeBreakdown
  sell?: ChargeBreakdown
  className?: string
  /** Hide rows that are zero on every leg */
  hideZero?: boolean
  showHeader?: boolean
  /** Show the P&L summary when both legs are present (off for partially closed positions) */
  showPnl?: boolean
}

/** Line-item charges for one or both legs of a trade, plus net P&L when both legs exist. */
export function TransactionCostBreakdown({ buy, sell, className, hideZero = false, showHeader = true, showPnl = true }: Props) {
  const cfg = useAppStore((s) => s.chargeConfig)
  const legs = [buy && { k: 'Buy', b: buy }, sell && { k: 'Sell', b: sell }].filter(Boolean) as { k: string; b: ChargeBreakdown }[]
  const rows = chargeLabels(currentMarket()).filter((r) => !hideZero || legs.some((l) => l.b[r.key] !== 0))
  const both = buy && sell
  const totalCharges = legs.reduce((a, l) => a + l.b.total, 0)
  const gross = both ? sell.turnover - buy.turnover : 0

  return (
    <div className={cn('text-[12px]', className)}>
      {showHeader && (
        <div className="mb-1.5 flex flex-wrap items-center justify-between gap-1">
          <span className="text-[11px] font-medium text-muted-foreground">Estimated charges · {cfg.profileName}{'exchange' in cfg ? ` · ${cfg.exchange}` : ''}</span>
          <Badge tone="warn" title="Rates are configurable and unverified. Validate against your broker's current schedule and prevailing rules.">Estimate</Badge>
        </div>
      )}
      <table className="w-full">
        <thead>
          <tr className="text-[10.5px] text-muted-foreground">
            <th className="py-0.5 text-left font-normal">Item</th>
            {legs.map((l) => (
              <th key={l.k} className="py-0.5 text-right font-normal">{l.k}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          <tr>
            <td className="py-0.5 text-muted-foreground">Gross {both ? 'value' : legs[0]?.k === 'Sell' ? 'sale value' : 'purchase value'}</td>
            {legs.map((l) => (
              <td key={l.k} className="num py-0.5 text-right">{fmtINR(l.b.turnover)}</td>
            ))}
          </tr>
          {rows.map((r) => (
            <tr key={r.key} title={r.hint}>
              <td className="py-0.5 text-muted-foreground">{r.label}</td>
              {legs.map((l) => (
                <td key={l.k} className="num py-0.5 text-right">{fmtINR(l.b[r.key])}</td>
              ))}
            </tr>
          ))}
          <tr className="border-t font-medium">
            <td className="pt-1">Total charges</td>
            {legs.map((l) => (
              <td key={l.k} className="num pt-1 text-right">{fmtINR(l.b.total)}</td>
            ))}
          </tr>
        </tbody>
      </table>
      {both && showPnl && (
        <div className="mt-2 space-y-0.5 rounded-md bg-muted/40 p-2">
          <Row label="Gross P&L" value={gross} />
          <Row label="Total charges (both legs)" value={-totalCharges} />
          <Row label="Net P&L after charges" value={gross - totalCharges} bold />
          <div className="text-[10.5px] text-muted-foreground">Charges are {((totalCharges / (buy.turnover || 1)) * 100).toFixed(3)}% of buy value</div>
        </div>
      )}
      <div className="mt-1.5 text-[10.5px] text-muted-foreground">
        Rates last reviewed: {cfg.lastReviewed}.{' '}
        <Link to="/settings#charges" className="text-primary hover:underline">Configure rates</Link>
      </div>
    </div>
  )
}

function Row({ label, value, bold }: { label: string; value: number; bold?: boolean }) {
  return (
    <div className={cn('flex justify-between', bold && 'font-semibold')}>
      <span className={bold ? '' : 'text-muted-foreground'}>{label}</span>
      <span className={cn('num', toneClass(value))}>{fmtINR(value)}</span>
    </div>
  )
}
