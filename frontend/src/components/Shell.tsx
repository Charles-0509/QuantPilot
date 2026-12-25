import { Suspense, useCallback, useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Activity,
  BarChart3,
  BookOpenCheck,
  Bot,
  ChartCandlestick,
  FlaskConical,
  Gauge,
  LogOut,
  Menu,
  Orbit,
  RefreshCw,
  Settings,
  ShieldCheck,
  Trophy,
  Users,
  X,
} from 'lucide-react'
import { NavLink, Outlet, useLocation } from 'react-router-dom'
import { api } from '../api'
import { formatErrorMessage } from '../errors'
import { connectionPresentation } from '../status'
import { useMarketDataInfo } from './marketDataHooks'
import type { AuthUser, ConnectionStatus } from '../types'
import { Badge, Loading } from './UI'
import ErrorBoundary from './ErrorBoundary'
import { useToast } from './toastContext'
import {
  WsReconnectContext,
  WsStatusContext,
  type WsConnectionState,
} from './shellContext'

const navigation = [
  { to: '/', label: '总览', icon: Gauge },
  { to: '/market', label: '行情中心', icon: ChartCandlestick },
  { to: '/strategies', label: '策略库', icon: BookOpenCheck },
  { to: '/backtests', label: '回测实验室', icon: FlaskConical },
  { to: '/trading', label: '自动交易', icon: Bot },
  { to: '/performance', label: '策略绩效', icon: Trophy },
  { to: '/risk', label: '风险中心', icon: ShieldCheck },
  { to: '/settings', label: '设置', icon: Settings },
]

const LIVE_QUERY_KEYS = [
  'dashboard',
  'portfolio',
  'signals',
  'risk-actions',
  'performance',
] as const

