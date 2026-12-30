import { cleanup, render } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import * as timeModule from '../../time'
import MarketChart from './MarketChart'
import type { Bar } from './indicators'

const seriesMocks = vi.hoisted(() => {
  const CandlestickSeries = { type: 'Candlestick' }
  const HistogramSeries = { type: 'Histogram' }
  const LineSeries = { type: 'Line' }
  const candles = { setData: vi.fn(), applyOptions: vi.fn() }
  const volume = { setData: vi.fn(), applyOptions: vi.fn() }
  const ma: Array<{
    setData: ReturnType<typeof vi.fn>
    applyOptions: ReturnType<typeof vi.fn>
  }> = []
  const setVisibleLogicalRange = vi.fn()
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
      timeScale: vi.fn(() => ({ setVisibleLogicalRange })),
      subscribeCrosshairMove: vi.fn(),
      applyOptions: vi.fn(),
      remove: vi.fn(),
    }
  })
  return {
    CandlestickSeries,
    HistogramSeries,
    LineSeries,
    candles,
    volume,
    ma,
    setVisibleLogicalRange,
    createChart,
  }
})

vi.mock('lightweight-charts', () => ({
  CandlestickSeries: seriesMocks.CandlestickSeries,
  HistogramSeries: seriesMocks.HistogramSeries,
  LineSeries: seriesMocks.LineSeries,
  createChart: seriesMocks.createChart,
  ColorType: { Solid: 'solid' },
  CrosshairMode: { Normal: 0 },
}))

function buildBars(count: number): Bar[] {
  const startMs = Date.UTC(2026, 10, 1, 14, 30, 0)
  return Array.from({ length: count }, (_, index) => {
    const close = 500 + (index % 10) * 0.5
    return {
      timestamp: new Date(startMs + index * 15 * 60 * 1000).toISOString(),
      open: close - 0.25,
      high: close + 0.5,
      low: close - 0.5,
      close,
      volume: 10_000 + index,
    }
  })
}

describe('MarketChart memoized pipeline', () => {
  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
    seriesMocks.candles.setData.mockClear()
    seriesMocks.volume.setData.mockClear()
    seriesMocks.ma.forEach((line) => line.setData.mockClear())
    seriesMocks.setVisibleLogicalRange.mockClear()
    seriesMocks.createChart.mockClear()
  })

  it('parses each bar timestamp exactly once for 600 bars and skips work when bars reference is unchanged', () => {
    const parseSpy = vi.spyOn(timeModule, 'parseUtcDate')
    const bars = buildBars(600)
    const visibleMa = { 20: true, 50: true, 100: true }

    const { rerender } = render(
      <MarketChart
        bars={bars}
        viewKey="SPY-15Min"
        visibleMa={visibleMa}
        daily={false}
      />,
    )

    expect(parseSpy).toHaveBeenCalledTimes(600)
    expect(seriesMocks.candles.setData).toHaveBeenCalledTimes(1)
    expect(seriesMocks.volume.setData).toHaveBeenCalledTimes(1)
    expect(seriesMocks.ma).toHaveLength(3)
    seriesMocks.ma.forEach((line) => {
      expect(line.setData).toHaveBeenCalledTimes(1)
    })

    // Re-render with the same bars reference (e.g. toggling MA visibility)
    rerender(
      <MarketChart
        bars={bars}
        viewKey="SPY-15Min"
        visibleMa={{ 20: false, 50: true, 100: true }}
        daily={false}
      />,
    )

    expect(parseSpy).toHaveBeenCalledTimes(600)
    expect(seriesMocks.candles.setData).toHaveBeenCalledTimes(1)
    expect(seriesMocks.volume.setData).toHaveBeenCalledTimes(1)
    seriesMocks.ma.forEach((line) => {
      expect(line.setData).toHaveBeenCalledTimes(1)
    })
  })
})
