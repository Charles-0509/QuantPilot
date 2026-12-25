import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Market from './Market'

const { api, renderCounts } = vi.hoisted(() => ({
  api: vi.fn(),
  renderCounts: { chart: 0, watchlist: 0, detail: 0 },
}))
vi.mock('../api', () => ({
  api,
  formatTime: (value?: string | null) => value || '—',
}))
vi.mock('../components/market/MarketChart', () => ({
  default: () => {
    renderCounts.chart += 1
    return <div>chart</div>
  },
}))
vi.mock('../components/market/WatchlistPanel', async () => {
  const actual = await vi.importActual<{
    default: React.ComponentType<Record<string, unknown>>
  }>('../components/market/WatchlistPanel')
  const RealWatchlistPanel = actual.default
  return {
    default: (props: Record<string, unknown>) => {
      renderCounts.watchlist += 1
      return <RealWatchlistPanel {...props} />
    },
  }
})
vi.mock('../components/market/SymbolDetailPanel', async () => {
  const actual = await vi.importActual<{
    default: React.ComponentType<Record<string, unknown>>
  }>('../components/market/SymbolDetailPanel')
  const RealSymbolDetailPanel = actual.default
  return {
    default: (props: Record<string, unknown>) => {
      renderCounts.detail += 1
      return <RealSymbolDetailPanel {...props} />
    },
  }
})

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <Market />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Market unconfigured broker prompt', () => {
  afterEach(() => {
    cleanup()
    vi.useRealTimers()
  })

  beforeEach(() => {
    api.mockReset()
    renderCounts.chart = 0
    renderCounts.watchlist = 0
    renderCounts.detail = 0
    localStorage.setItem('qp-market-view', JSON.stringify({ symbol: 'SPY' }))
  })

  it('shows an actionable setup prompt with a link to /settings#broker-credentials when broker is unconfigured', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/connection') {
        return Promise.resolve({
          configured: false,
          connected: false,
          state: 'unconfigured',
          paper: true,
          feed: 'iex',
          message: '尚未配置',
        })
      }
      if (path === '/api/watchlist/groups') {
        return Promise.resolve([
          { id: 1, name: '自选', position: 0, symbols: ['SPY'] },
        ])
      }
      if (path === '/api/brokers/market-data') {
        return Promise.resolve({
          source: 'alpaca',
          label: 'Alpaca 免费行情',
          live: 'IEX',
          history: 'SIP',
        })
      }
      return Promise.resolve(null)
    })

    renderPage()

    expect(
      await screen.findByText('连接券商账户后即可查看实时行情与 K 线'),
    ).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /配置券商连接/ })).toHaveAttribute(
      'href',
      '/settings#broker-credentials',
    )
    expect(screen.queryByText('暂时无法完成请求')).not.toBeInTheDocument()
    expect(screen.queryByText(/自动重试/)).not.toBeInTheDocument()
  })

  it('keeps degraded error panel messaging when broker is configured and bars fail', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/connection') {
        return Promise.resolve({
          configured: true,
          connected: false,
          state: 'degraded',
          paper: true,
          feed: 'iex',
          message: '连接不稳定',
        })
      }
      if (path === '/api/watchlist/groups') {
        return Promise.resolve([
          { id: 1, name: '自选', position: 0, symbols: ['SPY'] },
        ])
      }
      if (path.startsWith('/api/market/bars')) {
        return Promise.reject(
          Object.assign(new Error('Alpaca 服务暂时不可用，系统会自动重试'), {
            status: 503,
          }),
        )
      }
      if (path.startsWith('/api/market/detail')) {
        return Promise.reject(
          Object.assign(new Error('Alpaca 服务暂时不可用'), { status: 503 }),
        )
      }
      if (path.startsWith('/api/market/watch-quotes')) {
        return Promise.resolve({ as_of: '2026-12-22T02:00:00Z', quotes: [] })
      }
      return Promise.resolve(null)
    })

    renderPage()

    expect(
      await screen.findByText('Alpaca 服务暂时不可用，系统会自动重试'),
    ).toBeInTheDocument()
    expect(
      screen.queryByText('连接券商账户后即可查看实时行情与 K 线'),
    ).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '重试' })).toBeInTheDocument()
  })

  it('recovers watchlist and chart after timeout errors via retry buttons', async () => {
    const timeoutErr = new Error('signal timed out')
    timeoutErr.name = 'TimeoutError'
    let groupCalls = 0
    let barCalls = 0
    api.mockImplementation((path: string) => {
      if (path === '/api/connection') {
        return Promise.resolve({
          configured: true,
          connected: true,
          state: 'connected',
          paper: true,
          feed: 'iex',
          message: '已连接',
        })
      }
      if (path === '/api/watchlist/groups') {
        groupCalls += 1
        if (groupCalls === 1) return Promise.reject(timeoutErr)
        return Promise.resolve([
          { id: 1, name: '核心自选', position: 0, symbols: ['SPY'] },
        ])
      }
      if (path.startsWith('/api/market/bars')) {
        barCalls += 1
        if (barCalls === 1) return Promise.reject(timeoutErr)
        return Promise.resolve({
          symbol: 'SPY',
          bars: [
            {
              timestamp: '2026-12-22T15:00:00Z',
              open: 500,
              high: 502,
              low: 499,
              close: 501,
              volume: 1000,
            },
          ],
        })
      }
      if (path.startsWith('/api/market/watch-quotes')) {
        return Promise.resolve({ as_of: '2026-12-22T15:00:00Z', quotes: [] })
      }
      return Promise.resolve(null)
    })

    renderPage()
    const retryButtons = await screen.findAllByRole('button', { name: '重试' })
    expect(retryButtons).toHaveLength(2)
    expect(screen.getAllByText('请求超时，请检查服务连接后重试')).toHaveLength(
      2,
    )

    retryButtons.forEach((btn) => fireEvent.click(btn))
    expect(await screen.findByText('chart')).toBeInTheDocument()
    expect(await screen.findByText('核心自选')).toBeInTheDocument()
  })

  it('does not re-render MarketChart, WatchlistPanel, or SymbolDetailPanel on search keystrokes', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/connection') {
        return Promise.resolve({
          configured: true,
          connected: true,
          state: 'connected',
          paper: true,
          feed: 'iex',
          message: '已连接',
        })
      }
      if (path === '/api/watchlist/groups') {
        return Promise.resolve([
          { id: 1, name: '自选', position: 0, symbols: ['SPY'] },
        ])
      }
      if (path.startsWith('/api/market/watch-quotes')) {
        return Promise.resolve({
          as_of: '2026-12-22T02:00:00Z',
          quotes: [
            {
              symbol: 'SPY',
              price: 501,
              change: 1,
              change_pct: 0.2,
              session: 'regular',
            },
          ],
        })
      }
      if (path.startsWith('/api/market/detail')) {
        return Promise.resolve({
          symbol: 'SPY',
          name: 'SPDR S&P 500 ETF',
          exchange: 'ARCA',
          price: 501,
          change: 1,
          change_pct: 0.2,
        })
      }
      if (path.startsWith('/api/market/bars')) {
        return Promise.resolve({
          symbol: 'SPY',
          timeframe: '15Min',
          feed: 'iex',
          fetched_at: '2026-12-22T02:00:00Z',
          stale: false,
          bars: [
            {
              timestamp: '2026-12-22T01:45:00Z',
              open: 500,
              high: 502,
              low: 499,
              close: 501,
              volume: 1000,
            },
          ],
        })
      }
      return Promise.resolve(null)
    })

    renderPage()

    expect(await screen.findByText('chart')).toBeInTheDocument()
    expect(
      await screen.findByText('SPDR S&P 500 ETF · ARCA'),
    ).toBeInTheDocument()

    const before = { ...renderCounts }
    const input = screen.getByLabelText('查看股票')
    fireEvent.change(input, { target: { value: 'N' } })
    fireEvent.change(input, { target: { value: 'NV' } })
    fireEvent.change(input, { target: { value: 'NVD' } })
    fireEvent.change(input, { target: { value: 'NVDA' } })

    expect(input).toHaveValue('NVDA')
    expect(renderCounts).toEqual(before)
  })
  it('does not poll connection or market-detail and uses a long interval for 1Day bars', async () => {
    vi.useFakeTimers()
    localStorage.setItem(
      'qp-market-view',
      JSON.stringify({ symbol: 'SPY', timeframe: '1Day' }),
    )
    api.mockImplementation((path: string) => {
      if (path === '/api/connection') {
        return Promise.resolve({
          configured: true,
          connected: true,
          state: 'connected',
          paper: true,
          feed: 'iex',
          message: '正常',
        })
      }
      if (path === '/api/watchlist/groups') {
        return Promise.resolve([
          { id: 1, name: '自选', position: 0, symbols: ['SPY'] },
        ])
      }
      if (path === '/api/brokers/market-data') {
        return Promise.resolve({
          source: 'alpaca',
          label: 'Alpaca 免费行情',
          live: 'IEX',
          history: 'SIP',
        })
      }
      if (path.startsWith('/api/market/watch-quotes')) {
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
      }
      if (path.startsWith('/api/market/detail')) {
        return Promise.resolve({
          symbol: 'SPY',
          name: 'SPDR S&P 500 ETF Trust',
          price: 500,
        })
      }
      if (path.startsWith('/api/market/bars')) {
        return Promise.resolve({
          symbol: 'SPY',
          bars: [
            {
              timestamp: '2026-12-22T05:00:00Z',
              open: 499,
              high: 501,
              low: 498,
              close: 500,
              volume: 1000,
              feed: 'sip',
            },
          ],
        })
      }
      return Promise.resolve(null)
    })

    renderPage()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1)
    })

    api.mockClear()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(65_000)
    })
    expect(
      api.mock.calls.filter(([path]) => path === '/api/connection'),
    ).toHaveLength(0)
    expect(
      api.mock.calls.filter(([path]) => path.startsWith('/api/market/detail')),
    ).toHaveLength(0)
    expect(
      api.mock.calls.filter(([path]) => path.startsWith('/api/market/bars')),
    ).toHaveLength(0)
    // watch-quotes still refreshes during regular hours (every 20s -> 3 times in 65s)
    expect(
      api.mock.calls.filter(([path]) =>
        path.startsWith('/api/market/watch-quotes'),
      ).length,
    ).toBeLessThanOrEqual(4)
  })

  it('hydrates symbol from ?symbol= query param and shows inline validation error for invalid ticker', async () => {
    const { fireEvent } = await import('@testing-library/react')
    api.mockImplementation((path: string) => {
      if (path === '/api/connection') {
        return Promise.resolve({
          configured: true,
          connected: true,
          state: 'connected',
          paper: true,
          feed: 'iex',
          message: '正常',
        })
      }
      if (path === '/api/watchlist/groups') {
        return Promise.resolve([
          { id: 1, name: '自选', position: 0, symbols: ['SPY', 'NVDA'] },
        ])
      }
      if (path.startsWith('/api/market/watch-quotes')) {
        return Promise.resolve({ as_of: '2026-12-22T02:00:00Z', quotes: [] })
      }
      if (path.startsWith('/api/market/bars')) {
        return Promise.resolve({
          symbol: 'NVDA',
          timeframe: '15Min',
          bars: [],
        })
      }
      if (path.startsWith('/api/market/detail')) {
        return Promise.resolve({
          symbol: 'NVDA',
          price: 130,
          change_pct: 2.1,
        })
      }
      return Promise.resolve(null)
    })

    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <MemoryRouter initialEntries={['/market?symbol=nvda']}>
        <QueryClientProvider client={client}>
          <Market />
        </QueryClientProvider>
      </MemoryRouter>,
    )

    expect(await screen.findByText('NVDA')).toBeInTheDocument()
    const input = screen.getByLabelText('查看股票')
    fireEvent.change(input, { target: { value: '!!!INVALID!!!' } })
    fireEvent.submit(input.closest('form')!)
    expect(await screen.findByRole('alert')).toHaveTextContent('格式无效')
  })
})