export default function Shell() {
  const client = useQueryClient()
  const location = useLocation()
  const toast = useToast()
  const [wsState, setWsState] = useState<WsConnectionState>('reconnecting')
  const [drawerOpen, setDrawerOpen] = useState(false)
  const navRef = useRef<HTMLElement>(null)
  const menuToggleRef = useRef<HTMLButtonElement>(null)
  const drawerCloseRef = useRef<HTMLButtonElement>(null)
  const wasDrawerOpen = useRef(false)
  const reconnectRef = useRef<(() => void) | null>(null)
  const loggingOutRef = useRef(false)
  const reconnect = useCallback(() => {
    reconnectRef.current?.()
  }, [])
  useEffect(() => {
    let socket: WebSocket | null = null
    let retryTimer: number | undefined
    let stopped = false
    let attempts = 0
    let isConnecting = false
    let isConnected = false
    let lastConnectStartedAt = 0

    const connect = () => {
      if (stopped) return
      if (retryTimer) {
        window.clearTimeout(retryTimer)
        retryTimer = undefined
      }
      const prev = socket
      if (prev) {
        prev.onopen = null
        prev.onmessage = null
        prev.onclose = null
        prev.close()
      }
      isConnecting = true
      isConnected = false
      lastConnectStartedAt = Date.now()
      const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
      const currentSocket = new WebSocket(
        `${protocol}//${window.location.host}/ws/events`,
      )
      socket = currentSocket
      currentSocket.onopen = () => {
        if (stopped || currentSocket !== socket) return
        isConnecting = false
        isConnected = true
        attempts = 0
        setWsState('connected')
      }
      currentSocket.onmessage = (message) => {
        if (stopped || currentSocket !== socket) return
        try {
          const payload = JSON.parse(message.data) as {
            event?: string
            data?: Record<string, unknown>
          }
          if (payload.event === 'backtest') {
            client.invalidateQueries({ queryKey: ['backtests'] })
            if (payload.data?.id)
              client.invalidateQueries({
                queryKey: ['backtest', String(payload.data.id)],
              })
          }
          if (payload.event === 'engine')
            client.invalidateQueries({ queryKey: ['engine'] })
          if (payload.event === 'connection') {
            client.invalidateQueries({ queryKey: ['connection'] })
            client.invalidateQueries({ queryKey: ['engine'] })
          }
          if (
            ['connection', 'engine', 'signal', 'trade_update'].includes(
              payload.event || '',
            )
          ) {
            LIVE_QUERY_KEYS.forEach((key) =>
              client.invalidateQueries({ queryKey: [key] }),
            )
          }
        } catch {
          // Ignore malformed or forward-compatible event payloads.
        }
      }
      currentSocket.onclose = (event) => {
        if (stopped || currentSocket !== socket) return
        isConnecting = false
        isConnected = false
        if (event.code === 4401) {
          setWsState('disconnected')
          if (!loggingOutRef.current) {
            window.dispatchEvent(new CustomEvent('quantpilot:unauthorized'))
          }
          return
        }
        setWsState('reconnecting')
        const delay = Math.min(30_000, 1000 * 2 ** attempts)
        attempts += 1
        retryTimer = window.setTimeout(connect, delay)
      }
    }

    reconnectRef.current = () => {
      if (stopped || isConnected) return
      if (isConnecting && Date.now() - lastConnectStartedAt < 5000) return
      attempts = 0
      setWsState('reconnecting')
      connect()
    }

    connect()
    return () => {
      stopped = true
      reconnectRef.current = null
      if (retryTimer) window.clearTimeout(retryTimer)
      if (socket) {
        socket.onopen = null
        socket.onmessage = null
        socket.onclose = null
        socket.close()
      }
    }
  }, [client])

  const connection = useQuery({
    queryKey: ['connection'],
    queryFn: () => api<ConnectionStatus>('/api/connection'),
    refetchInterval: 15000,
  })
  const me = useQuery({
    queryKey: ['auth-me'],
    queryFn: () => api<AuthUser>('/api/auth/me'),
  })
  const health = useQuery({
    queryKey: ['health'],
    queryFn: () =>
      api<{ status: string; version?: string; release?: string }>(
        '/api/health',
      ),
    retry: false,
    refetchInterval: 30000,
  })
  const logout = useMutation({
    mutationFn: () => api<void>('/api/auth/logout', { method: 'POST' }),
    onMutate: () => {
      loggingOutRef.current = true
    },
    onSuccess: () => {
      client.clear()
      window.location.reload()
    },
    onError: (err) => {
      loggingOutRef.current = false
      const detail = formatErrorMessage(err, '')
      toast.error(
        detail && detail !== '请求失败，请稍后重试'
          ? `退出登录失败，当前会话仍处于登录状态（${detail}）`
          : '退出登录失败，当前会话仍处于登录状态',
      )
    },
  })
  const connectionView = connectionPresentation(
    connection.data,
    Boolean(connection.error),
  )
  const marketData = useMarketDataInfo()
  const navItems = [
    ...navigation,
    ...(me.data?.role === 'admin'
      ? [{ to: '/users', label: '用户管理', icon: Users }]
      : []),
  ]
  const paperSealLabel =
    connection.data?.broker === 'ibkr'
      ? connection.data.paper === false
        ? 'IBKR LIVE · 真实账户'
        : 'IBKR PAPER'
      : connection.data?.broker === 'alpaca'
        ? 'ALPACA PAPER ONLY'
        : '账户状态待确认'
  const paperSealClass =
    connection.data?.paper === false
      ? 'paper-seal danger-callout'
      : 'paper-seal'
  const wsStatusLabel =
    wsState === 'connected'
      ? '实时连接已建立 · LIVE'
      : wsState === 'reconnecting'
        ? '实时连接重连中...'
        : '实时连接已断开'
  const wsStatusClass =
    wsState === 'connected'
      ? 'system-pulse'
      : wsState === 'reconnecting'
        ? 'system-pulse system-pulse-reconnecting'
        : 'system-pulse system-pulse-offline'

  const [prevPath, setPrevPath] = useState(location.pathname)
  if (location.pathname !== prevPath) {
    setPrevPath(location.pathname)
    if (drawerOpen) setDrawerOpen(false)
  }

  useEffect(() => {
    const active =
      navRef.current?.querySelector<HTMLElement>('.nav-item.active')
    if (active && typeof active.scrollIntoView === 'function') {
      active.scrollIntoView({ inline: 'nearest', block: 'nearest' })
    }
  }, [location.pathname, me.data?.role])

  useEffect(() => {
    const onResize = () => {
      if (window.innerWidth > 820) setDrawerOpen(false)
    }
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [])

  useEffect(() => {
    if (!drawerOpen) {
      if (wasDrawerOpen.current) {
        wasDrawerOpen.current = false
        menuToggleRef.current?.focus()
      }
      return
    }
    wasDrawerOpen.current = true
    drawerCloseRef.current?.focus()
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        setDrawerOpen(false)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [drawerOpen])

  return (
    <WsReconnectContext.Provider value={reconnect}>
      <WsStatusContext.Provider value={wsState}>
        <div className="app-shell">
          <div className="ambient ambient-one" />
          <div className="ambient ambient-two" />
          <aside className="sidebar">
            <div className="brand">
              <div className="brand-mark">
                <Orbit size={24} />
              </div>
              <div>
                <strong>QUANTPILOT</strong>
                <span>QUANT CONTROL</span>
              </div>
            </div>
            <div className={paperSealClass}>
              <Activity size={14} />
              {paperSealLabel}
            </div>
            <nav ref={navRef} aria-label="主导航">
              {navItems.map(({ to, label, icon: Icon }) => (
                <NavLink
                  key={to}
                  to={to}
                  end={to === '/'}
                  className={({ isActive }) =>
                    isActive ? 'nav-item active' : 'nav-item'
                  }
                >
                  <Icon size={18} />
                  <span>{label}</span>
                </NavLink>
              ))}
            </nav>
            <button
              ref={menuToggleRef}
              type="button"
              className="button button-ghost icon-button mobile-menu-toggle"
              aria-label={drawerOpen ? '关闭导航菜单' : '打开导航菜单'}
              aria-expanded={drawerOpen}
              aria-controls="mobile-nav-drawer"
              onClick={() => setDrawerOpen((open) => !open)}
            >
              <Menu size={18} />
            </button>
            <div className="sidebar-footer">
              <div className="sidebar-ws-status">
                <div className={wsStatusClass}>
                  <span /> {wsStatusLabel}
                </div>
                {(wsState === 'reconnecting' || wsState === 'disconnected') && (
                  <button
                    type="button"
                    className="sidebar-reconnect-btn"
                    onClick={reconnect}
                  >
                    <RefreshCw size={12} />
                    <span>重新连接</span>
                  </button>
                )}
              </div>
              {health.data?.status === 'ok' && !health.error ? (
                <div className="system-pulse">
                  <span /> QuantPilot 服务在线
                </div>
              ) : (
                <div className="field-hint">
                  {health.isLoading ? '正在检查服务' : '服务状态未确认'}
                </div>
              )}
              <p>
                Version {health.data?.version || '—'}
                {health.data?.release && health.data.release !== 'dev'
                  ? ` · ${health.data.release}`
                  : ''}
              </p>
            </div>
          </aside>
          {drawerOpen && (
            <>
              <div
                className="mobile-drawer-backdrop"
                aria-hidden="true"
                onClick={() => setDrawerOpen(false)}
              />
              <aside
                id="mobile-nav-drawer"
                className="mobile-drawer"
                role="dialog"
                aria-modal="true"
                aria-label="主导航菜单"
              >
                <div className="mobile-drawer-scroll">
                  <div className="mobile-drawer-header">
                    <div className="brand">
                      <div className="brand-mark">
                        <Orbit size={20} />
                      </div>
                      <div>
                        <strong>QUANTPILOT</strong>
                        <span>QUANT CONTROL</span>
                      </div>
                    </div>
                    <button
                      ref={drawerCloseRef}
                      type="button"
                      className="mobile-drawer-close"
                      aria-label="关闭导航菜单"
                      onClick={() => setDrawerOpen(false)}
                    >
                      <X size={18} />
                    </button>
                  </div>
                  <div className={`${paperSealClass} mobile-drawer-seal`}>
                    <Activity size={14} />
                    {paperSealLabel}
                  </div>
                  <nav className="mobile-drawer-nav" aria-label="移动端主导航">
                    {navItems.map(({ to, label, icon: Icon }) => (
                      <NavLink
                        key={to}
                        to={to}
                        end={to === '/'}
                        className={({ isActive }) =>
                          isActive ? 'nav-item active' : 'nav-item'
                        }
                        onClick={() => setDrawerOpen(false)}
                      >
                        <Icon size={18} />
                        <span>{label}</span>
                      </NavLink>
                    ))}
                  </nav>
                </div>
                <footer className="mobile-drawer-footer">
                  <div className="sidebar-ws-status">
                    <div className={wsStatusClass}>
                      <span /> {wsStatusLabel}
                    </div>
                    {(wsState === 'reconnecting' ||
                      wsState === 'disconnected') && (
                      <button
                        type="button"
                        className="sidebar-reconnect-btn"
                        onClick={reconnect}
                      >
                        <RefreshCw size={12} />
                        <span>重新连接</span>
                      </button>
                    )}
                  </div>
                  <p>
                    Version {health.data?.version || '—'}
                    {health.data?.release && health.data.release !== 'dev'
                      ? ` · ${health.data.release}`
                      : ''}
                  </p>
                </footer>
              </aside>
            </>
          )}
          <main className="main-panel">
            <div className="topbar">
              <div className="topbar-context">
                <BarChart3 size={17} />
                <span>
                  美股 / ETF · {marketData.data?.label || '行情来源待确认'}
                </span>
              </div>
              <div className="connection-status">
                <span className={`connection-dot ${connectionView.dotClass}`} />
                <Badge tone={connectionView.tone}>
                  <span
                    title={connection.data?.message || connectionView.label}
                  >
                    {connectionView.label}
                  </span>
                </Badge>
                {me.data && (
                  <Badge tone={me.data.role === 'admin' ? 'info' : 'neutral'}>
                    {me.data.role === 'admin' ? '管理员' : '用户'}
                  </Badge>
                )}
                <span className="topbar-user">
                  {me.data?.username || '用户'}
                </span>
                <button
                  type="button"
                  className="button button-ghost icon-button"
                  aria-label="退出登录"
                  title="退出登录"
                  onClick={() => logout.mutate()}
                  disabled={logout.isPending}
                >
                  <LogOut size={15} />
                </button>
              </div>
            </div>
            <div className="page-container">
              <ErrorBoundary
                resetKey={`${location.pathname}${location.search}`}
              >
                <Suspense fallback={<Loading label="正在加载控制模块" />}>
                  <Outlet />
                </Suspense>
              </ErrorBoundary>
            </div>
          </main>
        </div>
      </WsStatusContext.Provider>
    </WsReconnectContext.Provider>
  )
}
