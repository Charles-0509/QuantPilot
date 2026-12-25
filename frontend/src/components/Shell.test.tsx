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
import { useWsStatus } from './shellContext'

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
  return <div data-testid="ws-status">{status}</div>
}

function renderShell(initialEntries = ['/']) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  const result = render(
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
    </QueryClientProvider>,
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

  it('invalidates portfolio, signals, risk-actions, performance, and dashboard on live WebSocket events', async () => {
    const { client } = renderShell()
    const invalidateSpy = vi.spyOn(client, 'invalidateQueries')

    await screen.findByText('QuantPilot 服务在线')
    const socket = sockets[0]
    expect(socket).toBeDefined()

    for (const event of ['signal', 'trade_update', 'engine', 'connection']) {
      invalidateSpy.mockClear()
      act(() => {
        socket.onmessage?.({ data: JSON.stringify({ event }) } as MessageEvent)
      })
      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['dashboard'] })
      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['portfolio'] })
      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['signals'] })
      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['risk-actions'] })
      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['performance'] })
    }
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
    const drawer = screen.getByRole('dialog', { name: '主导航菜单' })
    expect(within(drawer).getAllByRole('link')).toHaveLength(9)
    expect(
      within(drawer).getByRole('link', { name: '用户管理' }),
    ).toBeInTheDocument()

    // Close with Escape and restore focus
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(
      screen.queryByRole('dialog', { name: '主导航菜单' }),
    ).not.toBeInTheDocument()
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
})
