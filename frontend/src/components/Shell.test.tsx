/// <reference types="vite/client" />
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import css from '../styles.css?raw'
import Shell from './Shell'
import { ToastProvider } from './Toast'
import { useTradingMode, useWsStatus } from './shellContext'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({ api }))

const sockets: MockWebSocket[] = []

class MockWebSocket {
  onopen: (() => void) | null = null
  onmessage: ((message: MessageEvent) => void) | null = null
  onclose: ((event: CloseEvent) => void) | null = null

  constructor() {
    sockets.push(this)
  }

  close() {}
}

function StatusProbe() {
  const status = useWsStatus()
  const mode = useTradingMode()
  return (
    <>
      <div data-testid="ws-status">{status}</div>
      <div data-testid="trading-mode">{`${mode.mode}:${mode.broker ?? 'none'}:${mode.copy.accountLabel}`}</div>
    </>
  )
}

function renderShell(initialEntries = ['/']) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  const result = render(
    <ToastProvider>
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={initialEntries}>
          <Routes>
            <Route element={<Shell />}>
              <Route
                index
                element={
                  <>
                    <div>控制台内容</div>
                    <StatusProbe />
                  </>
                }
              />
              <Route path="risk" element={<div>风险中心内容</div>} />
              <Route path="trading" element={<div>自动交易内容</div>} />
              <Route path="strategies/new" element={<div>新建策略内容</div>} />
              <Route path="users" element={<div>用户管理内容</div>} />
            </Route>
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>
    </ToastProvider>,
  )
  return { ...result, client }
}

