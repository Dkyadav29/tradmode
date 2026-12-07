import { useMemo, useState } from 'react'
import { ArrowDownRight, ArrowUpRight, ChevronDown, ChevronUp, Crosshair, PauseCircle } from 'lucide-react'
import { Card, CardBody, CardHeader } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { Stat } from '@/components/common'
import { getDaily, getQuote } from '@/data/provider'
import { usePortfolio } from '@/hooks/usePortfolio'
import { useMarketVersion } from '@/hooks/useLiveUpdates'
import { RULE, tradeSetup, type TradeSetup } from '@/lib/tradeSetup'
import { cn, fmtNum, fmtPct } from '@/lib/utils'

export interface TicketPreset {
  id: number
  side: 'BUY' | 'SELL'
  qty: number
  stopLoss?: number
  target?: number
  /** Delivery (default) or intraday */
  product?: 'CNC' | 'MIS'
  /** Shown in the ticket's reason field */
  note?: string
}

const STYLE = {
  BUY: { box: 'border-up/40 bg-up/10 text-up', icon: ArrowUpRight },
  SELL: { box: 'border-down/40 bg-down/10 text-down', icon: ArrowDownRight },
  WAIT: { box: 'border-border bg-muted/40 text-muted-foreground', icon: PauseCircle },
} as const

