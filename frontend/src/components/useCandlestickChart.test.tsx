import { act, cleanup, render, screen } from '@testing-library/react'
import type { IChartApi, Time, UTCTimestamp } from 'lightweight-charts'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  useCandlestickChart,
  type CandlestickBar,
  type UseCandlestickChartOptions,
} from './useCandlestickChart'

type CrosshairHandler = (param: { time?: Time }) => void

const mocks = vi.hoisted(() => {
  const CandlestickSeries = { type: 'Candlestick' }
  const HistogramSeries = { type: 'Histogram' }
  const setDataCandles = vi.fn()
  const setDataVolume = vi.fn()
  const addSeries = vi.fn((definition: unknown) => {
    if (definition === CandlestickSeries) return { setData: setDataCandles }
    if (definition === HistogramSeries) return { setData: setDataVolume }
    return { setData: vi.fn() }
  })
  const volumeScaleApplyOptions = vi.fn()
  const priceScale = vi.fn(() => ({ applyOptions: volumeScaleApplyOptions }))
  const applyOptions = vi.fn()
  const remove = vi.fn()
  let crosshairHandler: CrosshairHandler | null = null
  const subscribeCrosshairMove = vi.fn((cb: CrosshairHandler) => {
    crosshairHandler = cb
  })
  const chartInstance = {
    addSeries,
    priceScale,
    subscribeCrosshairMove,
    applyOptions,
    remove,
  }
  const createChart = vi.fn(() => chartInstance)

  return {
    CandlestickSeries,
    HistogramSeries,
    setDataCandles,
    setDataVolume,
    addSeries,
    volumeScaleApplyOptions,
    priceScale,
    applyOptions,
    remove,
    subscribeCrosshairMove,
    chartInstance,
    createChart,
    getCrosshairHandler: () => crosshairHandler,
    resetCrosshairHandler: () => {
      crosshairHandler = null
    },
  }
})

vi.mock('lightweight-charts', () => ({
  CandlestickSeries: mocks.CandlestickSeries,
  HistogramSeries: mocks.HistogramSeries,
  ColorType: { Solid: 'solid' },
  CrosshairMode: { Normal: 0 },
  createChart: mocks.createChart,
}))

const SAMPLE_BARS: CandlestickBar[] = [
  {
    time: 1740960000 as UTCTimestamp, // 2025-03-03T00:00:00Z
    open: 100,
    high: 105,
    low: 99,
    close: 104,
    volume: 12000,
  },
  {
    time: 1741046400 as UTCTimestamp, // 2025-03-04T00:00:00Z
    open: 104,
    high: 106,
    low: 101,
    close: 102,
    volume: 18500,
  },
]

function Harness(props: UseCandlestickChartOptions) {
  const { containerRef, hoverIndex } = useCandlestickChart(props)
  return (
    <div>
      <div ref={containerRef} data-testid="chart-container" />
      <span data-testid="hover-index">
        {hoverIndex === null ? 'none' : String(hoverIndex)}
      </span>
    </div>
  )
}

function baseOptions(
  overrides: Partial<UseCandlestickChartOptions> = {},
): UseCandlestickChartOptions {
  return {
    bars: SAMPLE_BARS,
    daily: false,
    upColor: '#10b981',
    downColor: '#f43f5e',
    volumeUpColor: 'rgba(16, 185, 129, 0.35)',
    volumeDownColor: 'rgba(244, 63, 94, 0.35)',
    textColor: '#849396',
    vertGridColor: 'rgba(148, 163, 184, 0.06)',
    horzGridColor: 'rgba(148, 163, 184, 0.08)',
    borderColor: 'rgba(119, 150, 190, 0.2)',
    rightPriceScaleMargins: { top: 0.08, bottom: 0.24 },
    ...overrides,
  }
}