describe('Shell connection status', () => {
  beforeEach(() => {
    sockets.length = 0
    vi.stubGlobal('WebSocket', MockWebSocket)
    api.mockReset()
    api.mockImplementation((path: string) => {
      if (path === '/api/health')
        return Promise.resolve({ status: 'ok', version: '1.7.1' })
      if (path === '/api/connection')
        return Promise.resolve({
          broker: 'alpaca',
          configured: true,
          connected: false,
          state: 'degraded',
          paper: true,
          feed: 'iex',
          message: 'TLS连接暂时不稳定',
        })
      if (path === '/api/auth/me')
        return Promise.resolve({
          id: 1,
          username: 'charles',
          role: 'admin',
          is_active: true,
          alpaca_configured: true,
          created_at: '2026-07-15T00:00:00Z',
          last_login_at: null,
        })
      return Promise.resolve({})
    })
  })

  afterEach(() => {
    cleanup()
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('distinguishes a configured but degraded connection from a missing API key', async () => {
    renderShell()

    const label = await screen.findByText('Alpaca 连接不稳定')
    expect(label.closest('.badge')).toHaveClass('badge-warning')
    expect(label).toHaveAttribute('title', 'TLS连接暂时不稳定')
    expect(screen.queryByText('等待 Alpaca 密钥')).not.toBeInTheDocument()
    expect(screen.getByText('QuantPilot 服务在线')).toBeInTheDocument()
  })

  it('coalesces rapid signal and trade_update bursts into one invalidation per affected query key', async () => {
    vi.useFakeTimers()
    const { client } = renderShell()
    const invalidateSpy = vi.spyOn(client, 'invalidateQueries')

    await act(async () => {
      await Promise.resolve()
    })
    const socket = sockets[0]
    expect(socket).toBeDefined()

    // Burst of 10 signal events within 300ms
    invalidateSpy.mockClear()
    for (let i = 0; i < 10; i += 1) {
      act(() => {
        socket.onmessage?.({
          data: JSON.stringify({ event: 'signal', data: { id: i } }),
        } as MessageEvent)
      })
      if (i < 9) {
        act(() => {
          vi.advanceTimersByTime(30)
        })
      }
    }
    // No synchronous invalidation before the coalescing window elapses
    expect(invalidateSpy).not.toHaveBeenCalled()

    act(() => {
      vi.advanceTimersByTime(150)
    })
    expect(invalidateSpy).toHaveBeenCalledTimes(3)
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['signals'] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['dashboard'] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['portfolio'] })
    expect(invalidateSpy).not.toHaveBeenCalledWith({
      queryKey: ['risk-actions'],
    })
    expect(invalidateSpy).not.toHaveBeenCalledWith({
      queryKey: ['performance'],
    })
    expect(invalidateSpy).not.toHaveBeenCalledWith({ queryKey: ['engine'] })
    expect(invalidateSpy).not.toHaveBeenCalledWith({ queryKey: ['connection'] })

    // Burst of trade_update events coalesces to its affected keys only
    invalidateSpy.mockClear()
    for (let i = 0; i < 5; i += 1) {
      act(() => {
        socket.onmessage?.({
          data: JSON.stringify({ event: 'trade_update', data: { id: i } }),
        } as MessageEvent)
      })
    }
    expect(invalidateSpy).not.toHaveBeenCalled()
    act(() => {
      vi.advanceTimersByTime(400)
    })
    expect(invalidateSpy).toHaveBeenCalledTimes(4)
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['portfolio'] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['signals'] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['dashboard'] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['performance'] })
    expect(invalidateSpy).not.toHaveBeenCalledWith({ queryKey: ['engine'] })
    expect(invalidateSpy).not.toHaveBeenCalledWith({ queryKey: ['connection'] })
    expect(invalidateSpy).not.toHaveBeenCalledWith({
      queryKey: ['risk-actions'],
    })

    // Engine event maps only to engine, dashboard, risk-actions
    invalidateSpy.mockClear()
    act(() => {
      socket.onmessage?.({
        data: JSON.stringify({ event: 'engine' }),
      } as MessageEvent)
      vi.advanceTimersByTime(400)
    })
    expect(invalidateSpy).toHaveBeenCalledTimes(4)
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['engine'] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['dashboard'] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['risk-actions'] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['alerts-active'] })

    // Connection event maps to connection, engine, dashboard, portfolio, alerts-active
    invalidateSpy.mockClear()
    act(() => {
      socket.onmessage?.({
        data: JSON.stringify({ event: 'connection' }),
      } as MessageEvent)
      vi.advanceTimersByTime(400)
    })
    expect(invalidateSpy).toHaveBeenCalledTimes(5)
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['connection'] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['engine'] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['dashboard'] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['portfolio'] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['alerts-active'] })

    // Backtest event maps to backtests + specific backtest id
    invalidateSpy.mockClear()
    act(() => {
      socket.onmessage?.({
        data: JSON.stringify({ event: 'backtest', data: { id: 'run-7' } }),
      } as MessageEvent)
      vi.advanceTimersByTime(400)
    })
    expect(invalidateSpy).toHaveBeenCalledTimes(2)
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['backtests'] })
    expect(invalidateSpy).toHaveBeenCalledWith({
      queryKey: ['backtest', 'run-7'],
    })
  })

  it('triggers a single catch-up invalidation when WebSocket reconnects and slows Shell polling while connected', async () => {
    vi.useFakeTimers()
    const { client } = renderShell()
    const invalidateSpy = vi.spyOn(client, 'invalidateQueries')

    await act(async () => {
      await Promise.resolve()
    })
    const firstSocket = sockets[0]
    expect(firstSocket).toBeDefined()

    // Initial connect does not trigger redundant catch-up invalidations
    invalidateSpy.mockClear()
    act(() => {
      firstSocket.onopen?.()
      vi.advanceTimersByTime(500)
    })
    expect(invalidateSpy).not.toHaveBeenCalled()

    // While connected, /api/connection (60s) and /api/health (120s) do not poll over 45s
    api.mockClear()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(45_000)
    })
    expect(
      api.mock.calls.filter(([path]) => path === '/api/connection'),
    ).toHaveLength(0)
    expect(
      api.mock.calls.filter(([path]) => path === '/api/health'),
    ).toHaveLength(0)

    // Disconnect -> fallback polling restores (connection every 15s, health every 30s)
    act(() => {
      firstSocket.onclose?.({ code: 1006 } as CloseEvent)
    })
    expect(screen.getByTestId('ws-status')).toHaveTextContent('reconnecting')

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_000)
    })
    expect(sockets).toHaveLength(2)

    // Reconnect triggers one catch-up invalidation of live queries
    invalidateSpy.mockClear()
    act(() => {
      sockets[1].onopen?.()
      vi.advanceTimersByTime(400)
    })
    expect(invalidateSpy).toHaveBeenCalledTimes(8)
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['connection'] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['engine'] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['dashboard'] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['portfolio'] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['signals'] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['risk-actions'] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['performance'] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['alerts-active'] })
  })

  it('tracks WebSocket state and does not schedule retries on 4401 unauthorized close', async () => {
    vi.useFakeTimers()
    renderShell()

    expect(screen.getByTestId('ws-status')).toHaveTextContent('reconnecting')
    const firstSocket = sockets[0]

    act(() => {
      firstSocket.onopen?.()
    })
    expect(screen.getByTestId('ws-status')).toHaveTextContent('connected')

    act(() => {
      firstSocket.onclose?.({ code: 1006 } as CloseEvent)
    })
    expect(screen.getByTestId('ws-status')).toHaveTextContent('reconnecting')

    act(() => {
      vi.advanceTimersByTime(1000)
    })
    expect(sockets).toHaveLength(2)

    const secondSocket = sockets[1]
    act(() => {
      secondSocket.onclose?.({ code: 4401 } as CloseEvent)
    })
    expect(screen.getByTestId('ws-status')).toHaveTextContent('disconnected')

    act(() => {
      vi.advanceTimersByTime(60_000)
    })
    expect(sockets).toHaveLength(2)
  })

  it('renders live WS status and an idempotent manual reconnect button in the desktop sidebar footer', async () => {
    vi.useFakeTimers()
    renderShell()

    const footer = document.querySelector('.sidebar-footer') as HTMLElement
    expect(footer).toBeTruthy()
    expect(within(footer).getByText('实时连接重连中...')).toBeInTheDocument()
    expect(
      within(footer).getByRole('button', { name: '重新连接' }),
    ).toBeInTheDocument()

    // Connected state hides manual reconnect button
    act(() => {
      sockets[0].onopen?.()
    })
    expect(
      within(footer).getByText('实时连接已建立 · LIVE'),
    ).toBeInTheDocument()
    expect(
      within(footer).queryByRole('button', { name: '重新连接' }),
    ).not.toBeInTheDocument()

    // Non-4401 close reveals reconnect button and updates footer status
    act(() => {
      sockets[0].onclose?.({ code: 1006 } as CloseEvent)
    })
    expect(within(footer).getByText('实时连接重连中...')).toBeInTheDocument()
    const reconnectBtn = within(footer).getByRole('button', {
      name: '重新连接',
    })

    // Rapid clicks only open one new socket while connecting
    fireEvent.click(reconnectBtn)
    fireEvent.click(reconnectBtn)
    fireEvent.click(reconnectBtn)
    expect(sockets).toHaveLength(2)

    act(() => {
      sockets[1].onopen?.()
    })
    expect(
      within(footer).getByText('实时连接已建立 · LIVE'),
    ).toBeInTheDocument()
    expect(
      within(footer).queryByRole('button', { name: '重新连接' }),
    ).not.toBeInTheDocument()
  })

  it('dispatches quantpilot:unauthorized when /ws/events closes with code 4401', () => {
    const onUnauthorized = vi.fn()
    window.addEventListener('quantpilot:unauthorized', onUnauthorized)
    try {
      renderShell()
      act(() => {
        sockets[0].onclose?.({ code: 4401 } as CloseEvent)
      })
      expect(onUnauthorized).toHaveBeenCalledTimes(1)
      const footer = document.querySelector('.sidebar-footer') as HTMLElement
      expect(within(footer).getByText('实时连接已断开')).toBeInTheDocument()
      expect(
        within(footer).getByRole('button', { name: '重新连接' }),
      ).toBeInTheDocument()
    } finally {
      window.removeEventListener('quantpilot:unauthorized', onUnauthorized)
    }
  })

  it('toggles the mobile navigation drawer with all 9 routes and closes on Escape, backdrop, route change, or desktop resize', async () => {
    Object.defineProperty(window, 'innerWidth', {
      writable: true,
      configurable: true,
      value: 390,
    })
    renderShell()

    await screen.findByText('用户管理')
    const menuBtn = screen.getByRole('button', { name: '打开导航菜单' })
    expect(menuBtn).toHaveAttribute('aria-expanded', 'false')
    expect(menuBtn).toHaveAttribute('aria-controls', 'mobile-nav-drawer')

    // Open drawer and verify all 9 routes (8 standard + admin 用户管理)
    fireEvent.click(menuBtn)
    expect(menuBtn).toHaveAttribute('aria-expanded', 'true')
    expect(document.body.style.overflow).toBe('hidden')
    const drawer = screen.getByRole('dialog', { name: '主导航菜单' })
    expect(drawer.parentElement?.parentElement).toBe(document.body)
    const drawerLinks = within(drawer).getAllByRole('link')
    expect(drawerLinks).toHaveLength(9)
    expect(
      within(drawer).getByRole('link', { name: '用户管理' }),
    ).toBeInTheDocument()

    // Focus starts on close button and Tab/Shift+Tab cycle inside the drawer
    const drawerCloseBtn = within(drawer).getByRole('button', {
      name: '关闭导航菜单',
    })
    expect(drawerCloseBtn).toHaveFocus()
    fireEvent.keyDown(window, { key: 'Tab', shiftKey: true })
    expect(
      within(drawer).getByRole('button', { name: /重新连接/ }),
    ).toHaveFocus()
    fireEvent.keyDown(window, { key: 'Tab' })
    expect(drawerCloseBtn).toHaveFocus()

    // Close with Escape, unlock body scroll, and restore focus
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(
      screen.queryByRole('dialog', { name: '主导航菜单' }),
    ).not.toBeInTheDocument()
    expect(document.body.style.overflow).toBe('')
    expect(menuBtn).toHaveAttribute('aria-expanded', 'false')
    expect(document.activeElement).toBe(menuBtn)

    // Reopen and close via backdrop click
    fireEvent.click(menuBtn)
    const backdrop = document.querySelector(
      '.mobile-drawer-backdrop',
    ) as HTMLElement
    expect(backdrop).toBeTruthy()
    fireEvent.click(backdrop)
    expect(
      screen.queryByRole('dialog', { name: '主导航菜单' }),
    ).not.toBeInTheDocument()

    // Reopen and close automatically when navigating to another route
    fireEvent.click(menuBtn)
    const drawerAgain = screen.getByRole('dialog', { name: '主导航菜单' })
    fireEvent.click(within(drawerAgain).getByRole('link', { name: '风险中心' }))
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: '主导航菜单' }),
      ).not.toBeInTheDocument(),
    )
    expect(screen.getByText('风险中心内容')).toBeInTheDocument()

    // Reopen and close automatically when viewport widens past 820px
    fireEvent.click(menuBtn)
    expect(
      screen.getByRole('dialog', { name: '主导航菜单' }),
    ).toBeInTheDocument()
    act(() => {
      Object.defineProperty(window, 'innerWidth', {
        writable: true,
        configurable: true,
        value: 1280,
      })
      window.dispatchEvent(new Event('resize'))
    })
    expect(
      screen.queryByRole('dialog', { name: '主导航菜单' }),
    ).not.toBeInTheDocument()
  })

  it('displays the active route label in the mobile header and updates on navigation', async () => {
    renderShell(['/trading'])

    const routeTitle = document.querySelector('.mobile-route-title')
    expect(routeTitle).toHaveTextContent('自动交易')

    const menuBtn = screen.getByRole('button', { name: '打开导航菜单' })
    fireEvent.click(menuBtn)
    const drawer = screen.getByRole('dialog', { name: '主导航菜单' })
    fireEvent.click(within(drawer).getByRole('link', { name: '风险中心' }))

    await waitFor(() => expect(routeTitle).toHaveTextContent('风险中心'))
  })

  it('maps nested routes like /strategies/new to their parent navigation label', () => {
    renderShell(['/strategies/new'])

    const routeTitle = document.querySelector('.mobile-route-title')
    expect(routeTitle).toHaveTextContent('策略库')
  })

  it('enforces responsive mobile header and action bar CSS rules', () => {
    const rule = (selector: string, source = css) => {
      const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
      return (
        source.match(
          new RegExp(`(?:^|[\\s}])${escaped}\\s*\\{([^}]*)\\}`),
        )?.[1] ?? ''
      )
    }

    expect(rule('.button')).toMatch(/white-space:\s*nowrap/)
    expect(rule('.button svg')).toMatch(/flex-shrink:\s*0/)
    expect(rule('.form-section-title')).toMatch(/flex-wrap:\s*wrap/)
    expect(rule('.mobile-route-title')).toMatch(/display:\s*none/)

    const mobile820 =
      css.match(/@media \(max-width: 820px\) \{([\s\S]*?)\n\}/)?.[1] ?? ''
    expect(rule('.sidebar > nav', mobile820)).toMatch(/display:\s*none/)
    expect(rule('.mobile-route-title', mobile820)).toMatch(/display:\s*block/)

    const mobile540 =
      css.match(/@media \(max-width: 540px\) \{([\s\S]*?)\n\}/)?.[1] ?? ''
    expect(rule('.button', mobile540)).toMatch(/flex:\s*0 1 auto/)
    expect(rule('.engine-actions', mobile540)).toMatch(
      /flex-direction:\s*column/,
    )
    expect(rule('.engine-actions .button', mobile540)).toMatch(/width:\s*100%/)
    expect(rule('.form-section-title > .button', mobile540)).toMatch(
      /width:\s*100%/,
    )
    expect(
      rule('.page-actions > .button,\n  .page-actions > a', mobile540),
    ).toMatch(/flex:\s*1 1 auto/)
  })
  it('renders persistent live top safety rail and exposes live TradingModeContext when paper === false', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/health')
        return Promise.resolve({ status: 'ok', version: '1.7.1' })
      if (path === '/api/connection')
        return Promise.resolve({
          broker: 'ibkr',
          configured: true,
          connected: true,
          state: 'connected',
          paper: false,
          feed: 'ibkr',
          message: 'IBKR 真实账户已连接',
        })
      if (path === '/api/auth/me')
        return Promise.resolve({
          id: 1,
          username: 'charles',
          role: 'admin',
          is_active: true,
          alpaca_configured: true,
          created_at: '2026-07-15T00:00:00Z',
          last_login_at: null,
        })
      return Promise.resolve({})
    })

    renderShell()

    const rail = await screen.findByRole('region', { name: '实盘安全状态栏' })
    expect(rail).toHaveTextContent(/LIVE 实盘环境/)
    expect(rail).toHaveTextContent(/IBKR 真实账户已连接/)
    expect(document.querySelector('.app-shell')).toHaveClass('app-shell-live')
    expect(screen.getByTestId('trading-mode')).toHaveTextContent(
      'live:ibkr:实盘',
    )
    expect(
      api.mock.calls.filter(([path]) => path === '/api/connection'),
    ).toHaveLength(1)
  })

  it('falls back to neutral unknown TradingModeContext when /api/connection fails and hides live rail', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/health')
        return Promise.resolve({ status: 'ok', version: '1.7.1' })
      if (path === '/api/connection')
        return Promise.reject(new Error('network error'))
      if (path === '/api/auth/me')
        return Promise.resolve({
          id: 1,
          username: 'charles',
          role: 'user',
          is_active: true,
          alpaca_configured: false,
          created_at: '2026-07-15T00:00:00Z',
          last_login_at: null,
        })
      return Promise.resolve({})
    })

    renderShell()

    await screen.findByText('QuantPilot 服务在线')
    expect(screen.getByTestId('trading-mode')).toHaveTextContent(
      'unknown:none:当前账户',
    )
    expect(
      screen.queryByRole('region', { name: '实盘安全状态栏' }),
    ).not.toBeInTheDocument()
  })

  it('renders centralized LiveAccountBanner in Shell, syncs --live-rail-height via ResizeObserver, and shows mobile drawer user and service health', async () => {
    const resizeCallbacks: Array<(entries: ResizeObserverEntry[]) => void> = []
    class MockResizeObserver {
      constructor(cb: (entries: ResizeObserverEntry[]) => void) {
        resizeCallbacks.push(cb)
      }
      observe() {}
      unobserve() {}
      disconnect() {}
    }
    const origRO = globalThis.ResizeObserver
    globalThis.ResizeObserver =
      MockResizeObserver as unknown as typeof ResizeObserver

    try {
      api.mockImplementation((path: string) => {
        if (path === '/api/health')
          return Promise.resolve({ status: 'ok', version: '1.7.1' })
        if (path === '/api/connection')
          return Promise.resolve({
            broker: 'ibkr',
            configured: true,
            connected: true,
            state: 'connected',
            paper: false,
            account_id: 'U778899',
            feed: 'ibkr',
            message: 'IBKR 真实账户已连接',
          })
        if (path === '/api/auth/me')
          return Promise.resolve({
            id: 1,
            username: 'trader_chen',
            role: 'admin',
            is_active: true,
            alpaca_configured: true,
            created_at: '2026-07-15T00:00:00Z',
            last_login_at: null,
          })
        return Promise.resolve({})
      })

      const { unmount } = renderShell()

      // Centralized LiveAccountBanner renders inside Shell with account ID
      expect(
        await screen.findByText(
          /当前连接 IBKR 真实账户 \(U778899\)，策略下单将影响真实资金/,
        ),
      ).toBeInTheDocument()

      // Live rail action has explicit aria-label and concise mobile label
      const riskLink = screen.getByRole('link', { name: '风险与紧急控制' })
      expect(riskLink).toHaveAttribute('href', '/risk')
      expect(riskLink.textContent).toContain('风险控制')

      // ResizeObserver dynamically updates --live-rail-height on documentElement
      resizeCallbacks.forEach((cb) =>
        cb([
          {
            borderBoxSize: [{ blockSize: 52, inlineSize: 390 }],
            contentRect: { height: 52 },
          } as unknown as ResizeObserverEntry,
        ]),
      )
      expect(
        document.documentElement.style.getPropertyValue('--live-rail-height'),
      ).toBe('52px')

      // Open mobile drawer and verify username, role badge, and service health
      fireEvent.click(screen.getByRole('button', { name: '打开导航菜单' }))
      const drawer = screen.getByRole('dialog', { name: '主导航菜单' })
      const footer = drawer.querySelector('.mobile-drawer-footer')!
      expect(footer).toHaveTextContent('trader_chen')
      expect(footer).toHaveTextContent('管理员')
      expect(footer).toHaveTextContent('QuantPilot 服务在线')

      // Unmounting Shell resets --live-rail-height back to 0px
      unmount()
      expect(
        document.documentElement.style.getPropertyValue('--live-rail-height'),
      ).toBe('0px')
    } finally {
      globalThis.ResizeObserver = origRO
    }
  })

  it('uses low-specificity :where() input reset, dynamic toast offsets, and 36px mobile pills in styles.css', () => {
    expect(css).toMatch(
      /:where\(input:not\(\[type='checkbox'\]\):not\(\[type='radio'\]\), textarea, select\)/,
    )
    expect(css).toMatch(
      /\.toast-viewport\s*\{[^}]*top:\s*calc\(72px \+ var\(--live-rail-height,\s*0px\)\)/s,
    )
    expect(css).toMatch(
      /\.toast-viewport\s*\{[^}]*top:\s*calc\(120px \+ var\(--live-rail-height,\s*0px\)\)/s,
    )
    expect(css).toMatch(
      /\.market-segment button,\s*\.symbol-presets button,\s*\.filter-chip\s*\{[^}]*min-height:\s*36px/s,
    )
  })

  it('renders cross-page alert banner, Trading sidebar incident count badge, WS disconnect banner, and alert toast', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/health')
        return Promise.resolve({ status: 'ok', version: '1.7.1' })
      if (path === '/api/connection')
        return Promise.resolve({
          broker: 'alpaca',
          configured: true,
          connected: true,
          state: 'connected',
          paper: true,
          feed: 'iex',
        })
      if (path === '/api/auth/me')
        return Promise.resolve({
          id: 1,
          username: 'charles',
          role: 'admin',
          is_active: true,
          alpaca_configured: true,
          created_at: '2026-07-15T00:00:00Z',
          last_login_at: null,
        })
      if (path === '/api/alerts/active')
        return Promise.resolve({
          incident_count: 2,
          items: [
            {
              id: 'incident:1',
              severity: 'critical',
              category: 'quarantine',
              symbol: 'NVDA',
              message: 'NVDA 执行安全隔离：持仓归属冲突',
              created_at: '2026-07-15T00:00:00Z',
            },
          ],
        })
      return Promise.resolve({})
    })

    renderShell()

    // Global cross-page alert banner with link to /trading
    const alertBanner = await screen.findByTestId('global-alert-banner')
    expect(alertBanner).toHaveTextContent('NVDA 执行安全隔离：持仓归属冲突')
    expect(
      screen.getByRole('link', { name: /前往自动交易处置/ }),
    ).toHaveAttribute('href', '/trading')

    // Numeric incident badge on Trading sidebar link
    expect(
      screen.getAllByLabelText('2 个活跃安全隔离').length,
    ).toBeGreaterThanOrEqual(1)

    // WebSocket alert event displays toast notification
    const ws = sockets.at(-1)!
    act(() => {
      ws.onopen?.()
      ws.onmessage?.({
        data: JSON.stringify({
          event: 'alert',
          data: {
            severity: 'critical',
            category: 'circuit_breaker',
            message: '已触发单日亏损熔断',
          },
        }),
      } as MessageEvent)
    })
    expect(await screen.findByText('已触发单日亏损熔断')).toBeInTheDocument()

    // Closing WebSocket shows visible reconnect banner until socket reconnects
    act(() => {
      ws.onclose?.({ code: 1006 } as CloseEvent)
    })
    expect(
      await screen.findByTestId('ws-disconnect-banner'),
    ).toBeInTheDocument()

    act(() => {
      ws.onopen?.()
    })
    await waitFor(() =>
      expect(
        screen.queryByTestId('ws-disconnect-banner'),
      ).not.toBeInTheDocument(),
    )
  })
})
