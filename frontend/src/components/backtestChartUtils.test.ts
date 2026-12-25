import { describe, expect, it } from 'vitest'
import type { BacktestDecision } from '../types'
import {
  buildChartMarkers,
  computeFocusRange,
  findNearestBarIndex,
  formatFocusSummary,
  isOptionSymbol,
  normalizeBars,
} from './backtestChartUtils'
import type { Bar } from './market/indicators'

function makeBars(count = 20): Bar[] {
  return Array.from({ length: count }, (_, i) => {
    const day = String(i + 1).padStart(2, '0')
    return {
      timestamp: `2025-03-${day}T00:00:00Z`,
      open: 100 + i,
      high: 102 + i,
      low: 99 + i,
      close: 101 + i,
      volume: 10000 + i * 100,
    }
  })
}

describe('backtestChartUtils', () => {
  it('sorts and deduplicates bars by unix timestamp', () => {
    const bars = normalizeBars([
      {
        timestamp: '2025-03-03T00:00:00Z',
        open: 3,
        high: 4,
        low: 2,
        close: 3.5,
        volume: 300,
      },
      {
        timestamp: '2025-03-01T00:00:00Z',
        open: 1,
        high: 2,
        low: 1,
        close: 1.5,
        volume: 100,
      },
      {
        timestamp: '2025-03-01T00:00:00Z',
        open: 1.1,
        high: 2.1,
        low: 1.0,
        close: 1.8,
        volume: 150,
      },
    ])
    expect(bars).toHaveLength(2)
    expect(bars[0].close).toBe(1.8)
    expect(Number(bars[0].unix)).toBeLessThan(Number(bars[1].unix))
  })

  it('finds exact and nearest bar index', () => {
    const times = [100, 200, 300, 400]
    expect(findNearestBarIndex(times, 200)).toBe(1)
    expect(findNearestBarIndex(times, 240)).toBe(1)
    expect(findNearestBarIndex(times, 260)).toBe(2)
    expect(findNearestBarIndex(times, 50)).toBe(0)
    expect(findNearestBarIndex(times, 999)).toBe(3)
  })

  it('builds distinct sorted markers for long, short, stop/take exits, and optional rejected signals', () => {
    const bars = normalizeBars(makeBars(20))
    const trades: Array<Record<string, string | number>> = [
      {
        symbol: 'GOOGL',
        entry_time: '2025-03-04T00:00:00Z',
        exit_time: '2025-03-09T00:00:00Z',
        entry_price: 174.2,
        exit_price: 186.5,
        pnl: 1230,
        reason: '止盈',
      },
      {
        symbol: 'GOOGL',
        side: 'short',
        entry_time: '2025-03-11T00:00:00Z',
        exit_time: '2025-03-15T00:00:00Z',
        entry_price: 190.0,
        exit_price: 194.5,
        pnl: -450,
        reason: '止损',
      },
      {
        symbol: 'AAPL',
        entry_time: '2025-03-05T00:00:00Z',
        exit_time: '2025-03-07T00:00:00Z',
        entry_price: 210.0,
        exit_price: 215.0,
        pnl: 500,
        reason: '规则离场',
      },
    ]
    const decisions: BacktestDecision[] = [
      {
        symbol: 'GOOGL',
        signal_time: '2025-03-02T00:00:00Z',
        action: 'buy',
        status: 'rejected',
        reason: '超过单标的仓位上限',
      },
      {
        symbol: 'GOOGL',
        signal_time: '2025-03-04T00:00:00Z',
        action: 'buy',
        status: 'filled',
      },
      {
        symbol: 'GOOGL',
        signal_time: '2025-03-17T00:00:00Z',
        action: 'buy',
        status: 'expired',
      },
    ]

    const withoutRejected = buildChartMarkers(
      bars,
      trades,
      decisions,
      'GOOGL',
      false,
    )
    expect(withoutRejected).toHaveLength(4)
    expect(withoutRejected[0]).toMatchObject({
      position: 'belowBar',
      shape: 'arrowUp',
      color: '#10b981',
      text: '买入 174.20',
    })
    expect(withoutRejected[1]).toMatchObject({
      position: 'aboveBar',
      shape: 'arrowDown',
      color: '#00e5ff',
      text: '止盈 186.50',
    })
    expect(withoutRejected[2]).toMatchObject({
      position: 'aboveBar',
      shape: 'arrowDown',
      color: '#f59e0b',
      text: '开空 190.00',
    })
    expect(withoutRejected[3]).toMatchObject({
      position: 'belowBar',
      shape: 'arrowUp',
      color: '#f43f5e',
      text: '止损 194.50',
    })

    const withRejected = buildChartMarkers(
      bars,
      trades,
      decisions,
      'GOOGL',
      true,
    )
    expect(withRejected).toHaveLength(6)
    expect(withRejected[0]).toMatchObject({
      shape: 'circle',
      color: '#f43f5e',
      text: '风控拒绝',
    })
    expect(withRejected[5]).toMatchObject({
      shape: 'circle',
      color: '#f59e0b',
      text: '限价单到期',
    })

    // Verify strictly non-decreasing timestamps for lightweight-charts
    for (let i = 1; i < withRejected.length; i += 1) {
      expect(Number(withRejected[i].time)).toBeGreaterThanOrEqual(
        Number(withRejected[i - 1].time),
      )
    }
  })

  it('computes centered logical range for trade windows and decision timestamps', () => {
    const bars = normalizeBars(makeBars(50))
    const times = bars.map((b) => Number(b.unix))

    const tradeRange = computeFocusRange(times, {
      kind: 'trade',
      id: 't1',
      symbol: 'GOOGL',
      entryTime: bars[20].timestamp,
      exitTime: bars[25].timestamp,
      entryPrice: 120,
      exitPrice: 125,
    })
    expect(tradeRange).not.toBeNull()
    expect(tradeRange!.from).toBeLessThan(20)
    expect(tradeRange!.to).toBeGreaterThan(25)

    const decisionRange = computeFocusRange(times, {
      kind: 'decision',
      id: 'd1',
      symbol: 'GOOGL',
      signalTime: bars[30].timestamp,
      action: 'buy',
      status: 'rejected',
    })
    expect(decisionRange).not.toBeNull()
    expect(decisionRange!.from).toBeLessThan(30)
    expect(decisionRange!.to).toBeGreaterThan(30)
  })

  it('formats focus pill summary and detects OCC option symbols', () => {
    const text = formatFocusSummary({
      kind: 'trade',
      id: 't1',
      symbol: 'GOOGL',
      entryTime: '2025-03-04T00:00:00Z',
      exitTime: '2025-03-09T00:00:00Z',
      entryPrice: 174.2,
      exitPrice: 186.5,
      pnl: 1230,
      reason: '止盈',
    })
    expect(text).toContain('GOOGL')
    expect(text).toContain('买入')
    expect(text).toContain('止盈')

    const decisionText = formatFocusSummary({
      kind: 'decision',
      id: 'd1',
      symbol: 'GOOGL',
      signalTime: '2025-03-04T00:00:00Z',
      signalPrice: 174.2,
      action: 'short',
      status: 'rejected',
    })
    expect(decisionText).toContain('GOOGL')
    expect(decisionText).toContain('卖出开空')
    expect(decisionText).toContain('风控拒绝')

    const cancelledDecisionText = formatFocusSummary({
      kind: 'decision',
      id: 'd2',
      symbol: 'GOOGL',
      signalTime: '2025-03-05T00:00:00Z',
      action: 'cover',
      status: 'cancelled',
    })
    expect(cancelledDecisionText).toContain('买入平空')
    expect(cancelledDecisionText).toContain('已撤单')

    const emptyStatusMarkers = buildChartMarkers(
      normalizeBars(makeBars(5)),
      [],
      [
        {
          symbol: 'GOOGL',
          signal_time: '2025-03-02T00:00:00Z',
          action: 'buy',
          status: '' as BacktestDecision['status'],
        },
      ],
      'GOOGL',
      true,
    )
    expect(emptyStatusMarkers).toHaveLength(1)
    expect(emptyStatusMarkers[0]).toMatchObject({
      shape: 'circle',
      color: '#f59e0b',
      text: '未成交',
    })

    expect(isOptionSymbol('GOOGL250321C00180000')).toBe(true)
    expect(isOptionSymbol('GOOGL')).toBe(false)
  })
})
