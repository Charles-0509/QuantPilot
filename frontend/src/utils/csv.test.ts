import { describe, expect, it } from 'vitest'
import { buildCsv, sanitizeCsvCell } from './csv'

describe('csv utilities', () => {
  it('neutralizes spreadsheet formula prefixes =, +, -, @', () => {
    expect(sanitizeCsvCell('=SUM(A1:A2)')).toBe("'=SUM(A1:A2)")
    expect(sanitizeCsvCell('+cmd|"/C calc"!A0')).toBe('"\'+cmd|""/C calc""!A0"')
    expect(sanitizeCsvCell('-12.34')).toBe("'-12.34")
    expect(sanitizeCsvCell('@HYPERLINK("http://evil")')).toBe(
      '"\'@HYPERLINK(""http://evil"")"',
    )
    expect(sanitizeCsvCell(' =1+1')).toBe("' =1+1")
  })

  it('quotes commas, quotes, and newlines safely while preserving normal values', () => {
    expect(sanitizeCsvCell('SPY')).toBe('SPY')
    expect(sanitizeCsvCell(null)).toBe('')
    expect(sanitizeCsvCell(undefined)).toBe('')
    expect(sanitizeCsvCell('AAPL, MSFT')).toBe('"AAPL, MSFT"')
    expect(sanitizeCsvCell('line1\nline2')).toBe('"line1\nline2"')
  })

  it('builds UTF-8 BOM CSV with headers and rows', () => {
    const csv = buildCsv(
      ['代码', '盈亏', '原因'],
      [
        ['SPY', 125.5, '突破'],
        ['QQQ', -42, '=EXEC()'],
      ],
    )
    expect(csv.startsWith('\uFEFF')).toBe(true)
    expect(csv.slice(1).split('\r\n')).toEqual([
      '代码,盈亏,原因',
      'SPY,125.5,突破',
      "QQQ,'-42,'=EXEC()",
    ])
  })
})
