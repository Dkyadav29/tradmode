import { lazy, Suspense, type ReactNode } from 'react'
import { createBrowserRouter, RouterProvider } from 'react-router-dom'
import { AppLayout } from '@/components/layout/AppLayout'
import { LoadingState } from '@/components/common'
import { AuthGate } from '@/components/auth/AuthGate'
import Dashboard from '@/pages/Dashboard'

const Markets = lazy(() => import('@/pages/Markets'))
const Screener = lazy(() => import('@/pages/Screener'))
const Strategies = lazy(() => import('@/pages/Strategies'))
const Brokers = lazy(() => import('@/pages/Brokers'))
const ManualTrading = lazy(() => import('@/pages/ManualTrading'))
const AIAnalysis = lazy(() => import('@/pages/AIAnalysis'))
const QuantLab = lazy(() => import('@/pages/QuantLab'))
const Portfolio = lazy(() => import('@/pages/Portfolio'))
const Journal = lazy(() => import('@/pages/Journal'))
const TradeReview = lazy(() => import('@/pages/TradeReview'))
const News = lazy(() => import('@/pages/News'))
const Backtesting = lazy(() => import('@/pages/Backtesting'))
const Risk = lazy(() => import('@/pages/Risk'))
const Reports = lazy(() => import('@/pages/Reports'))
const Settings = lazy(() => import('@/pages/Settings'))
const NotFound = lazy(() => import('@/pages/NotFound'))
const AIMonitor = lazy(() => import('@/pages/AIMonitor'))
const LiveFno = lazy(() => import('@/pages/LiveFno'))
const Heartbeat = lazy(() => import('@/pages/Heartbeat'))

const page = (el: ReactNode) => <Suspense fallback={<LoadingState label="Loading page" rows={6} />}>{el}</Suspense>

const router = createBrowserRouter([
  {
    element: <AppLayout />,
    children: [
      { path: '/', element: <Dashboard /> },
      { path: '/markets', element: page(<Markets />) },
      { path: '/screener', element: page(<Screener />) },
      { path: '/strategies', element: page(<Strategies />) },
      { path: '/brokers', element: page(<Brokers />) },
      { path: '/trade', element: page(<ManualTrading />) },
      { path: '/analysis', element: page(<AIAnalysis />) },
      { path: '/quant', element: page(<QuantLab />) },
      { path: '/portfolio', element: page(<Portfolio />) },
      { path: '/journal', element: page(<Journal />) },
      { path: '/journal/:id', element: page(<TradeReview />) },
      { path: '/news', element: page(<News />) },
      { path: '/backtest', element: page(<Backtesting />) },
      { path: '/risk', element: page(<Risk />) },
      { path: '/reports', element: page(<Reports />) },
      { path: '/settings', element: page(<Settings />) },
      { path: '/admin/ai-monitor', element: page(<AIMonitor />) },
      { path: '/admin/fno', element: page(<LiveFno />) },
      { path: '/admin/heartbeat', element: page(<Heartbeat />) },
      { path: '*', element: page(<NotFound />) },
    ],
  },
])

export default function App() {
  return (
    <AuthGate>
      <RouterProvider router={router} />
    </AuthGate>
  )
}
