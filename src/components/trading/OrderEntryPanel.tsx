import { useEffect, useMemo, useRef, useState } from 'react'
import { useForm, useWatch } from 'react-hook-form'
import { zodResolver } from '@hookform/resolvers/zod'
import { z } from 'zod'
import { Info } from 'lucide-react'
import type { OrderType, ProductType, Side } from '@/types'
import { getQuote } from '@/data/provider'
import { computeCharges, roundTrip, breakevenPrice } from '@/lib/charges'
import { Button } from '@/components/ui/button'
import { Field, Input, Segmented, Textarea } from '@/components/ui/primitives'
import { PaperBadge } from '@/components/common'
import { cn, fmtINR, fmtNum, toneClass } from '@/lib/utils'
import { useAppStore, type OrderInput } from '@/store/useAppStore'
import { usePortfolio } from '@/hooks/usePortfolio'
import { TradeConfirmationModal } from './TradeConfirmationModal'
import type { ChartPriceLine } from '@/components/stock/StockChart'
import { useMarketVersion } from '@/hooks/useLiveUpdates'
import { cur, marketInfo, toTick } from '@/lib/market'
import { useTickVersion } from '@/hooks/useLiveTicks'
import type { TicketPreset } from './TradeSetupCard'

const num = (msg: string) =>
  z.preprocess((v) => (v === '' || v === null || v === undefined || Number.isNaN(v) ? undefined : Number(v)), z.number({ invalid_type_error: msg }).positive(msg).optional())

function makeSchema(side: Side, orderType: OrderType, ltp: number) {
  return z
    .object({
      qty: z.preprocess((v) => (v === '' ? undefined : Number(v)), z.number({ required_error: 'Enter a quantity', invalid_type_error: 'Enter a quantity' }).int('Whole shares only').positive('Must be at least 1').max(1_000_000, 'Too large for the simulator')),
      limitPrice: num('Enter a valid price'),
      triggerPrice: num('Enter a valid trigger'),
      stopLoss: num('Enter a valid stop-loss'),
      target: num('Enter a valid target'),
      rationale: z.string().max(500).optional(),
    })
    .superRefine((v, ctx) => {
      if (orderType === 'LIMIT' && !v.limitPrice) ctx.addIssue({ code: 'custom', path: ['limitPrice'], message: 'Limit price is required' })
      if (orderType === 'SL' && !v.triggerPrice) ctx.addIssue({ code: 'custom', path: ['triggerPrice'], message: 'Trigger price is required' })
      if (orderType === 'SL' && v.triggerPrice) {
        if (side === 'BUY' && v.triggerPrice <= ltp * 0.5) ctx.addIssue({ code: 'custom', path: ['triggerPrice'], message: 'Trigger looks far from the last price' })
        if (side === 'SELL' && v.triggerPrice >= ltp * 1.5) ctx.addIssue({ code: 'custom', path: ['triggerPrice'], message: 'Trigger looks far from the last price' })
      }
      for (const k of ['limitPrice', 'triggerPrice', 'stopLoss', 'target'] as const) {
        const p = v[k]
        if (p && Math.abs(Math.round(p / marketInfo().tick) - p / marketInfo().tick) > 1e-6) ctx.addIssue({ code: 'custom', path: [k], message: `Use a tick size of ${cur()}${marketInfo().tick.toFixed(2)}` })
      }
      const entry = orderType === 'MARKET' ? ltp : (v.limitPrice ?? v.triggerPrice ?? ltp)
      if (side === 'BUY') {
        if (v.stopLoss && v.stopLoss >= entry) ctx.addIssue({ code: 'custom', path: ['stopLoss'], message: 'Stop-loss must be below the entry price' })
        if (v.target && v.target <= entry) ctx.addIssue({ code: 'custom', path: ['target'], message: 'Target must be above the entry price' })
      }
    })
}

type FormValues = { qty: number | string; limitPrice?: number | string; triggerPrice?: number | string; stopLoss?: number | string; target?: number | string; rationale?: string }

