import { describe, expect, it, vi } from 'vitest'
import {
  formatShanghaiChartTick,
  formatShanghaiDateTime,
  formatShanghaiDateTimeInput,
  formatTradingDate,
  formatUtcTimeShort,
  parseShanghaiDateTimeInput,
  parseUtcDate,
  shanghaiDateOffset,
} from './time'

describe('UTC+8 time formatting', () => {
  it('treats timezone-less backend timestamps as UTC and displays Asia/Shanghai', () => {
    expect(formatShanghaiDateTime('2026-07-10T19:01:10')).toContain(
      '2026/07/11 03:01:10',
    )
  })

  it('uses UTC+8 for chart ticks and timestamp parsing', () => {
    const epoch = Math.floor(
      parseUtcDate('2026-07-10T13:30:00Z').getTime() / 1000,
    )
    expect(formatShanghaiChartTick(epoch)).toContain('21:30')
  })

  it('builds date presets from the Shanghai calendar day', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-07-10T17:00:00Z'))
    expect(shanghaiDateOffset(0)).toBe('2026-07-11')
    expect(shanghaiDateOffset(-1)).toBe('2026-07-10')
    vi.useRealTimers()
  })

  it('labels daily bars by their New York trading date', () => {
    const epoch = Math.floor(
      parseUtcDate('2026-11-20T05:00:00Z').getTime() / 1000,
    )
    expect(formatTradingDate(epoch)).toBe('2026/11/20')
    expect(formatTradingDate(epoch, false)).toBe('11/20')
  })

  it('converts Asia/Shanghai datetime-local inputs to exact UTC ISO timestamps and reloads consistently', () => {
    const utcIso = parseShanghaiDateTimeInput('2026-12-25T09:30')
    expect(utcIso).toBe('2026-12-25T01:30:00.000Z')
    expect(formatShanghaiDateTimeInput(utcIso)).toBe('2026-12-25T09:30')
    expect(formatUtcTimeShort(utcIso)).toBe('01:30')
  })

  it('handles invalid or partial datetime inputs safely without throwing RangeError', () => {
    expect(() => formatShanghaiDateTimeInput('not-a-date')).not.toThrow()
    expect(formatShanghaiDateTimeInput('not-a-date')).toBe('')
    expect(formatShanghaiDateTimeInput(null)).toBe('')
    expect(formatShanghaiDateTimeInput('')).toBe('')

    expect(() => parseShanghaiDateTimeInput('not-a-date')).not.toThrow()
    expect(parseShanghaiDateTimeInput('not-a-date')).toBeNull()
    expect(parseShanghaiDateTimeInput('2026-12-')).toBeNull()
    expect(parseShanghaiDateTimeInput('2026-02-30T09:30')).toBeNull()
    expect(parseShanghaiDateTimeInput('')).toBeNull()
    expect(formatUtcTimeShort('not-a-date')).toBe('')
  })
})
