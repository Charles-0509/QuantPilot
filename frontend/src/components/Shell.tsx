import {
  Suspense,
  useMemo,
  useCallback,
  useEffect,
  useRef,
  useState,
} from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Activity,
  AlertTriangle,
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
  WifiOff,
  X,
} from 'lucide-react'
import { Link, NavLink, Outlet, useLocation } from 'react-router-dom'
import { api } from '../api'
import { formatErrorMessage } from '../errors'
import { connectionPresentation } from '../status'
import { useMarketDataInfo } from './marketDataHooks'
import type { ActiveAlertsSummary, AuthUser, ConnectionStatus } from '../types'
import { Badge, Callout, Loading } from './UI'
import Drawer from './Drawer'
import ErrorBoundary from './ErrorBoundary'
import LiveAccountBanner from './LiveAccountBanner'
import { useToast } from './toastContext'
import {
  LiveBannerOverrideContext,
  WsReconnectContext,
  WsStatusContext,
  wsAwareRefetchInterval,
  TradingModeContext,
  createTradingModeValue,
  type LiveBannerOverride,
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

const WS_INVALIDATION_WINDOW_MS = 400

const EVENT_QUERY_KEYS: Record<string, ReadonlyArray<readonly string[]>> = {
  connection: [
    ['connection'],
    ['engine'],
    ['dashboard'],
    ['portfolio'],
    ['alerts-active'],
  ],
  engine: [['engine'], ['dashboard'], ['risk-actions'], ['alerts-active']],
  signal: [['signals'], ['dashboard'], ['portfolio']],
  trade_update: [['portfolio'], ['signals'], ['dashboard'], ['performance']],
  alert: [['alerts-active'], ['alert-deliveries'], ['engine'], ['dashboard']],
}

const RECONNECT_CATCHUP_KEYS: ReadonlyArray<readonly string[]> = [
  ['connection'],
  ['engine'],
  ['dashboard'],
  ['portfolio'],
  ['signals'],
  ['risk-actions'],
  ['performance'],
  ['alerts-active'],
]

export default function Shell() {
  const client = useQueryClient()
  const location = useLocation()
  const toast = useToast()
  const toastRef = useRef(toast)
  useEffect(() => {
    toastRef.current = toast
  }, [toast])
  const [wsState, setWsState] = useState<WsConnectionState>('reconnecting')
  const [wsClosedOnce, setWsClosedOnce] = useState(false)
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [liveBannerOverride, setLiveBannerOverride] =
    useState<LiveBannerOverride>(null)
  const navRef = useRef<HTMLElement>(null)
  const liveRailRef = useRef<HTMLDivElement>(null)
  const menuToggleRef = useRef<HTMLButtonElement>(null)
  const reconnectRef = useRef<(() => void) | null>(null)
  const loggingOutRef = useRef(false)
  const reconnect = useCallback(() => reconnectRef.current?.(), [])
  const drawerCloseRef = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    let socket: WebSocket | null = null
    let retryTimer: number | undefined
    let flushTimer: number | undefined
    let stopped = false
    let attempts = 0
    let needsCatchUp = false
    const pendingKeys = new Map<string, readonly string[]>()

    const flushInvalidations = () => {
      flushTimer = undefined
      if (stopped || pendingKeys.size === 0) {
        pendingKeys.clear()
        return
      }
      const keys = Array.from(pendingKeys.values())
      pendingKeys.clear()
      for (const queryKey of keys) {
        client.invalidateQueries({ queryKey })
      }
    }

    const scheduleInvalidation = (keys: ReadonlyArray<readonly string[]>) => {
      for (const queryKey of keys) {
        pendingKeys.set(JSON.stringify(queryKey), queryKey)
      }
      if (flushTimer === undefined) {
        flushTimer = window.setTimeout(
          flushInvalidations,
          WS_INVALIDATION_WINDOW_MS,
        )
      }
    }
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
        setWsClosedOnce(false)
        if (needsCatchUp) {
          needsCatchUp = false
          scheduleInvalidation(RECONNECT_CATCHUP_KEYS)
        }
      }
      currentSocket.onmessage = (message) => {
        if (stopped || currentSocket !== socket) return
        try {
          const payload = JSON.parse(message.data) as {
            event?: string
            data?: Record<string, unknown>
          }
          const eventName = payload.event || ''
          if (eventName === 'backtest') {
            const keys: Array<readonly string[]> = [['backtests']]
            if (payload.data?.id) {
              keys.push(['backtest', String(payload.data.id)])
            }
            scheduleInvalidation(keys)
            return
          }
          if (eventName === 'draft_backtest' && payload.data?.id) {
            scheduleInvalidation([['draft-backtest', String(payload.data.id)]])
            return
          }
          if (eventName === 'alert' && payload.data?.message) {
            const sev = String(payload.data.severity || 'info')
            const msg = String(payload.data.message)
            if (sev === 'critical' || sev === 'error') {
              toastRef.current.error(msg)
            } else {
              toastRef.current.info(msg)
            }
          }
          const mappedKeys = EVENT_QUERY_KEYS[eventName]
          if (mappedKeys) {
            scheduleInvalidation(mappedKeys)
          }
        } catch {
          // Ignore malformed or forward-compatible event payloads.
        }
      }
      currentSocket.onclose = (event) => {
        if (stopped || currentSocket !== socket) return
        isConnecting = false
        isConnected = false
        needsCatchUp = true
        setWsClosedOnce(true)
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
      if (retryTimer !== undefined) window.clearTimeout(retryTimer)
      if (flushTimer !== undefined) window.clearTimeout(flushTimer)
      pendingKeys.clear()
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
    refetchInterval: wsAwareRefetchInterval(wsState, 15_000, 60_000),
  })
  const activeAlerts = useQuery({
    queryKey: ['alerts-active'],
    queryFn: () => api<ActiveAlertsSummary>('/api/alerts/active'),
    retry: false,
    refetchInterval: wsAwareRefetchInterval(wsState, 15_000, 60_000),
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
    refetchInterval: wsAwareRefetchInterval(wsState, 30_000, 120_000),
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
  const tradingMode = useMemo(
    () => createTradingModeValue(connection.data, Boolean(connection.error)),
    [connection.data, connection.error],
  )
  const effectiveLive = liveBannerOverride?.isLive ?? tradingMode.isLive
  const effectiveBroker = liveBannerOverride?.broker ?? tradingMode.broker
  const effectiveAccountId =
    liveBannerOverride?.accountId ?? tradingMode.accountId
  const resolvedShellMode = useMemo(() => {
    if (!effectiveLive) return tradingMode
    if (
      effectiveLive === tradingMode.isLive &&
      effectiveBroker === tradingMode.broker &&
      effectiveAccountId === tradingMode.accountId
    ) {
      return tradingMode
    }
    return createTradingModeValue({
      broker: (effectiveBroker || 'ibkr') as 'alpaca' | 'ibkr',
      configured: true,
      connected: tradingMode.connected,
      paper: false,
      account_id: effectiveAccountId ?? undefined,
    })
  }, [effectiveLive, effectiveBroker, effectiveAccountId, tradingMode])

  useEffect(() => {
    const root = document.documentElement
    if (!effectiveLive) {
      root.style.setProperty('--live-rail-height', '0px')
      return
    }
    const el = liveRailRef.current
    const syncHeight = (measured?: number) => {
      const h =
        typeof measured === 'number' && measured > 0
          ? measured
          : el?.getBoundingClientRect?.().height || 34
      root.style.setProperty('--live-rail-height', `${Math.ceil(h)}px`)
    }
    syncHeight()
    let observer: ResizeObserver | null = null
    if (el && typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver((entries) => {
        const entry = entries[0]
        const borderHeight =
          entry?.borderBoxSize?.[0]?.blockSize ??
          entry?.contentRect?.height ??
          el.getBoundingClientRect?.().height
        syncHeight(borderHeight)
      })
      observer.observe(el)
    }
    return () => {
      observer?.disconnect()
      root.style.setProperty('--live-rail-height', '0px')
    }
  }, [effectiveLive])

  const marketData = useMarketDataInfo()
  const navItems = [
    ...navigation,
    ...(me.data?.role === 'admin'
      ? [{ to: '/users', label: '用户管理', icon: Users }]
      : []),
  ]
  const activeRouteLabel =
    navItems.find(({ to }) =>
      to === '/'
        ? location.pathname === '/'
        : location.pathname === to || location.pathname.startsWith(`${to}/`),
    )?.label ?? ''
  const paperSealLabel =
    tradingMode.mode === 'unknown'
      ? '账户状态待确认'
      : connection.data?.broker === 'ibkr'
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

  const activeAlertItems = Array.isArray(activeAlerts.data?.items)
    ? activeAlerts.data.items
    : []
  const incidentCount =
    typeof activeAlerts.data?.incident_count === 'number'
      ? activeAlerts.data.incident_count
      : 0
  const primaryAlert = activeAlertItems[0] ?? null
  const primaryAlertLink =
    primaryAlert?.category === 'broker_disconnect'
      ? { to: '/settings', label: '检查连接设置 →' }
      : { to: '/trading', label: '前往自动交易处置 →' }

  return (
    <WsReconnectContext.Provider value={reconnect}>
      <WsStatusContext.Provider value={wsState}>
        <TradingModeContext.Provider value={tradingMode}>
          <LiveBannerOverrideContext.Provider value={setLiveBannerOverride}>
            <div
              className={`app-shell ${effectiveLive ? 'app-shell-live' : ''}`.trim()}
            >
              {effectiveLive && (
                <div
                  ref={liveRailRef}
                  className="live-safety-rail"
                  role="region"
                  aria-label="实盘安全状态栏"
                >
                  <div className="live-safety-rail-main">
                    <span className="live-safety-dot" aria-hidden="true" />
                    <span>
                      LIVE 实盘环境 · {resolvedShellMode.accountName}
                      {resolvedShellMode.connected ? '已连接' : ''} ·
                      所有策略委托将使用真实资金
                    </span>
                  </div>
                  <Link
                    className="live-safety-rail-action"
                    to="/risk"
                    aria-label="风险与紧急控制"
                  >
                    <AlertTriangle size={13} aria-hidden="true" />
                    <span className="live-safety-rail-action-full">
                      风险与紧急控制
                    </span>
                    <span
                      className="live-safety-rail-action-short"
                      aria-hidden="true"
                    >
                      风险控制
                    </span>
                  </Link>
                </div>
              )}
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
                      {to === '/trading' && incidentCount > 0 && (
                        <span
                          className="nav-incident-badge"
                          aria-label={`${incidentCount} 个活跃安全隔离`}
                        >
                          {incidentCount}
                        </span>
                      )}
                    </NavLink>
                  ))}
                </nav>
                <span className="mobile-route-title">{activeRouteLabel}</span>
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
              <Drawer
                open={drawerOpen}
                onClose={() => setDrawerOpen(false)}
                side="left"
                id="mobile-nav-drawer"
                ariaLabel="主导航菜单"
                initialFocusRef={drawerCloseRef}
                returnFocusRef={menuToggleRef}
                backdropClassName="mobile-drawer-backdrop"
                panelClassName="mobile-drawer"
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
                        {to === '/trading' && incidentCount > 0 && (
                          <span
                            className="nav-incident-badge"
                            aria-label={`${incidentCount} 个活跃安全隔离`}
                          >
                            {incidentCount}
                          </span>
                        )}
                      </NavLink>
                    ))}
                  </nav>
                </div>
                <footer className="mobile-drawer-footer">
                  <div className="mobile-drawer-user">
                    <span className="mobile-drawer-username">
                      {me.data?.username || '用户'}
                    </span>
                    {me.data && (
                      <Badge
                        tone={me.data.role === 'admin' ? 'info' : 'neutral'}
                      >
                        {me.data.role === 'admin' ? '管理员' : '用户'}
                      </Badge>
                    )}
                  </div>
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
                </footer>
              </Drawer>
              <main className="main-panel">
                <div className="topbar">
                  <div className="topbar-context">
                    <BarChart3 size={17} />
                    <span>
                      美股 / ETF · {marketData.data?.label || '行情来源待确认'}
                    </span>
                  </div>
                  <div className="connection-status">
                    <span
                      className={`connection-dot ${connectionView.dotClass}`}
                    />
                    <Badge tone={connectionView.tone}>
                      <span
                        title={connection.data?.message || connectionView.label}
                      >
                        {connectionView.label}
                      </span>
                    </Badge>
                    {me.data && (
                      <Badge
                        tone={me.data.role === 'admin' ? 'info' : 'neutral'}
                      >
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
                  <LiveAccountBanner
                    isLive={effectiveLive}
                    broker={effectiveBroker}
                    accountId={effectiveAccountId}
                  />
                  {wsClosedOnce && wsState !== 'connected' && (
                    <Callout
                      variant="warning"
                      className="ws-disconnect-banner"
                      role="status"
                      data-testid="ws-disconnect-banner"
                    >
                      <div className="global-alert-banner-main">
                        <WifiOff size={16} aria-hidden="true" />
                        <span>
                          实时事件连接已断开，正在尝试自动重连（期间界面将自动降级为轮询刷新）。
                        </span>
                      </div>
                      <button
                        type="button"
                        className="button button-ghost"
                        onClick={reconnect}
                      >
                        <RefreshCw size={13} />
                        立即重连
                      </button>
                    </Callout>
                  )}
                  {primaryAlert && (
                    <Callout
                      variant="danger"
                      className="global-alert-banner"
                      role="alert"
                      data-testid="global-alert-banner"
                    >
                      <div className="global-alert-banner-main">
                        <AlertTriangle size={16} aria-hidden="true" />
                        <span>
                          {primaryAlert.message}
                          {activeAlertItems.length > 1
                            ? `（另有 ${activeAlertItems.length - 1} 项活跃告警）`
                            : ''}
                        </span>
                      </div>
                      <Link
                        className="button button-ghost"
                        to={primaryAlertLink.to}
                      >
                        {primaryAlertLink.label}
                      </Link>
                    </Callout>
                  )}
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
          </LiveBannerOverrideContext.Provider>
        </TradingModeContext.Provider>
      </WsStatusContext.Provider>
    </WsReconnectContext.Provider>
  )
}
