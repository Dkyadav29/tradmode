import { useMemo } from 'react'
import { useAppStore } from '@/store/useAppStore'
import { derivePortfolio, equityHistory, holdingViews } from '@/lib/portfolio'

/** Derived, memoised portfolio state from the order ledger. */
export function usePortfolio() {
  const orders = useAppStore((s) => s.orders)
  const initialCash = useAppStore((s) => s.initialCash)
  const marketVersion = useAppStore((s) => s.marketVersion)
  const tickVersion = useAppStore((s) => s.tickVersion)
  return useMemo(() => {
    const state = derivePortfolio(orders, initialCash)
    const holdings = holdingViews(state)
    const marketValue = holdings.reduce((a, h) => a + h.marketValue, 0)
    const invested = holdings.reduce((a, h) => a + h.invested, 0)
    const unrealized = holdings.reduce((a, h) => a + h.unrealized, 0)
    const dayChange = holdings.reduce((a, h) => a + h.dayChange, 0)
    const equity = state.cash + marketValue
    const curve = equityHistory(orders, initialCash)
    return {
      ...state,
      orders,
      initialCash,
      holdings,
      marketValue,
      invested,
      unrealized,
      dayChange,
      equity,
      curve,
      totalReturn: equity / initialCash - 1,
      dayReturn: equity - dayChange > 0 ? dayChange / (equity - dayChange) : 0,
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [orders, initialCash, marketVersion, tickVersion])
}
