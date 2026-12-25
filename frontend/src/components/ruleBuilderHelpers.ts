import type { Condition, Operand } from '../types'
import { getIndicatorOutputLabel, getIndicatorSpec } from './indicatorCatalog'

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
  const code = operand.indicator || 'SMA'
  const spec = getIndicatorSpec(code)
  const displayName = spec?.label || code
  const params = operand.params || {}
  const numParams = spec
    ? spec.params
        .filter((param) => param.type === 'number')
        .map((param) => {
          const val = params[param.key]
          return String(typeof val === 'number' ? val : param.defaultValue)
        })
    : Object.entries(params)
        .filter(([, val]) => typeof val === 'number')
        .map(([, val]) => String(val))
  const paramText = numParams.length > 0 ? `(${numParams.join(', ')})` : ''
  const outputLabel = getIndicatorOutputLabel(code, operand.field)
  const boolSummaries = spec
    ? spec.params
        .filter((param) => param.type === 'boolean')
        .map((param) => {
          const val = params[param.key]
          const enabled = typeof val === 'boolean' ? val : param.defaultValue
          return enabled
            ? param.trueSummary || param.label
            : param.falseSummary || ''
        })
        .filter(Boolean)
    : []
  const boolText =
    boolSummaries.length > 0 ? `（${boolSummaries.join('、')}）` : ''
  return `${displayName}${paramText}${outputLabel ? ` ${outputLabel}` : ''}${boolText}`
}

export function formatConditionLabel(
  condition: Pick<Condition, 'left' | 'operator' | 'right'>,
): string {
  return `${formatOperand(condition.left)} ${operatorLabel(condition.operator)} ${formatOperand(condition.right)}`
}
