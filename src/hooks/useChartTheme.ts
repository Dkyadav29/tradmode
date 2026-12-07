import { useMemo } from 'react'
import { useAppStore } from '@/store/useAppStore'
import { categorical, rechartsTheme } from '@/lib/chartTheme'

/** Theme-aware chart colors; recomputed whenever the theme toggles. */
export function useChartTheme() {
  const theme = useAppStore((s) => s.theme)
  return useMemo(() => ({ ...rechartsTheme(), series: categorical(), theme }), [theme])
}