describe('useCandlestickChart', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.resetCrosshairHandler()
  })

  afterEach(() => {
    cleanup()
  })

  it('respects ready flag, invokes setup/cleanup callbacks, and cleans up on unmount', () => {
    const onChartCreated = vi.fn()
    const onChartCleanup = vi.fn()

    const { rerender, unmount } = render(
      <Harness
        {...baseOptions({
          ready: false,
          onChartCreated,
          onChartCleanup,
        })}
      />,
    )

    expect(mocks.createChart).not.toHaveBeenCalled()
    expect(onChartCreated).not.toHaveBeenCalled()

    rerender(
      <Harness
        {...baseOptions({
          ready: true,
          onChartCreated,
          onChartCleanup,
        })}
      />,
    )

    expect(mocks.createChart).toHaveBeenCalledTimes(1)
    expect(onChartCreated).toHaveBeenCalledTimes(1)
    expect(onChartCreated).toHaveBeenCalledWith(
      mocks.chartInstance as unknown as IChartApi,
    )
    expect(mocks.volumeScaleApplyOptions).toHaveBeenCalledWith({
      scaleMargins: { top: 0.8, bottom: 0 },
    })

    // Toggling ready back to false tears down the chart
    rerender(
      <Harness
        {...baseOptions({
          ready: false,
          onChartCreated,
          onChartCleanup,
        })}
      />,
    )

    expect(onChartCleanup).toHaveBeenCalledTimes(1)
    expect(mocks.remove).toHaveBeenCalledTimes(1)

    // Re-mounting ready and then unmounting tears down cleanly
    rerender(
      <Harness
        {...baseOptions({
          ready: true,
          onChartCreated,
          onChartCleanup,
        })}
      />,
    )
    expect(mocks.createChart).toHaveBeenCalledTimes(2)

    unmount()
    expect(onChartCleanup).toHaveBeenCalledTimes(2)
    expect(mocks.remove).toHaveBeenCalledTimes(2)
  })

  it('configures chart styling, OHLCV series data, and initialTimeVisible', () => {
    render(
      <Harness
        {...baseOptions({
          daily: true,
          initialTimeVisible: true,
          upColor: '#26c6a2',
          downColor: '#f2566f',
          volumeUpColor: '#26c6a266',
          volumeDownColor: '#f2566f66',
          textColor: '#8a9ab0',
          rightPriceScaleMargins: { top: 0.08, bottom: 0.24 },
        })}
      />,
    )

    const [, chartOptions] = mocks.createChart.mock.calls[0] as unknown as [
      HTMLElement,
      {
        layout: { textColor: string }
        rightPriceScale: { scaleMargins: { top: number; bottom: number } }
        timeScale: { timeVisible: boolean }
      },
    ]
    expect(chartOptions.layout.textColor).toBe('#8a9ab0')
    expect(chartOptions.rightPriceScale.scaleMargins).toEqual({
      top: 0.08,
      bottom: 0.24,
    })
    expect(chartOptions.timeScale.timeVisible).toBe(true)

    expect(mocks.addSeries).toHaveBeenCalledWith(mocks.CandlestickSeries, {
      upColor: '#26c6a2',
      downColor: '#f2566f',
      borderVisible: false,
      wickUpColor: '#26c6a2',
      wickDownColor: '#f2566f',
    })

    expect(mocks.setDataCandles).toHaveBeenCalledWith([
      { time: 1740960000, open: 100, high: 105, low: 99, close: 104 },
      { time: 1741046400, open: 104, high: 106, low: 101, close: 102 },
    ])
    expect(mocks.setDataVolume).toHaveBeenCalledWith([
      { time: 1740960000, value: 12000, color: '#26c6a266' },
      { time: 1741046400, value: 18500, color: '#f2566f66' },
    ])
  })

  it('tracks crosshair hover index and resets when time is absent or unmatched', () => {
    render(<Harness {...baseOptions()} />)

    expect(screen.getByTestId('hover-index')).toHaveTextContent('none')
    const handler = mocks.getCrosshairHandler()
    expect(handler).toBeTypeOf('function')

    act(() => {
      handler?.({ time: SAMPLE_BARS[1].time })
    })
    expect(screen.getByTestId('hover-index')).toHaveTextContent('1')

    act(() => {
      handler?.({ time: 9999999 as UTCTimestamp })
    })
    expect(screen.getByTestId('hover-index')).toHaveTextContent('none')

    act(() => {
      handler?.({ time: SAMPLE_BARS[0].time })
    })
    expect(screen.getByTestId('hover-index')).toHaveTextContent('0')

    act(() => {
      handler?.({})
    })
    expect(screen.getByTestId('hover-index')).toHaveTextContent('none')
  })

  it('synchronizes timeVisible and axis formatters when daily toggles', () => {
    const { rerender } = render(<Harness {...baseOptions({ daily: true })} />)

    const [, chartOptions] = mocks.createChart.mock.calls[0] as unknown as [
      HTMLElement,
      {
        timeScale: {
          timeVisible: boolean
          tickMarkFormatter: (time: Time, type: number) => string
        }
        localization: {
          timeFormatter: (time: Time) => string
        }
      },
    ]

    expect(chartOptions.timeScale.timeVisible).toBe(false)
    expect(mocks.applyOptions).toHaveBeenLastCalledWith({
      timeScale: { timeVisible: false },
    })

    // Daily formatting uses US trading date
    const nyMidnightUtc = Math.floor(
      Date.UTC(2025, 2, 3, 5, 0, 0) / 1000,
    ) as UTCTimestamp
    expect(chartOptions.timeScale.tickMarkFormatter(nyMidnightUtc, 0)).toBe(
      '2025',
    )
    expect(chartOptions.timeScale.tickMarkFormatter(nyMidnightUtc, 2)).toBe(
      '03/03',
    )
    expect(chartOptions.localization.timeFormatter(nyMidnightUtc)).toBe(
      '2025/03/03',
    )

    // Switching to intraday updates timeVisible and switches to Shanghai time
    rerender(<Harness {...baseOptions({ daily: false })} />)
    expect(mocks.applyOptions).toHaveBeenLastCalledWith({
      timeScale: { timeVisible: true },
    })
    expect(
      chartOptions.timeScale.tickMarkFormatter(nyMidnightUtc, 2),
    ).toContain('13:00')
    expect(chartOptions.localization.timeFormatter(nyMidnightUtc)).toContain(
      '13:00:00',
    )
  })
})
