import { cleanup, render } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import EquityChart from './EquityChart'
import * as timeModule from '../time'

vi.mock('recharts', () => ({
  Area: () => null,
  AreaChart: ({ children }: { children?: React.ReactNode }) => (
    <div>{children}</div>
  ),
  CartesianGrid: () => null,
  ResponsiveContainer: ({ children }: { children?: React.ReactNode }) => (
    <div>{children}</div>
  ),
  Tooltip: () => null,
  XAxis: () => null,
  YAxis: () => null,
}))

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

describe('EquityChart memoization', () => {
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
})