const n = (v: unknown) => {
  const x = typeof v === 'string' ? parseFloat(v) : (v as number)
  return Number.isFinite(x) && x > 0 ? x : undefined
}

export function OrderEntryPanel({ symbol, onLinesChange, presetSide, preset }: { symbol: string; onLinesChange?: (l: ChartPriceLine[]) => void; presetSide?: Side; preset?: TicketPreset | null }) {
  const [side, setSide] = useState<Side>(presetSide ?? 'BUY')
  const [orderType, setOrderType] = useState<OrderType>('LIMIT')
  const [product, setProduct] = useState<ProductType>('CNC')
  const [pending, setPending] = useState<OrderInput | null>(null)
  const cfg = useAppStore((s) => s.chargeConfig)
  const pf = usePortfolio()
  useMarketVersion()
  useTickVersion()
  const q = getQuote(symbol)
  const ltp = q.last

  const schema = useMemo(() => makeSchema(side, orderType, ltp), [side, orderType, ltp])
  const form = useForm<FormValues>({
    resolver: zodResolver(schema),
    mode: 'onChange',
    defaultValues: { qty: 10, limitPrice: ltp, triggerPrice: '', stopLoss: toTick(ltp * 0.95), target: toTick(ltp * 1.1), rationale: '' },
  })
  const { register, handleSubmit, formState, reset, trigger } = form
  const v = useWatch({ control: form.control })

  // Reset ticket when the instrument changes; a trade-setup preset for this stock fills qty, stop and target.
  const presetRef = useRef<TicketPreset | null>(null)
  useEffect(() => {
    presetRef.current = null
  }, [symbol])
  useEffect(() => {
    if (preset) {
      presetRef.current = preset
      setSide(preset.side)
      setOrderType('LIMIT')
      setProduct(preset.product ?? 'CNC')
    }
  }, [preset])
  useEffect(() => {
    const p = presetRef.current
    reset({
      qty: p?.qty ?? 10,
      limitPrice: ltp,
      triggerPrice: '',
      stopLoss: p?.stopLoss ?? toTick(ltp * 0.95),
      target: p?.target ?? toTick(ltp * 1.1),
      rationale: p ? p.note ?? `Trade setup ${p.side}${p.stopLoss ? `: stop ${p.stopLoss}, target ${p.target}` : ''}` : '',
    })
  }, [symbol, ltp, reset, preset])

  useEffect(() => {
    void trigger()
  }, [side, orderType, trigger])

  const qty = Math.floor(n(v.qty) ?? 0)
  const limit = n(v.limitPrice)
  const trig = n(v.triggerPrice)
  const stop = n(v.stopLoss)
  const target = n(v.target)
  const price = orderType === 'MARKET' ? ltp : orderType === 'LIMIT' ? (limit ?? ltp) : (limit ?? trig ?? ltp)
  const charges = computeCharges(cfg, { side, product, qty, price })
  const value = qty * price
  const totalCost = side === 'BUY' ? value + charges.total : value - charges.total
  const position = pf.positions.find((p) => p.symbol === symbol && p.product === product)
  const held = position?.qty ?? 0
  const maxAffordable = Math.max(0, Math.floor(pf.cash / (price * 1.002)))

  const atTarget = side === 'BUY' && target && qty ? roundTrip(cfg, product, qty, price, target) : null
  const atStop = side === 'BUY' && stop && qty ? roundTrip(cfg, product, qty, price, stop) : null
  const rr = atTarget && atStop && atStop.netPnl < 0 ? atTarget.netPnl / -atStop.netPnl : null
  const riskPct = atStop ? (-atStop.netPnl / pf.equity) * 100 : null
  const be = side === 'BUY' && qty ? breakevenPrice(cfg, product, qty, price) : NaN
  const sellPnl = side === 'SELL' && position && qty ? (price - position.avgPrice) * Math.min(qty, held) - charges.total - (position.openBuyCharges * Math.min(qty, held)) / (held || 1) : null

  const linesKey = `${side}|${price}|${stop}|${target}`
  useEffect(() => {
    if (!onLinesChange) return
    const lines: ChartPriceLine[] = [{ price, title: side === 'BUY' ? 'Buy' : 'Sell', tone: 'primary' }]
    if (side === 'BUY' && stop) lines.push({ price: stop, title: 'Stop', tone: 'down', dashed: true })
    if (side === 'BUY' && target) lines.push({ price: target, title: 'Target', tone: 'up', dashed: true })
    onLinesChange(lines)
    // linesKey captures every value used above
  }, [linesKey, onLinesChange])

  const onSubmit = handleSubmit((vals) => {
    setPending({
      symbol,
      side,
      orderType,
      product,
      qty: Number(vals.qty),
      limitPrice: orderType === 'MARKET' ? undefined : n(vals.limitPrice),
      triggerPrice: orderType === 'SL' ? n(vals.triggerPrice) : undefined,
      stopLoss: side === 'BUY' ? n(vals.stopLoss) : undefined,
      target: side === 'BUY' ? n(vals.target) : undefined,
      rationale: vals.rationale?.trim() || undefined,
    })
  })

  const err = (k: keyof FormValues) => formState.errors[k]?.message as string | undefined
  const blocked = q.status !== 'ACTIVE'
  const sellBlocked = side === 'SELL' && held === 0

  return (
    <form onSubmit={onSubmit} className="flex flex-col gap-2.5" noValidate>
      <div className="grid grid-cols-2 gap-1 rounded-md bg-muted/40 p-0.5">
        {(['BUY', 'SELL'] as Side[]).map((s) => (
          <button
            key={s}
            type="button"
            onClick={() => setSide(s)}
            className={cn('h-7 rounded text-xs font-semibold transition-colors', side === s ? (s === 'BUY' ? 'bg-up text-white' : 'bg-down text-white') : 'text-muted-foreground hover:text-foreground')}
          >
            {s === 'BUY' ? 'Buy' : 'Sell'}
          </button>
        ))}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2">
        <Segmented<OrderType> value={orderType} onChange={setOrderType} options={[{ value: 'MARKET', label: 'Market' }, { value: 'LIMIT', label: 'Limit' }, { value: 'SL', label: 'Stop-loss' }]} />
        {marketInfo().hasIntraday ? (
          <Segmented<ProductType> value={product} onChange={setProduct} options={[{ value: 'CNC', label: 'Delivery', title: 'CNC – delivery' }, { value: 'MIS', label: 'Intraday', title: 'MIS – intraday, squared off at 15:20 IST' }]} />
        ) : (
          <span className="text-[11px] text-muted-foreground" title="US stocks are bought in a cash account and can be held any length of time">Cash account</span>
        )}
      </div>

      <div className="grid grid-cols-2 gap-2">
        <Field label="Quantity" hint={side === 'BUY' ? `Max ≈ ${maxAffordable}` : `Held ${held}`} error={err('qty')}>
          <Input type="number" inputMode="numeric" min={1} step={1} {...register('qty')} />
        </Field>
        {orderType === 'MARKET' ? (
          <Field label="Price" hint="Market">
            <Input value={fmtNum(ltp)} disabled readOnly />
          </Field>
        ) : (
          <Field label={orderType === 'SL' ? 'Limit price (optional)' : 'Limit price'} error={err('limitPrice')}>
            <Input type="number" step={marketInfo().tick} {...register('limitPrice')} />
          </Field>
        )}
        {orderType === 'SL' && (
          <Field label="Trigger price" error={err('triggerPrice')} className="col-span-2">
            <Input type="number" step={marketInfo().tick} {...register('triggerPrice')} />
          </Field>
        )}
        {side === 'BUY' && (
          <>
            <Field label="Stop-loss" error={err('stopLoss')}>
              <Input type="number" step={marketInfo().tick} {...register('stopLoss')} />
            </Field>
            <Field label="Target" error={err('target')}>
              <Input type="number" step={marketInfo().tick} {...register('target')} />
            </Field>
          </>
        )}
      </div>

      <Field label="Rationale (saved to journal)">
        <Textarea rows={2} placeholder="Why this trade? What would prove it wrong?" {...register('rationale')} />
      </Field>

      <div className="space-y-1 rounded-md border bg-muted/20 p-2 text-[12px]">
        <Line label="Estimated order value" value={fmtINR(value)} />
        <Line label="Estimated charges" value={fmtINR(charges.total)} title={`Brokerage ${fmtINR(charges.brokerage)} · STT ${fmtINR(charges.stt)} · Exch ${fmtINR(charges.exchangeTxn)} · GST ${fmtINR(charges.gst)} · SEBI ${fmtINR(charges.sebi)} · Stamp ${fmtINR(charges.stampDuty)} · DP ${fmtINR(charges.dp)}`} />
        <Line label={side === 'BUY' ? 'Total estimated cost' : 'Estimated proceeds'} value={fmtINR(totalCost)} strong />
        <div className="my-1 h-px bg-border" />
        <Line label="Available cash (simulated)" value={fmtINR(pf.cash)} />
        {side === 'BUY' && (
          <>
            <Line label="Breakeven sell price" value={Number.isFinite(be) ? fmtNum(be) : '—'} />
            <Line label="Est. net P&L at target" value={atTarget ? fmtINR(atTarget.netPnl) : '—'} tone={atTarget?.netPnl} />
            <Line label="Est. net P&L at stop-loss" value={atStop ? fmtINR(atStop.netPnl) : '—'} tone={atStop?.netPnl} />
            <Line label="Risk : reward (after charges)" value={rr ? `1 : ${rr.toFixed(2)}` : '—'} />
            <Line label="Risk as % of equity" value={riskPct !== null ? `${riskPct.toFixed(2)}%` : '—'} />
          </>
        )}
        {side === 'SELL' && position && <Line label={`Est. realised P&L vs avg ${fmtNum(position.avgPrice)}`} value={sellPnl !== null ? fmtINR(sellPnl) : '—'} tone={sellPnl ?? 0} />}
      </div>

      {orderType !== 'MARKET' && (
        <p className="flex gap-1.5 text-[11px] text-muted-foreground">
          <Info className="mt-0.5 size-3 shrink-0" />
          Marketable limit orders fill at the latest price ({fmtNum(ltp)}). Others rest as open orders: the server fills them when the market crosses your price during the session, and cancels them at the close.
        </p>
      )}
      {sellBlocked && <p className="text-[11px] text-warn">No {product === 'CNC' ? 'delivery' : 'intraday'} holding in {symbol}. Short selling is not simulated.</p>}
      {blocked && <p className="text-[11px] text-down">{symbol} is {q.status.toLowerCase()}; orders are blocked.</p>}

      <Button type="submit" variant={side === 'BUY' ? 'buy' : 'sell'} size="lg" disabled={blocked || sellBlocked || !formState.isValid}>
        Review simulated {side === 'BUY' ? 'buy' : 'sell'}
      </Button>
      <div className="flex justify-center">
        <PaperBadge />
      </div>

      <TradeConfirmationModal
        input={pending}
        estPrice={price}
        onClose={(placed) => {
          setPending(null)
          if (placed) reset({ ...form.getValues(), rationale: '' })
        }}
      />
    </form>
  )
}

function Line({ label, value, strong, tone, title }: { label: string; value: string; strong?: boolean; tone?: number; title?: string }) {
  return (
    <div className={cn('flex justify-between gap-2', strong && 'font-semibold')} title={title}>
      <span className={strong ? '' : 'text-muted-foreground'}>{label}</span>
      <span className={cn('num', tone !== undefined && toneClass(tone))}>{value}</span>
    </div>
  )
}
