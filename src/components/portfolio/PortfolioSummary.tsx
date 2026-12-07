import { Stat } from '@/components/common'
import { cn, fmtINR, fmtPct } from '@/lib/utils'
import type { usePortfolio } from '@/hooks/usePortfolio'

type PF = ReturnType<typeof usePortfolio>

/** `wide` lays all eight tiles in one row on large screens; use it only for full-width cards. */
export function PortfolioSummary({ pf, compact, wide }: { pf: PF; compact?: boolean; wide?: boolean }) {
  return (
    <div className={compact ? 'grid grid-cols-2 gap-3' : cn('grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-4', wide && '2xl:grid-cols-8')}>
      <Stat label="Portfolio value" value={fmtINR(pf.equity, true)} sub="Cash + marked holdings" />
      <Stat label="Overall return" value={fmtPct(pf.totalReturn)} tone={pf.totalReturn} sub={`on ${fmtINR(pf.initialCash, true)} start`} />
      <Stat label="Day change" value={fmtINR(pf.dayChange, true)} tone={pf.dayChange} sub={fmtPct(pf.dayReturn)} />
      <Stat label="Available cash" value={fmtINR(pf.cash, true)} />
      {!compact && (
        <>
          <Stat label="Invested capital" value={fmtINR(pf.invested, true)} sub="Open qty × avg cost" />
          <Stat label="Unrealised P&L" value={fmtINR(pf.unrealized, true)} tone={pf.unrealized} sub="Before exit charges" />
          <Stat label="Realised P&L (net)" value={fmtINR(pf.realizedNet, true)} tone={pf.realizedNet} sub={`Gross ${fmtINR(pf.realizedGross, true)}`} />
          <Stat label="Charges paid" value={fmtINR(pf.totalCharges)} sub="Estimated" />
        </>
      )}
    </div>
  )
}
