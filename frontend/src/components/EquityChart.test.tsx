import { act, cleanup, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import EquityChart from './EquityChart'
import * as timeModule from '../time'

type CrosshairHandler = (param: {
  time?: number
  point?: { x: number; y: number }
}) => void

const chartMocks = vi.hoisted(() => {
  const AreaSeries = { type: 'Area' }
  const LineSeries = { type: 'Line' }
  const setDataEquity = vi.fn()
  const setDataBenchmark = vi.fn()
  const applyBenchmarkOptions = vi.fn()
  const fitContent = vi.fn()
  const remove = vi.fn()
  const createChart = vi.fn()
  let crosshairHandler: CrosshairHandler | null = null
  const subscribeCrosshairMove = vi.fn((handler: CrosshairHandler) => {
    crosshairHandler = handler
  })
  return {
    AreaSeries,
    LineSeries,
    setDataEquity,
    setDataBenchmark,
    applyBenchmarkOptions,
    fitContent,
    remove,
    createChart,
    subscribeCrosshairMove,
    getCrosshairHandler: () => crosshairHandler,
    resetCrosshairHandler: () => {
      crosshairHandler = null
    },
  }
})

vi.mock('lightweight-charts', () => ({
  AreaSeries: chartMocks.AreaSeries,
  LineSeries: chartMocks.LineSeries,
  ColorType: { Solid: 'solid' },
  CrosshairMode: { Normal: 0 },
  LineStyle: { Dashed: 2 },
  createChart: chartMocks.createChart.mockImplementation(() => ({
    addSeries: (definition: unknown) => {
      if (definition === chartMocks.AreaSeries) {
        return {
          setData: chartMocks.setDataEquity,
        }
      }
      return {
        setData: chartMocks.setDataBenchmark,
        applyOptions: chartMocks.applyBenchmarkOptions,
      }
    },
    timeScale: () => ({
      fitContent: chartMocks.fitContent,
    }),
    subscribeCrosshairMove: chartMocks.subscribeCrosshairMove,
    remove: chartMocks.remove,
  })),
}))

beforeEach(() => {
  vi.clearAllMocks()
  chartMocks.resetCrosshairHandler()
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

describe('EquityChart', () => {
  it('skips recomputing chart data when re-rendered with the same equity reference and omitted benchmark', () => {
    const formatSpy = vi.spyOn(timeModule, 'formatShanghaiDate')
    const equity = [
      { timestamp: '2026-03-02', equity: 100000 },
      { timestamp: '2026-03-03', equity: 101250 },
      { timestamp: '2026-03-04', equity: 99800 },
    ]

    const { rerender } = render(<EquityChart equity={equity} />)
    expect(formatSpy).toHaveBeenCalledTimes(equity.length)

    // Re-render with the exact same equity array reference and omitted benchmark
    rerender(<EquityChart equity={equity} />)
    expect(formatSpy).toHaveBeenCalledTimes(equity.length)

    // Re-render with a new equity array reference triggers recomputation
    rerender(<EquityChart equity={[...equity]} />)
    expect(formatSpy).toHaveBeenCalledTimes(equity.length * 2)
  })

  it('normalizes, sorts, and deduplicates timestamps before calling setData', () => {
    const equity = [
      { timestamp: '2026-03-04', equity: 99800 },
      { timestamp: '2026-03-02', equity: 100000 },
      { timestamp: '2026-03-03', equity: 101000 },
      { timestamp: '2026-03-03', equity: 101250 },
    ]

    render(<EquityChart equity={equity} />)

    const t1 = Math.floor(
      timeModule.parseUtcDate('2026-03-02').getTime() / 1000,
    )
    const t2 = Math.floor(
      timeModule.parseUtcDate('2026-03-03').getTime() / 1000,
    )
    const t3 = Math.floor(
      timeModule.parseUtcDate('2026-03-04').getTime() / 1000,
    )

    expect(chartMocks.setDataEquity).toHaveBeenCalledWith([
      { time: t1, value: 100000 },
      { time: t2, value: 101250 },
      { time: t3, value: 99800 },
    ])
    expect(chartMocks.applyBenchmarkOptions).toHaveBeenCalledWith({
      visible: false,
    })
    expect(chartMocks.setDataBenchmark).toHaveBeenCalledWith([])
    expect(chartMocks.fitContent).toHaveBeenCalledTimes(1)
  })

  it('updates benchmark series and displays hover tooltip with equity and benchmark readouts', () => {
    const equity = [
      { timestamp: '2026-03-02', equity: 100000 },
      { timestamp: '2026-03-03', equity: 102500.5 },
    ]
    const benchmark = [
      { timestamp: '2026-03-02', equity: 100000 },
      { timestamp: '2026-03-03', equity: 100800.25 },
    ]

    render(
      <EquityChart
        equity={equity}
        benchmark={benchmark}
        benchmarkLabel="SPY"
      />,
    )

    expect(chartMocks.applyBenchmarkOptions).toHaveBeenCalledWith({
      visible: true,
    })
    expect(chartMocks.setDataBenchmark).toHaveBeenCalledWith([
      {
        time: Math.floor(
          timeModule.parseUtcDate('2026-03-02').getTime() / 1000,
        ),
        value: 100000,
      },
      {
        time: Math.floor(
          timeModule.parseUtcDate('2026-03-03').getTime() / 1000,
        ),
        value: 100800.25,
      },
    ])

    const handler = chartMocks.getCrosshairHandler()
    expect(handler).toBeTruthy()

    const hoverTime = Math.floor(
      timeModule.parseUtcDate('2026-03-03').getTime() / 1000,
    )
    act(() => {
      handler?.({ time: hoverTime, point: { x: 120, y: 80 } })
    })

    const tooltip = screen.getByTestId('equity-chart-tooltip')
    expect(tooltip).toHaveTextContent('2026/03/03')
    expect(tooltip).toHaveTextContent('策略净值')
    expect(tooltip).toHaveTextContent('102,500.50')
    expect(tooltip).toHaveTextContent('SPY 基准')
    expect(tooltip).toHaveTextContent('100,800.25')

    act(() => {
      handler?.({ time: undefined })
    })
    expect(screen.queryByTestId('equity-chart-tooltip')).not.toBeInTheDocument()
  })

  it('handles empty and single-point arrays without runtime errors and cleans up on unmount', () => {
    const { rerender, unmount } = render(<EquityChart equity={[]} />)
    expect(chartMocks.setDataEquity).toHaveBeenLastCalledWith([])
    expect(chartMocks.fitContent).not.toHaveBeenCalled()

    rerender(
      <EquityChart equity={[{ timestamp: '2026-03-02', equity: 100000 }]} />,
    )
    expect(chartMocks.setDataEquity).toHaveBeenLastCalledWith([
      {
        time: Math.floor(
          timeModule.parseUtcDate('2026-03-02').getTime() / 1000,
        ),
        value: 100000,
      },
    ])
    expect(chartMocks.fitContent).toHaveBeenCalledTimes(1)

    unmount()
    expect(chartMocks.remove).toHaveBeenCalledTimes(1)
  })
})
