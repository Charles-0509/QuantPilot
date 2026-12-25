import { lazy, Suspense } from 'react'
import {
  createBrowserRouter,
  RouterProvider,
  type RouteObject,
} from 'react-router-dom'
import Shell from './components/Shell'
import AuthGate from './components/AuthGate'
import { Loading } from './components/UI'
import NotFound from './pages/NotFound'

const Dashboard = lazy(() => import('./pages/Dashboard'))
const Market = lazy(() => import('./pages/Market'))
const Strategies = lazy(() => import('./pages/Strategies'))
const StrategyEditor = lazy(() => import('./pages/StrategyEditor'))
const Backtests = lazy(() => import('./pages/Backtests'))
const Trading = lazy(() => import('./pages/Trading'))
const Risk = lazy(() => import('./pages/Risk'))
const SettingsPage = lazy(() => import('./pages/Settings'))
const Users = lazy(() => import('./pages/Users'))
const Performance = lazy(() => import('./pages/Performance'))

function RootLayout() {
  return (
    <AuthGate>
      <Suspense fallback={<Loading label="正在加载控制模块" />}>
        <Shell />
      </Suspense>
    </AuthGate>
  )
}

const appRoutes: RouteObject[] = [
  {
    element: <RootLayout />,
    children: [
      { index: true, element: <Dashboard /> },
      { path: 'market', element: <Market /> },
      { path: 'strategies', element: <Strategies /> },
      { path: 'strategies/new', element: <StrategyEditor /> },
      { path: 'strategies/:id', element: <StrategyEditor /> },
      { path: 'backtests', element: <Backtests /> },
      { path: 'trading', element: <Trading /> },
      { path: 'performance', element: <Performance /> },
      { path: 'risk', element: <Risk /> },
      { path: 'settings', element: <SettingsPage /> },
      { path: 'users', element: <Users /> },
      { path: '*', element: <NotFound /> },
    ],
  },
]

const router = createBrowserRouter(appRoutes)

export default function App() {
  return <RouterProvider router={router} />
}
