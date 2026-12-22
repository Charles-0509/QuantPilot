import type { Condition, Operand } from '../types'

export function operatorLabel(value: string) {
  return (
    (
      {
        '>': '大于',
        '>=': '大于等于',
        '<': '小于',
        '<=': '小于等于',
        '==': '等于',
        crosses_above: '上穿',
        crosses_below: '下穿',
      } as Record<string, string>
    )[value] || value
  )
}

export function formatOperand(operand: Operand): string {
  if (operand.kind === 'price') {
    const fieldMap: Record<string, string> = {
      open: '开盘价',
      high: '最高价',
      low: '最低价',
      close: '收盘价',
      volume: '成交量',
    }
    return fieldMap[operand.field || 'close'] || operand.field || '收盘价'
  }
  if (operand.kind === 'number') {
    return String(operand.value ?? 0)
  }
  const name = operand.indicator || 'SMA'
  const numParams = Object.entries(operand.params || {})
    .filter(([, val]) => typeof val === 'number')
    .map(([, val]) => String(val))
  const paramText = numParams.length > 0 ? `(${numParams.join(', ')})` : ''
  const outputMap: Record<string, string> = {
    macd: 'MACD线',
    signal: '信号线',
    histogram: '柱状图',
    upper: '上轨',
    middle: '中轨',
    lower: '下轨',
  }
  const outputLabel =
    operand.field && operand.field !== 'value' ? outputMap[operand.field] : ''
  return `${name}${paramText}${outputLabel ? ` ${outputLabel}` : ''}`
}

export function formatConditionLabel(
  condition: Pick<Condition, 'left' | 'operator' | 'right'>,
): string {
  return `${formatOperand(condition.left)} ${operatorLabel(condition.operator)} ${formatOperand(condition.right)}`
}
