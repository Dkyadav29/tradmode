import { create } from 'zustand'
import { persist, createJSONStorage } from 'zustand/middleware'
import type { AnalysisSnapshot, AnyChargeConfig, Interval, Order, OrderType, ProductType, RiskThresholds, Side, Timeframe } from '@/types'
import { MARKETS, cur, currentMarket, setCurrentMarket, type MarketCode } from '@/lib/market'
import { DEFAULT_CHARGE_CONFIG } from '@/lib/charges'
import { api, ApiError, session } from '@/api/client'
import type { ChargeSettings, MePayload, OrderResponse, SessionUser } from '@/api/types'
import { uid } from '@/lib/utils'

export type Mode = 'manual' | 'ai'
export type Theme = 'dark' | 'light'
export type StartPage = 'trade' | 'dashboard'

export interface Notification {
  id: string
  title: string
  body: string
  time: string
  read: boolean
  tone: 'info' | 'success' | 'warn'
}

export interface Indicators {
  sma: boolean
  ema: boolean
  rsi: boolean
  macd: boolean
  volume: boolean
}

export interface OrderInput {
  symbol: string
  side: Side
  orderType: OrderType
  product: ProductType
  qty: number
  limitPrice?: number
  triggerPrice?: number
  stopLoss?: number
  target?: number
  rationale?: string
}

export type OrderResult = { ok: true; order: Order } | { ok: false; error: string; order?: Order }

export const DEFAULT_RISK: RiskThresholds = { maxPositionPct: 25, maxSectorPct: 40, maxRiskPerTradePct: 2, maxPortfolioDrawdownPct: 15 }

interface AppState {
  // ---- UI preferences (kept in this browser)
  theme: Theme
  mode: Mode
  selectedSymbol: string
  /** India or US: switches prices, paper account, charges and calendar */
  market: MarketCode
  /** True while switching markets */
  switchingMarket: boolean
  recent: string[]
  timeframe: Timeframe
  interval: Interval
  indicators: Indicators
  analyses: Record<string, AnalysisSnapshot>
  notifications: Notification[]
  sidebarCollapsed: boolean
  /** Screen opened after sign-in */
  startPage: StartPage
  /** Increments whenever market data or news is refreshed; components subscribe to re-render */
  marketVersion: number
  /** Increments (at most once a second) when live ticks move prices */
  tickVersion: number

  // ---- Server-backed account state
  user: SessionUser | null
  initialCash: number
  ledgerEpoch: number
  orders: Order[]
  watchlist: string[]
  chargeConfig: AnyChargeConfig
  /** Last /me payload, to re-derive per-market starting cash */
  profile: MePayload | null
  chargeSource: ChargeSettings['source'] | null
  risk: RiskThresholds

  setTheme: (t: Theme) => void
  setMode: (m: Mode) => void
  selectSymbol: (s: string) => void
  toggleWatch: (s: string) => void
  setChart: (p: Partial<Pick<AppState, 'timeframe' | 'interval'>>) => void
  toggleIndicator: (k: keyof Indicators) => void
  saveAnalysis: (symbol: string, a: AnalysisSnapshot) => void
  markAllRead: () => void
  clearNotifications: () => void
  toggleSidebar: () => void
  notify: (n: Omit<Notification, 'id' | 'time' | 'read'>) => void
  bumpMarket: () => void
  bumpTick: () => void
  setStartPage: (p: StartPage) => void
  /** Switch market: reloads that market's data and paper account. `loadData` is injected by the app shell. */
  setMarket: (m: MarketCode, loadData: (m: MarketCode) => Promise<unknown>) => Promise<void>

  loadAccount: (me?: MePayload) => Promise<void>
  refreshOrders: () => Promise<void>
  placeOrder: (input: OrderInput, clientOrderId: string) => Promise<OrderResult>
  cancelOrder: (id: string) => Promise<void>
  updateJournal: (id: string, patch: Partial<Pick<Order, 'rationale' | 'lessons'>>) => Promise<void>
  setChargeConfig: (c: AnyChargeConfig) => Promise<void>
  resetChargeConfig: () => Promise<void>
  setRisk: (r: RiskThresholds) => Promise<void>
  resetAccount: () => Promise<void>
  signOut: () => Promise<void>
  clearSession: () => void
}

const signedOutState = () => ({
  user: null,
  initialCash: 0,
  ledgerEpoch: 1,
  orders: [] as Order[],
  watchlist: [] as string[],
  chargeConfig: DEFAULT_CHARGE_CONFIG as AnyChargeConfig,
  profile: null as MePayload | null,
  chargeSource: null,
  risk: DEFAULT_RISK,
  analyses: {} as Record<string, AnalysisSnapshot>,
  notifications: [] as Notification[],
})

const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e))

