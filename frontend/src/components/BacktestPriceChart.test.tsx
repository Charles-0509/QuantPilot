import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import BacktestPriceChart from './BacktestPriceChart'
import type { ChartFocus } from './backtestChartUtils'

const chartMocks = vi.hoisted(() => {
  const CandlestickSeries = { type: 'Candlestick' }
  const HistogramSeries = { type: 'Histogram' }
  const setDataCandles = vi.fn()
  const setDataVolume = vi.fn()
  const setMarkers = vi.fn()
  const detachMarkers = vi.fn()
  const createSeriesMarkers = vi.fn((_series, initialMarkers) => {
    if (initialMarkers !== undefined) {
      setMarkers(initialMarkers)
    }
    return {
      setMarkers,
      markers: () => [],
      detach: detachMarkers,
    }
  })
  const createPriceLine = vi.fn((opts) => ({ opts }))
  const removePriceLine = vi.fn()
  const setVisibleLogicalRange = vi.fn()
  const applyOptions = vi.fn()
  const remove = vi.fn()
  return {
    CandlestickSeries,
    HistogramSeries,
    setDataCandles,
    setDataVolume,
    setMarkers,
    detachMarkers,
    createSeriesMarkers,
    createPriceLine,
    removePriceLine,
    setVisibleLogicalRange,
    applyOptions,
    remove,
  }
})

vi.mock('lightweight-charts', () => ({
  CandlestickSeries: chartMocks.CandlestickSeries,
  HistogramSeries: chartMocks.HistogramSeries,
  ColorType: { Solid: 'solid' },
  CrosshairMode: { Normal: 0 },
  LineStyle: { Dashed: 2 },
  createSeriesMarkers: chartMocks.createSeriesMarkers,
  createChart: vi.fn(() => ({
    addSeries: (definition: unknown) => {
      if (definition === chartMocks.CandlestickSeries) {
        return {
          setData: chartMocks.setDataCandles,
          createPriceLine: chartMocks.createPriceLine,
          removePriceLine: chartMocks.removePriceLine,
        }
      }
      return {
        setData: chartMocks.setDataVolume,
      }
    },
    priceScale: () => ({ applyOptions: vi.fn() }),
    timeScale: () => ({
      setVisibleLogicalRange: chartMocks.setVisibleLogicalRange,
    }),
    subscribeCrosshairMove: vi.fn(),
    applyOptions: chartMocks.applyOptions,
    remove: chartMocks.remove,
  })),
}))

function sampleBars() {
  return Array.from({ length: 15 }, (_, i) => {
    const day = String(i + 1).padStart(2, '0')
    return {
      timestamp: `2025-03-${day}T00:00:00Z`,
      open: 170 + i,
      high: 172 + i,
      low: 169 + i,
      close: 171 + i,
      volume: 15000 + i * 500,
      symbol: 'GOOGL',
      timeframe: '1Day',
      feed: 'sip',
    }
  })
}

function wrap(ui: React.ReactElement) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>)
}

