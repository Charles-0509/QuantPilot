import { act, cleanup, render } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Shell from '../components/Shell'
import { ToastProvider } from '../components/Toast'
import Dashboard from './Dashboard'
import Market from './Market'
import Risk from './Risk'
import Trading from './Trading'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({
  api,
  formatTime: (value?: string | null) => value || '—',
  money: (value: unknown) => String(value),
  number: (value: unknown) => String(value),
}))
vi.mock('../components/market/MarketChart', () => ({
  default: () => <div>chart</div>,
}))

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

function mockBackend() {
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
        message: '正常',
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
    if (path === '/api/brokers/market-data')
      return Promise.resolve({
        source: 'alpaca',
        label: 'Alpaca 免费行情',
        live: 'IEX',
        history: 'SIP',
      })
    if (path === '/api/engine')
      return Promise.resolve({
        status: 'running',
        operational_status: 'running',
        accepting_new_orders: true,
        broker: 'alpaca',
        paper: true,
        control_context: 'alpaca:paper',
        reason: '运行中',
        last_heartbeat: '2026-07-15T01:05:00Z',
      })
    if (path === '/api/portfolio')
      return Promise.resolve({
        status: 'ok',
        as_of: '2026-07-15T01:05:00Z',
        source: 'alpaca',
        paper: true,
        errors: [],
        checks: [],
        orders: [],
        positions: [],
      })
    if (path === '/api/dashboard')
      return Promise.resolve({
        connection: {
          configured: true,
          connected: true,
          state: 'connected',
          paper: true,
          feed: 'iex',
          message: '正常',
        },
        account: {
          equity: '100000',
          last_equity: '100000',
          buying_power: '200000',
        },
        positions: [],
        orders: [],
        clock: { is_open: false },
        availability: {
          account: 'fresh',
          positions: 'fresh',
          orders: 'fresh',
          clock: 'fresh',
        },
        portfolio: {
          as_of: '2026-07-15T01:05:00Z',
          source: 'alpaca',
          paper: true,
          status: 'ok',
          errors: [],
          checks: [],
          market_open: false,
        },
        engine: {
          status: 'running',
          operational_status: 'running',
          accepting_new_orders: true,
          reason: '运行中',
          last_heartbeat: '2026-07-15T01:05:00Z',
        },
        events: [],
        signals: [],
      })
    if (path === '/api/risk-settings')
      return Promise.resolve({
        id: 1,
        max_symbol_pct: 10,
        max_total_exposure_pct: 80,
        max_positions: 8,
        max_daily_loss_pct: 3,
        max_intraday_drawdown_pct: 5,
        stale_data_seconds: 900,
        cash_sweep_enabled: true,
        cash_sweep_symbol: 'SGOV',
        cash_sweep_buffer_pct: 2,
        cash_sweep_paused_until: null,
        cash_sweep_cooldown_minutes: 60,
        cash_sweep_min_trade_usd: 1000,
      })
    if (path === '/api/cash-sweep/status')
      return Promise.resolve({ state: 'ready', reason: 'ok' })
    if (path === '/api/watchlist/groups')
      return Promise.resolve([
        { id: 1, name: '自选', position: 0, symbols: ['SPY'] },
      ])
    if (path.startsWith('/api/market/watch-quotes'))
      return Promise.resolve({
        as_of: '2026-12-22T15:00:00Z',
        quotes: [
          {
            symbol: 'SPY',
            price: 500,
            price_time: '2026-12-22T15:00:00Z',
            session: 'regular',
            prev_close: 498,
            change: 2,
            change_pct: 0.4,
            open: 499,
            high: 501,
            low: 498,
            volume_live: 1000,
            prev_volume: 1000,
            avg_volume_30: 1000,
            high_52w: 510,
            low_52w: 400,
            history_feed: 'sip',
            live_feed: 'iex',
          },
        ],
      })
    if (path.startsWith('/api/market/detail'))
      return Promise.resolve({
        symbol: 'SPY',
        name: 'SPDR S&P 500 ETF Trust',
        price: 500,
      })
    if (path.startsWith('/api/market/bars'))
      return Promise.resolve([
        {
          timestamp: '2026-12-22T05:00:00Z',
          open: 499,
          high: 501,
          low: 498,
          close: 500,
          volume: 1000,
          feed: 'sip',
        },
      ])
    return Promise.resolve([])
  })
}

async function measureIdleRequestsPerMinute(route: string) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  render(
    <ToastProvider>
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[route]}>
          <Routes>
            <Route element={<Shell />}>
              <Route index element={<Dashboard />} />
              <Route path="trading" element={<Trading />} />
              <Route path="risk" element={<Risk />} />
              <Route path="market" element={<Market />} />
            </Route>
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>
    </ToastProvider>,
  )

  await act(async () => {
    sockets[sockets.length - 1]?.onopen?.()
    await vi.advanceTimersByTimeAsync(10)
  })

  api.mockClear()
  await act(async () => {
    await vi.advanceTimersByTimeAsync(60_000)
  })
  return api.mock.calls.map(([path]) => String(path))
}

describe('Idle connected tab request rates per minute', () => {
  beforeEach(() => {
    sockets.length = 0
    vi.useFakeTimers()
    vi.stubGlobal('WebSocket', MockWebSocket)
    api.mockReset()
    mockBackend()
    localStorage.setItem(
      'qp-market-view',
      JSON.stringify({ symbol: 'SPY', timeframe: '1Day' }),
    )
  })

  afterEach(() => {
    cleanup()
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('keeps idle /trading traffic at 4 req/min or fewer and portfolio_snapshot calls at 1/min', async () => {
    const calls = await measureIdleRequestsPerMinute('/trading')
    expect(calls.length).toBeLessThanOrEqual(4)
    expect(
      calls.filter((p) => p === '/api/portfolio').length,
    ).toBeLessThanOrEqual(1)
  })

  it('keeps idle /risk traffic at 4 req/min or fewer and portfolio_snapshot calls at 1/min', async () => {
    const calls = await measureIdleRequestsPerMinute('/risk')
    expect(calls.length).toBeLessThanOrEqual(4)
    expect(
      calls.filter((p) => p === '/api/portfolio').length,
    ).toBeLessThanOrEqual(1)
  })

  it('keeps idle / (Dashboard) traffic at 3 req/min or fewer and dashboard calls at 1/min', async () => {
    const calls = await measureIdleRequestsPerMinute('/')
    expect(calls.length).toBeLessThanOrEqual(3)
    expect(
      calls.filter((p) => p === '/api/dashboard').length,
    ).toBeLessThanOrEqual(1)
  })

  it('keeps idle /market (1Day) traffic at 6 req/min or fewer with zero market-detail polls', async () => {
    const calls = await measureIdleRequestsPerMinute('/market')
    expect(calls.length).toBeLessThanOrEqual(6)
    expect(
      calls.filter((p) => p.startsWith('/api/market/detail')),
    ).toHaveLength(0)
  })
})