export const useAppStore = create<AppState>()(
  persist(
    (set, get) => {
      const notify: AppState['notify'] = (n) =>
        set((st) => ({ notifications: [{ ...n, id: uid('n'), time: new Date().toISOString(), read: false }, ...st.notifications].slice(0, 30) }))

      const upsertOrder = (o: Order) =>
        set((st) => {
          const i = st.orders.findIndex((x) => x.id === o.id)
          if (i < 0) return { orders: [...st.orders, o] }
          const orders = st.orders.slice()
          orders[i] = o
          return { orders }
        })

      return {
        theme: 'dark',
        mode: 'manual',
        selectedSymbol: 'RELIANCE',
        market: 'IN',
        switchingMarket: false,
        recent: ['RELIANCE', 'TCS', 'HDFCBANK'],
        timeframe: '6M',
        interval: '1d',
        indicators: { sma: true, ema: false, rsi: true, macd: false, volume: true },
        sidebarCollapsed: false,
        marketVersion: 0,
        tickVersion: 0,
        startPage: 'dashboard',
        ...signedOutState(),

        setTheme: (theme) => {
          // Apply synchronously so charts re-rendering on this change read the new tokens.
          document.documentElement.classList.toggle('dark', theme === 'dark')
          set({ theme })
        },
        setMode: (mode) => set({ mode }),
        selectSymbol: (s) => set((st) => ({ selectedSymbol: s, recent: [s, ...st.recent.filter((x) => x !== s)].slice(0, 8) })),
        toggleWatch: (s) => {
          const prev = get().watchlist
          const next = prev.includes(s) ? prev.filter((x) => x !== s) : [...prev, s]
          set({ watchlist: next })
          api<{ watchlist: string[] }>('/settings/preferences', { method: 'PUT', body: { watchlist: next } }).catch((e) => {
            set({ watchlist: prev })
            notify({ title: 'Watchlist not saved', body: errMsg(e), tone: 'warn' })
          })
        },
        setChart: (p) => set(p),
        toggleIndicator: (k) => set((st) => ({ indicators: { ...st.indicators, [k]: !st.indicators[k] } })),
        saveAnalysis: (symbol, a) => set((st) => ({ analyses: { ...st.analyses, [symbol]: a } })),
        markAllRead: () => set((st) => ({ notifications: st.notifications.map((n) => ({ ...n, read: true })) })),
        clearNotifications: () => set({ notifications: [] }),
        toggleSidebar: () => set((st) => ({ sidebarCollapsed: !st.sidebarCollapsed })),
        notify,
        bumpMarket: () => set((st) => ({ marketVersion: st.marketVersion + 1 })),
        bumpTick: () => set((st) => ({ tickVersion: st.tickVersion + 1 })),
        setStartPage: (startPage) => set({ startPage }),
        setMarket: async (m, loadData) => {
          if (m === get().market && !get().switchingMarket) return
          const prev = get().market
          set({ switchingMarket: true })
          try {
            setCurrentMarket(m)
            await loadData(m)
            set({ market: m })
            await get().loadAccount(get().profile ?? undefined)
          } catch (e) {
            setCurrentMarket(prev)
            await loadData(prev).catch(() => undefined)
            notify({ title: `Couldn't switch to ${MARKETS[m].name}`, body: errMsg(e), tone: 'warn' })
          } finally {
            set((st) => ({ switchingMarket: false, marketVersion: st.marketVersion + 1 }))
          }
        },

        loadAccount: async (me) => {
          const [profile, orders, charges, risk, prefs] = await Promise.all([
            me ? Promise.resolve(me) : api<MePayload>('/me'),
            api<Order[]>(`/orders?market=${currentMarket()}`),
            api<ChargeSettings>(`/settings/charges?market=${currentMarket()}`),
            api<RiskThresholds>('/settings/risk'),
            api<{ watchlist: string[] }>('/settings/preferences'),
          ])
          // Stocks traded from search (outside the app universe) need their prices loaded to be valued.
          const { loadStock } = await import('@/data/bootstrap')
          const { getDaily } = await import('@/data/provider')
          await Promise.allSettled([...new Set(orders.map((o) => o.symbol))].filter((s) => !getDaily(s).length).map((s) => loadStock(s)))
          const st = get()
          const switchedUser = st.user && st.user.id !== profile.user.id
          set({
            user: profile.user,
            initialCash: currentMarket() === 'US' ? profile.account.startingCashUsd : profile.account.startingCash,
            profile,
            ledgerEpoch: profile.account.ledgerEpoch,
            orders,
            chargeConfig: charges.config,
            chargeSource: charges.source,
            risk,
            watchlist: prefs.watchlist,
            ...(switchedUser ? { analyses: {}, notifications: [] } : {}),
          })
        },

        refreshOrders: async () => {
          const before = new Map(get().orders.map((o) => [o.id, o.status]))
          const orders = await api<Order[]>(`/orders?market=${currentMarket()}`)
          set({ orders })
          // Tell the user about orders the server filled, expired or squared off since the last refresh.
          for (const o of orders) {
            const prev = before.get(o.id)
            if (prev === 'OPEN' && o.status === 'EXECUTED') notify({ title: `Resting ${o.side} filled`, body: `${o.qty} ${o.symbol} @ ${cur()}${(o.price ?? 0).toFixed(2)}`, tone: 'success' })
            else if (prev === 'OPEN' && o.status !== 'OPEN') notify({ title: `Order ${o.status.toLowerCase()}`, body: `${o.qty} ${o.symbol}${o.rejectReason ? ` — ${o.rejectReason}` : ''}`, tone: 'warn' })
            else if (!prev && o.clientOrderId?.startsWith('sqoff_')) notify({ title: 'Intraday position squared off', body: `${o.qty} ${o.symbol} sold at ${cur()}${(o.price ?? 0).toFixed(2)} (15:20 IST auto square-off)`, tone: 'info' })
          }
        },

        placeOrder: async (input, clientOrderId) => {
          const analysis = get().analyses[input.symbol]
          try {
            const r = await api<OrderResponse>('/orders', { method: 'POST', body: { ...input, clientOrderId, analysis: analysis ?? null } })
            const o = r.order
            upsertOrder(o)
            notify(
              o.status === 'EXECUTED'
                ? { title: `Simulated ${o.side} executed`, body: `${o.qty} ${o.symbol} @ ${cur()}${(o.price ?? 0).toFixed(2)} · charges ${cur()}${o.charges.total.toFixed(2)}`, tone: 'success' }
                : { title: `Simulated ${o.side} order open`, body: `${o.qty} ${o.symbol} resting. It fills when the market price crosses it during the session, or expires at the close.`, tone: 'info' },
            )
            return { ok: true, order: o }
          } catch (e) {
            if (e instanceof ApiError && e.status === 422) {
              const order = (e.data as { order?: Order } | null)?.order
              if (order) upsertOrder(order)
              return { ok: false, error: e.message, order }
            }
            return { ok: false, error: errMsg(e) }
          }
        },

        cancelOrder: async (id) => {
          try {
            const r = await api<OrderResponse>(`/orders/${encodeURIComponent(id)}`, { method: 'DELETE' })
            upsertOrder(r.order)
          } catch (e) {
            notify({ title: 'Cancel failed', body: errMsg(e), tone: 'warn' })
            await get().refreshOrders().catch(() => undefined)
          }
        },

        updateJournal: async (id, patch) => {
          const o = await api<Order>(`/journal/${encodeURIComponent(id)}`, { method: 'PATCH', body: { rationale: patch.rationale ?? '', lessons: patch.lessons ?? '' } })
          upsertOrder(o)
        },

        setChargeConfig: async (c) => {
          const r = await api<ChargeSettings>(`/settings/charges?market=${currentMarket()}`, { method: 'PUT', body: c })
          set({ chargeConfig: r.config, chargeSource: r.source })
        },

        resetChargeConfig: async () => {
          const r = await api<ChargeSettings>(`/settings/charges?market=${currentMarket()}`, { method: 'DELETE' })
          set({ chargeConfig: r.config, chargeSource: r.source })
        },

        setRisk: async (risk) => {
          set({ risk: await api<RiskThresholds>('/settings/risk', { method: 'PUT', body: risk }) })
        },

        resetAccount: async () => {
          const me = await api<MePayload>('/account/reset', { method: 'POST' })
          await get().loadAccount(me)
          set({ analyses: {} })
          notify({ title: 'Paper account reset', body: `Fresh ledger with ${cur()}${(currentMarket() === 'US' ? me.account.startingCashUsd : me.account.startingCash).toLocaleString(MARKETS[currentMarket()].locale)} simulated cash.`, tone: 'info' })
        },

        signOut: async () => {
          const refresh = session.refreshToken()
          try {
            if (refresh) await api('/auth/logout', { method: 'POST', body: { refresh } })
          } catch {
            /* signing out locally regardless */
          }
          get().clearSession()
        },

        clearSession: () => {
          session.clear()
          set(signedOutState())
        },
      }
    },
    {
      name: 'trdomode-ui-v2',
      storage: createJSONStorage(() => {
        try {
          return localStorage
        } catch {
          // Storage blocked (private mode etc.) — fall back to an in-memory shim.
          const m = new Map<string, string>()
          return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => void m.set(k, v), removeItem: (k) => void m.delete(k) }
        }
      }),
      version: 3,
      // v3: Paper Trading no longer opens automatically after sign-in; only when the user clicks it.
      migrate: (persisted, version) => {
        const s = (persisted ?? {}) as Record<string, unknown>
        if (version < 3) s.startPage = 'dashboard'
        return s as never
      },
      // Orders, journal, charges, risk and watchlist live on the server; only UI state is kept here.
      partialize: (s) => ({
        theme: s.theme,
        mode: s.mode,
        selectedSymbol: s.selectedSymbol,
        market: s.market,
        recent: s.recent,
        timeframe: s.timeframe,
        interval: s.interval,
        indicators: s.indicators,
        sidebarCollapsed: s.sidebarCollapsed,
        startPage: s.startPage,
      }),
    },
  ),
)