describe('BacktestPriceChart', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('shows clear fallback message for legacy runs without a saved snapshot', () => {
    const fetchSpy = vi.fn()
    vi.stubGlobal('fetch', fetchSpy)

    wrap(
      <BacktestPriceChart
        runId="legacy-run"
        symbols={['GOOGL']}
        activeSymbol="GOOGL"
        onSelectSymbol={vi.fn()}
        hasSnapshot={false}
        trades={[]}
        selectedFocus={null}
        showSignalMarkers={false}
        onToggleSignalMarkers={vi.fn()}
      />,
    )

    expect(screen.getByText('此历史回测未保存行情快照')).toBeInTheDocument()
    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it('renders bars, draws trade price lines, and toggles rejected markers without resetting zoom', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        json: async () => sampleBars(),
      }),
    )

    const trades = [
      {
        symbol: 'GOOGL',
        entry_time: '2025-03-04T00:00:00Z',
        exit_time: '2025-03-09T00:00:00Z',
        entry_price: 174.2,
        exit_price: 186.5,
        pnl: 1230,
        reason: '止盈',
      },
    ]
    const decisions = [
      {
        symbol: 'GOOGL',
        signal_time: '2025-03-02T00:00:00Z',
        action: 'buy' as const,
        status: 'rejected' as const,
        reason: '风控限制',
      },
    ]
    const focus: ChartFocus = {
      kind: 'trade',
      id: 'trade-1',
      symbol: 'GOOGL',
      entryTime: '2025-03-04T00:00:00Z',
      exitTime: '2025-03-09T00:00:00Z',
      entryPrice: 174.2,
      exitPrice: 186.5,
      pnl: 1230,
      reason: '止盈',
    }
    const onSelectSymbol = vi.fn()
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })

    const { rerender } = render(
      <QueryClientProvider client={client}>
        <BacktestPriceChart
          runId="run-1"
          symbols={['GOOGL', 'AAPL']}
          activeSymbol="GOOGL"
          onSelectSymbol={onSelectSymbol}
          hasSnapshot={true}
          timeframe="1Day"
          trades={trades}
          decisions={decisions}
          selectedFocus={focus}
          showSignalMarkers={false}
          onToggleSignalMarkers={vi.fn()}
        />
      </QueryClientProvider>,
    )

    await waitFor(() => {
      expect(chartMocks.setDataCandles).toHaveBeenCalled()
    })

    expect(screen.getByTestId('selected-focus-pill')).toHaveTextContent('GOOGL')
    expect(chartMocks.createPriceLine).toHaveBeenCalledTimes(2)
    expect(chartMocks.setMarkers).toHaveBeenLastCalledWith(
      expect.arrayContaining([
        expect.objectContaining({ text: '买入 174.20' }),
        expect.objectContaining({ text: '止盈 186.50' }),
      ]),
    )
    const rangeCallsBeforeToggle =
      chartMocks.setVisibleLogicalRange.mock.calls.length
    expect(rangeCallsBeforeToggle).toBe(1)

    // Toggle rejected signal markers on: markers update, zoom range is NOT reset
    rerender(
      <QueryClientProvider client={client}>
        <BacktestPriceChart
          runId="run-1"
          symbols={['GOOGL', 'AAPL']}
          activeSymbol="GOOGL"
          onSelectSymbol={onSelectSymbol}
          hasSnapshot={true}
          timeframe="1Day"
          trades={trades}
          decisions={decisions}
          selectedFocus={focus}
          showSignalMarkers={true}
          onToggleSignalMarkers={vi.fn()}
        />
      </QueryClientProvider>,
    )

    await waitFor(() => {
      expect(chartMocks.setMarkers).toHaveBeenLastCalledWith(
        expect.arrayContaining([expect.objectContaining({ text: '风控拒绝' })]),
      )
    })
    expect(chartMocks.setVisibleLogicalRange).toHaveBeenCalledTimes(
      rangeCallsBeforeToggle,
    )

    // Switching symbol tab invokes callback
    fireEvent.click(screen.getByRole('tab', { name: 'AAPL' }))
    expect(onSelectSymbol).toHaveBeenCalledWith('AAPL')
  })

  it('supports roving tabIndex, arrow/Home/End keyboard navigation, and tabpanel wiring on symbol tabs', () => {
    const fetchSpy = vi.fn()
    vi.stubGlobal('fetch', fetchSpy)
    const onSelectSymbol = vi.fn()

    const { rerender } = wrap(
      <BacktestPriceChart
        runId="run-kbd"
        symbols={['GOOGL', 'AAPL', 'MSFT']}
        activeSymbol="GOOGL"
        onSelectSymbol={onSelectSymbol}
        hasSnapshot={false}
        trades={[]}
        selectedFocus={null}
        showSignalMarkers={false}
        onToggleSignalMarkers={vi.fn()}
      />,
    )

    const googlTab = screen.getByRole('tab', { name: 'GOOGL' })
    const aaplTab = screen.getByRole('tab', { name: 'AAPL' })
    const msftTab = screen.getByRole('tab', { name: 'MSFT' })
    const panel = screen.getByRole('tabpanel')

    expect(googlTab).toHaveAttribute('tabindex', '0')
    expect(aaplTab).toHaveAttribute('tabindex', '-1')
    expect(msftTab).toHaveAttribute('tabindex', '-1')
    expect(googlTab).toHaveAttribute('aria-controls', panel.id)
    expect(panel).toHaveAttribute('aria-labelledby', googlTab.id)

    googlTab.focus()
    fireEvent.keyDown(googlTab, { key: 'ArrowRight' })
    expect(aaplTab).toHaveFocus()
    expect(onSelectSymbol).toHaveBeenLastCalledWith('AAPL')

    fireEvent.keyDown(aaplTab, { key: 'End' })
    expect(msftTab).toHaveFocus()
    expect(onSelectSymbol).toHaveBeenLastCalledWith('MSFT')

    fireEvent.keyDown(msftTab, { key: 'ArrowLeft' })
    expect(aaplTab).toHaveFocus()
    expect(onSelectSymbol).toHaveBeenLastCalledWith('AAPL')

    fireEvent.keyDown(aaplTab, { key: 'Home' })
    expect(googlTab).toHaveFocus()
    expect(onSelectSymbol).toHaveBeenLastCalledWith('GOOGL')

    // Updating activeSymbol updates roving tabIndex and panel aria-labelledby
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    rerender(
      <QueryClientProvider client={client}>
        <BacktestPriceChart
          runId="run-kbd"
          symbols={['GOOGL', 'AAPL', 'MSFT']}
          activeSymbol="MSFT"
          onSelectSymbol={onSelectSymbol}
          hasSnapshot={false}
          trades={[]}
          selectedFocus={null}
          showSignalMarkers={false}
          onToggleSignalMarkers={vi.fn()}
        />
      </QueryClientProvider>,
    )

    expect(screen.getByRole('tab', { name: 'MSFT' })).toHaveAttribute(
      'tabindex',
      '0',
    )
    expect(screen.getByRole('tab', { name: 'GOOGL' })).toHaveAttribute(
      'tabindex',
      '-1',
    )
    expect(screen.getByRole('tabpanel')).toHaveAttribute(
      'aria-labelledby',
      screen.getByRole('tab', { name: 'MSFT' }).id,
    )
  })
})
