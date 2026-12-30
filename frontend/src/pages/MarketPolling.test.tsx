import { act, cleanup, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import * as timeModule from '../time'
import Market from './Market'

const { api, seriesMocks } = vi.hoisted(() => {
  const CandlestickSeries = { type: 'Candlestick' }
  const HistogramSeries = { type: 'Histogram' }
  const LineSeries = { type: 'Line' }
  const api = vi.fn()
  const candles = { setData: vi.fn(), applyOptions: vi.fn() }
  const volume = { setData: vi.fn(), applyOptions: vi.fn() }
  const ma: Array<{
    setData: ReturnType<typeof vi.fn>
    applyOptions: ReturnType<typeof vi.fn>
  }> = []
  const createChart = vi.fn(() => {
    ma.length = 0
    return {
      addSeries: vi.fn((definition: unknown) => {
        if (definition === CandlestickSeries) return candles
        if (definition === HistogramSeries) return volume
        const line = { setData: vi.fn(), applyOptions: vi.fn() }
        ma.push(line)
        return line
      }),
      priceScale: vi.fn(() => ({ applyOptions: vi.fn() })),
      timeScale: vi.fn(() => ({ setVisibleLogicalRange: vi.fn() })),
      subscribeCrosshairMove: vi.fn(),
      applyOptions: vi.fn(),
      remove: vi.fn(),
    }
  })
  return {
    api,
    seriesMocks: {
      CandlestickSeries,
      HistogramSeries,
      LineSeries,
      candles,
      volume,
      ma,
      createChart,
    },
  }
})

vi.mock('../api', () => ({
  api,
  formatTime: (value?: string | null) => value || '—',
}))

vi.mock('lightweight-charts', () => ({
  CandlestickSeries: seriesMocks.CandlestickSeries,
  HistogramSeries: seriesMocks.HistogramSeries,
  LineSeries: seriesMocks.LineSeries,
  createChart: seriesMocks.createChart,
  ColorType: { Solid: 'solid' },
  CrosshairMode: { Normal: 0 },
}))

describe('Market 15-second polling structural sharing', () => {
  afterEach(() => {
    cleanup()
    vi.useRealTimers()
    vi.restoreAllMocks()
    api.mockReset()
    seriesMocks.candles.setData.mockClear()
    seriesMocks.volume.setData.mockClear()
    seriesMocks.ma.forEach((line) => line.setData.mockClear())
    seriesMocks.createChart.mockClear()
  })

  it('preserves bars array reference and skips MarketChart setData across unchanged 15s polls', async () => {
    localStorage.setItem('qp-market-view', JSON.stringify({ symbol: 'SPY' }))
    const parseSpy = vi.spyOn(timeModule, 'parseUtcDate')
    let pollCount = 0
    const rawBars = () => [
      {
        timestamp: '2026-12-04T14:30:00Z',
        open: 500,
        high: 502,
        low: 499,
        close: 501,
        volume: 12000,
      },
      {
        timestamp: '2026-12-04T14:45:00Z',
        open: 501,
        high: 503,
        low: 500,
        close: 502,
        volume: 15000,
      },
    ]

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
        return Promise.resolve({ as_of: '2026-12-04T14:46:00Z', quotes: [] })
      }
      if (path.startsWith('/api/market/detail')) {
        return Promise.resolve({
          symbol: 'SPY',
          name: 'SPDR S&P 500 ETF',
          exchange: 'ARCA',
          price: 502,
          change: 1,
          change_pct: 0.2,
        })
      }
      if (path.startsWith('/api/market/bars')) {
        pollCount += 1
        return Promise.resolve({
          symbol: 'SPY',
          timeframe: '15Min',
          feed: 'iex',
          fetched_at:
            pollCount === 1 ? '2026-12-04T14:46:00Z' : '2026-12-04T14:46:15Z',
          stale: false,
          bars: rawBars(),
        })
      }
      return Promise.resolve(null)
    })

    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })

    vi.useFakeTimers()
    render(
      <MemoryRouter>
        <QueryClientProvider client={client}>
          <Market />
        </QueryClientProvider>
      </MemoryRouter>,
    )

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1)
    })

    expect(pollCount).toBe(1)
    expect(screen.getByText(/2026-12-04T14:46:00Z/)).toBeInTheDocument()
    const firstQueryData = client.getQueryData<{ bars: unknown[] }>([
      'bars',
      'SPY',
      '15Min',
      undefined,
    ])
    expect(firstQueryData?.bars).toHaveLength(2)
    expect(parseSpy).toHaveBeenCalledTimes(2)
    expect(seriesMocks.candles.setData).toHaveBeenCalledTimes(1)
    expect(seriesMocks.volume.setData).toHaveBeenCalledTimes(1)
    seriesMocks.ma.forEach((line) => {
      expect(line.setData).toHaveBeenCalledTimes(1)
    })

    await act(async () => {
      await vi.advanceTimersByTimeAsync(15000)
    })

    expect(pollCount).toBe(2)
    expect(screen.getByText(/2026-12-04T14:46:15Z/)).toBeInTheDocument()
    const secondQueryData = client.getQueryData<{ bars: unknown[] }>([
      'bars',
      'SPY',
      '15Min',
      undefined,
    ])
    // TanStack Query structural sharing preserves the exact bars array reference
    expect(secondQueryData?.bars).toBe(firstQueryData?.bars)
    // Zero additional timestamp parses or setData calls on the unchanged poll
    expect(parseSpy).toHaveBeenCalledTimes(2)
    expect(seriesMocks.candles.setData).toHaveBeenCalledTimes(1)
    expect(seriesMocks.volume.setData).toHaveBeenCalledTimes(1)
    seriesMocks.ma.forEach((line) => {
      expect(line.setData).toHaveBeenCalledTimes(1)
    })
  })
})
