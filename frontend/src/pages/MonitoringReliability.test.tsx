import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import Risk from './Risk'
import Strategies from './Strategies'
import Market from './Market'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({ api, formatTime: (value: string) => value || '—' }))
vi.mock('../components/market/MarketChart', () => ({
  default: () => <div>chart</div>,
}))
afterEach(() => {
  cleanup()
  vi.useRealTimers()
  api.mockReset()
})
function show(component: React.ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  render(
    <MemoryRouter>
      <QueryClientProvider client={client}>{component}</QueryClientProvider>
    </MemoryRouter>,
  )
  return client
}

describe('monitoring reliability', () => {
  it('labels stale data and removes the original chart before switching symbols', async () => {
    localStorage.setItem('qp-market-view', JSON.stringify({ symbol: 'SPY' }))
    api.mockImplementation((path: string) => {
      if (path.includes('/bars?symbol=SPY'))
        return Promise.resolve({
          symbol: 'SPY',
          timeframe: '15Min',
          feed: 'iex',
          fetched_at: '2026-12-04T14:46:00Z',
          stale: true,
          bars: [
            {
              timestamp: '2026-12-04T14:30:00Z',
              open: 500,
              high: 501,
              low: 499,
              close: 500.5,
              volume: 1000,
            },
          ],
        })
      if (path.includes('/bars?symbol=QQQ')) return new Promise(() => {})
      if (path.includes('watchlist/groups')) return Promise.resolve([])
      if (path.includes('watch-quotes')) return Promise.resolve({ quotes: [] })
      return Promise.resolve(null)
    })
    show(<Market />)
    expect(await screen.findByText(/刷新未成功，当前为缓存/)).toHaveTextContent(
      '2026-12-04T14:46:00Z',
    )
    expect(screen.getByText('chart')).toBeInTheDocument()
    const input = screen.getByLabelText('查看股票')
    fireEvent.change(input, { target: { value: 'QQQ' } })
    fireEvent.submit(input.closest('form')!)
    expect(screen.queryByText('chart')).not.toBeInTheDocument()
    expect(screen.queryByText(/2026-12-04T14:46/)).not.toBeInTheDocument()
  })
  it('shows the risk request failure instead of loading forever', async () => {
    api.mockRejectedValue(new Error('请求失败 (530)'))
    show(<Risk />)
    expect(await screen.findByText('请求失败 (530)')).toBeInTheDocument()
    expect(screen.queryByText('正在加载风险闸门')).not.toBeInTheDocument()
  })
  it('does not equate an enabled strategy with a running engine', async () => {
    api.mockResolvedValue([
      {
        id: 's',
        name: 'Momentum Breakout',
        enabled: true,
        is_template: false,
        description: '',
        definition: { symbols: ['NVDA'], timeframe: '15Min' },
      },
    ])
    show(<Strategies />)
    expect(await screen.findByText('Momentum Breakout')).toBeInTheDocument()
    expect(screen.queryByText('运行中')).not.toBeInTheDocument()
    expect(screen.getAllByText('已启用').length).toBeGreaterThan(0)
  })
  it('shows bar time and schedules refreshing rather than implying an old quote is live', async () => {
    api.mockImplementation((path: string) => {
      if (path.startsWith('/api/watchlist/groups'))
        return Promise.resolve([
          { id: 1, name: '自选', position: 0, symbols: ['NVDA'] },
        ])
      if (path.startsWith('/api/market/watch-quotes'))
        return Promise.resolve({
          as_of: '2026-11-04T18:31:00Z',
          quotes: [
            {
              symbol: 'NVDA',
              price: 101,
              change: 1,
              change_pct: 1,
              session: 'regular',
            },
          ],
        })
      if (path.startsWith('/api/market/detail'))
        return Promise.resolve({
          symbol: 'NVDA',
          name: 'NVIDIA Corp',
          exchange: 'NASDAQ',
          price: 101,
          change: 1,
          change_pct: 1,
        })
      if (path.startsWith('/api/market/bars'))
        return Promise.resolve({
          symbol: 'NVDA',
          timeframe: '15Min',
          feed: 'iex',
          fetched_at: '2026-11-04T18:31:00Z',
          stale: false,
          bars: [
            {
              timestamp: '2026-11-04T18:30:00Z',
              open: 100,
              high: 102,
              low: 99,
              close: 101,
              volume: 10,
            },
          ],
        })
      return Promise.resolve(null)
    })
    localStorage.setItem('qp-market-view', JSON.stringify({ symbol: 'NVDA' }))
    vi.useFakeTimers()
    show(<Market />)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1)
    })
    expect(screen.getByText(/2026-11-04T18:30:00Z/)).toBeInTheDocument()
    expect(screen.getByText('NVIDIA Corp · NASDAQ')).toBeInTheDocument()
    const reads = () =>
      api.mock.calls.filter(([path]) => path.includes('/api/market/bars'))
        .length
    expect(reads()).toBe(1)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15000)
    })
    expect(reads()).toBeGreaterThan(1)
  })
})
