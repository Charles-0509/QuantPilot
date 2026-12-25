import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Market from './Market'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({
  api,
  formatTime: (value?: string | null) => value || '—',
}))
vi.mock('../components/market/MarketChart', () => ({
  default: () => <div>chart</div>,
}))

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
  afterEach(cleanup)

  beforeEach(() => {
    api.mockReset()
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
        return Promise.resolve([
          {
            timestamp: '2026-12-22T15:00:00Z',
            open: 500,
            high: 502,
            low: 499,
            close: 501,
            volume: 1000,
          },
        ])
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
})
