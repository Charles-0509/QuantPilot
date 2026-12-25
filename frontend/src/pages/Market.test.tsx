import { cleanup, render, screen } from '@testing-library/react'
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
