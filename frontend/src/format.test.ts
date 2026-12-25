import { describe, expect, it } from 'vitest'
import { formatCompactVolume } from './format'

describe('formatCompactVolume', () => {
  it('returns an em dash for null or undefined inputs', () => {
    expect(formatCompactVolume(null)).toBe('—')
    expect(formatCompactVolume(undefined)).toBe('—')
  })

  it('formats values below 1,000 as rounded integers', () => {
    expect(formatCompactVolume(0)).toBe('0')
    expect(formatCompactVolume(42)).toBe('42')
    expect(formatCompactVolume(999)).toBe('999')
  })

  it('formats thousands at and above the 1e3 boundary with one decimal', () => {
    expect(formatCompactVolume(1_000)).toBe('1.0K')
    expect(formatCompactVolume(1_550)).toBe('1.6K')
    expect(formatCompactVolume(999_999)).toBe('1000.0K')
  })

  it('formats millions at and above the 1e6 boundary with two decimals', () => {
    expect(formatCompactVolume(1_000_000)).toBe('1.00M')
    expect(formatCompactVolume(2_345_000)).toBe('2.35M')
    expect(formatCompactVolume(999_999_999)).toBe('1000.00M')
  })

  it('formats billions at and above the 1e9 boundary with two decimals', () => {
    expect(formatCompactVolume(1_000_000_000)).toBe('1.00B')
    expect(formatCompactVolume(1_234_567_890)).toBe('1.23B')
  })
})