/** Clear BUY / SELL / WAIT call with entry, stop, target and size, and this rule's own past record on the stock. */
export function TradeSetupCard({ symbol, onUse }: { symbol: string; onUse?: (p: TicketPreset) => void }) {
  const [open, setOpen] = useState(false)
  const marketVersion = useMarketVersion()
  const pf = usePortfolio()
  const held = pf.positions.filter((p) => p.symbol === symbol && p.product === 'CNC').reduce((a, p) => a + p.qty, 0)
  const daily = getDaily(symbol)
  const last = getQuote(symbol).last
  const setup: TradeSetup | null = useMemo(
    () => tradeSetup(daily, { price: last, equity: pf.equity, cash: pf.cash, held }),
    // live price moves the levels; the rule itself only changes with new daily bars
    [symbol, daily.length, last, pf.equity, pf.cash, held, marketVersion], // eslint-disable-line react-hooks/exhaustive-deps
  )

  if (!setup) {
    return (
      <Card>
        <CardHeader title="Trade setup" icon={<Crosshair />} />
        <CardBody className="text-[12px] text-muted-foreground">Needs at least {RULE.slow + 40} daily bars of {symbol}; only {daily.length} loaded.</CardBody>
      </Card>
    )
  }

  const st = STYLE[setup.action]
  const Icon = st.icon
  const rec = setup.record
  const edge = rec ? rec.avgReturn - rec.baseAvgReturn : 0

  return (
    <Card>
      <CardHeader title="Trade setup" subtitle={`${symbol} · daily trend rule · as of ${setup.asOf}`} icon={<Crosshair />} />
      <CardBody className="space-y-3 text-[12px]">
        <div className={cn('flex items-center gap-2 rounded-md border px-3 py-2', st.box)}>
          <Icon className="size-6 shrink-0" />
          <div className="min-w-0">
            <div className="text-[18px] font-bold leading-tight">{setup.action === 'WAIT' && setup.trend === 'DOWN' ? 'AVOID' : setup.action}</div>
            <div className="text-[11.5px] leading-snug text-foreground">{setup.headline}</div>
          </div>
        </div>

        {setup.action === 'BUY' && (
          <div className="grid grid-cols-2 gap-3">
            <Stat label="Entry (buy near)" value={fmtNum(setup.entry)} />
            <Stat label="Quantity" value={setup.qty} sub={`risks ${(RULE.riskPerTrade * 100).toFixed(0)}% of equity`} />
            <Stat label="Stop-loss (exit if below)" value={fmtNum(setup.stopLoss)} sub={fmtPct(setup.stopLoss / setup.entry - 1)} tone={-1} />
            <Stat label="Target (book profit)" value={fmtNum(setup.target)} sub={fmtPct(setup.target / setup.entry - 1)} tone={1} />
          </div>
        )}
        {setup.action === 'SELL' && (
          <div className="grid grid-cols-2 gap-3">
            <Stat label="Exit price (sell near)" value={fmtNum(setup.entry)} />
            <Stat label="Quantity" value={setup.qty} sub="your whole delivery holding" />
          </div>
        )}

        <ul className="list-disc space-y-1 pl-4 text-[11.5px] leading-snug">
          {setup.reasons.map((r) => <li key={r}>{r}</li>)}
        </ul>

        {setup.action === 'BUY' && (
          <p className="text-[11px] text-muted-foreground">
            Plan: buy near {fmtNum(setup.entry)}. Sell at {fmtNum(setup.target)} (profit) or {fmtNum(setup.stopLoss)} (loss), whichever comes first. If neither is hit in {RULE.maxHold} sessions, sell anyway.
            Reward : risk = {(setup.rewardPerShare / setup.riskPerShare).toFixed(1)} : 1.
          </p>
        )}

        {onUse && setup.action !== 'WAIT' && setup.qty > 0 && (
          <Button
            variant={setup.action === 'BUY' ? 'buy' : 'sell'}
            size="sm"
            className="w-full"
            onClick={() => onUse({ id: Date.now(), side: setup.action as 'BUY' | 'SELL', qty: setup.qty, stopLoss: setup.action === 'BUY' ? setup.stopLoss : undefined, target: setup.action === 'BUY' ? setup.target : undefined })}
          >
            Fill order ticket ({setup.action} {setup.qty})
          </Button>
        )}

        <div className="rounded-md border p-2">
          <div className="mb-1.5 font-medium">This rule on {symbol} in the past</div>
          {rec ? (
            <>
              <div className="grid grid-cols-3 gap-2">
                <Stat label="Trades" value={rec.trades} sub={`avg ${rec.avgHold.toFixed(0)} sessions`} />
                <Stat label="Won" value={fmtPct(rec.winRate, 0, false)} sub={`any-day entry ${fmtPct(rec.baseWinRate, 0, false)}`} tone={rec.winRate - rec.baseWinRate} />
                <Stat label="Avg per trade" value={fmtPct(rec.avgReturn)} sub={`${rec.avgR >= 0 ? '+' : ''}${rec.avgR.toFixed(2)} R after costs`} tone={rec.avgReturn} />
              </div>
              <p className="mt-1.5 text-[10.5px] leading-snug text-muted-foreground">
                {edge > 0.001
                  ? `On this stock the rule did ${fmtPct(edge)} better per trade than entering on a random day with the same stop and target.`
                  : `On this stock the rule did no better than entering on a random day (${fmtPct(rec.baseAvgReturn)} per trade) — treat signals here with caution.`}
              </p>
              <button type="button" className="mt-1 flex items-center gap-1 text-[11px] text-primary" onClick={() => setOpen((o) => !o)}>
                {open ? <ChevronUp className="size-3" /> : <ChevronDown className="size-3" />} Last {rec.lastTrades.length} trades
              </button>
              {open && (
                <table className="mt-1 w-full text-[11px]">
                  <tbody>
                    {rec.lastTrades.map((t) => (
                      <tr key={t.entryDate} className="border-t">
                        <td className="py-0.5">{t.entryDate}</td>
                        <td className="num">{fmtNum(t.entry)} → {fmtNum(t.exit)}</td>
                        <td className="text-muted-foreground">{t.reason}</td>
                        <td className={cn('num text-right', t.ret > 0 ? 'text-up' : 'text-down')}>{fmtPct(t.ret)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </>
          ) : (
            <p className="text-muted-foreground">The rule never triggered on {symbol}'s history, so it has no track record here.</p>
          )}
        </div>

        <p className="text-[10.5px] leading-snug text-muted-foreground">
          Rule: BUY when price &gt; 50-day avg &gt; 200-day avg and RSI is {RULE.rsiLow}–{RULE.rsiHigh}; stop {RULE.stopAtr}× ATR below, target {RULE.targetAtr}× ATR above, max {RULE.maxHold} sessions; {(RULE.cost * 100).toFixed(2)}% costs per trade.
          Roughly half of trades lose even when the rule works — profit comes from cutting losses at the stop. Paper trading only; not investment advice.
        </p>
      </CardBody>
    </Card>
  )
}
