export type IndicatorCode =
  | 'SMA'
  | 'EMA'
  | 'RSI'
  | 'MACD'
  | 'BOLLINGER'
  | 'ATR'
  | 'ROC'
  | 'HIGHEST'
  | 'LOWEST'
  | 'VOLUME_SMA'
  | 'DEVIATION'

export type IndicatorOutputSpec = {
  readonly value: string
  readonly label: string
}

export type IndicatorNumberParamSpec = {
  readonly key: string
  readonly label: string
  readonly type: 'number'
  readonly defaultValue: number
  readonly step?: string
  readonly min?: number
}

export type IndicatorBooleanParamSpec = {
  readonly key: string
  readonly label: string
  readonly type: 'boolean'
  readonly defaultValue: boolean
  readonly trueSummary?: string
  readonly falseSummary?: string
}

export type IndicatorParamSpec =
  IndicatorNumberParamSpec | IndicatorBooleanParamSpec

export type IndicatorSpec = {
  readonly code: IndicatorCode
  readonly label: string
  readonly description: string
  readonly defaultField: string
  readonly outputs: readonly IndicatorOutputSpec[]
  readonly params: readonly IndicatorParamSpec[]
}

export const INDICATOR_CATALOG: readonly IndicatorSpec[] = [
  {
    code: 'SMA',
    label: '简单均线',
    description: '过去N根K线收盘价的算术平均值',
    defaultField: 'value',
    outputs: [],
    params: [
      {
        key: 'period',
        label: '周期',
        type: 'number',
        defaultValue: 20,
        step: '1',
        min: 1,
      },
    ],
  },
  {
    code: 'EMA',
    label: '指数均线',
    description: '对近期收盘价赋予更高权重的指数移动平均线',
    defaultField: 'value',
    outputs: [],
    params: [
      {
        key: 'period',
        label: '周期',
        type: 'number',
        defaultValue: 20,
        step: '1',
        min: 1,
      },
    ],
  },
  {
    code: 'RSI',
    label: '相对强弱',
    description: '相对强弱指数（0–100），用于衡量超买与超卖',
    defaultField: 'value',
    outputs: [],
    params: [
      {
        key: 'period',
        label: '周期',
        type: 'number',
        defaultValue: 14,
        step: '1',
        min: 1,
      },
    ],
  },
  {
    code: 'MACD',
    label: 'MACD指标',
    description: '快慢指数均线差值与信号线，输出MACD线/信号线/柱状图',
    defaultField: 'macd',
    outputs: [
      { value: 'macd', label: 'MACD线' },
      { value: 'signal', label: '信号线' },
      { value: 'histogram', label: '柱状图' },
    ],
    params: [
      {
        key: 'fast',
        label: '快线',
        type: 'number',
        defaultValue: 12,
        step: '1',
        min: 1,
      },
      {
        key: 'slow',
        label: '慢线',
        type: 'number',
        defaultValue: 26,
        step: '1',
        min: 1,
      },
      {
        key: 'signal',
        label: '信号',
        type: 'number',
        defaultValue: 9,
        step: '1',
        min: 1,
      },
    ],
  },
  {
    code: 'BOLLINGER',
    label: '布林带',
    description: '布林带：按均线与标准差计算上/中/下轨',
    defaultField: 'middle',
    outputs: [
      { value: 'upper', label: '上轨' },
      { value: 'middle', label: '中轨' },
      { value: 'lower', label: '下轨' },
    ],
    params: [
      {
        key: 'period',
        label: '周期',
        type: 'number',
        defaultValue: 20,
        step: '1',
        min: 1,
      },
      {
        key: 'std',
        label: '标准差',
        type: 'number',
        defaultValue: 2,
        step: '0.1',
        min: 0.1,
      },
    ],
  },
  {
    code: 'ATR',
    label: '平均真实波幅',
    description: '平均真实波幅（价格单位），衡量市场波动幅度',
    defaultField: 'value',
    outputs: [],
    params: [
      {
        key: 'period',
        label: '周期',
        type: 'number',
        defaultValue: 14,
        step: '1',
        min: 1,
      },
    ],
  },
  {
    code: 'ROC',
    label: '变化率',
    description: '过去N根K线收盘价的变化率（百分比）',
    defaultField: 'value',
    outputs: [],
    params: [
      {
        key: 'period',
        label: '周期',
        type: 'number',
        defaultValue: 12,
        step: '1',
        min: 1,
      },
    ],
  },
  {
    code: 'HIGHEST',
    label: 'N周期最高价',
    description: '过去N根K线最高收盘价',
    defaultField: 'value',
    outputs: [],
    params: [
      {
        key: 'period',
        label: '周期',
        type: 'number',
        defaultValue: 20,
        step: '1',
        min: 1,
      },
      {
        key: 'exclude_current',
        label: '排除当前K线',
        type: 'boolean',
        defaultValue: true,
        trueSummary: '排除当前K线',
        falseSummary: '含当前K线',
      },
    ],
  },
  {
    code: 'LOWEST',
    label: 'N周期最低价',
    description: '过去N根K线最低收盘价',
    defaultField: 'value',
    outputs: [],
    params: [
      {
        key: 'period',
        label: '周期',
        type: 'number',
        defaultValue: 20,
        step: '1',
        min: 1,
      },
      {
        key: 'exclude_current',
        label: '排除当前K线',
        type: 'boolean',
        defaultValue: true,
        trueSummary: '排除当前K线',
        falseSummary: '含当前K线',
      },
    ],
  },
  {
    code: 'VOLUME_SMA',
    label: '成交量均线',
    description: '成交量均线乘以倍数，适合与成交量字段比较',
    defaultField: 'value',
    outputs: [],
    params: [
      {
        key: 'period',
        label: '周期',
        type: 'number',
        defaultValue: 20,
        step: '1',
        min: 1,
      },
      {
        key: 'multiplier',
        label: '倍数',
        type: 'number',
        defaultValue: 1.5,
        step: '0.1',
        min: 0.1,
      },
    ],
  },
  {
    code: 'DEVIATION',
    label: '均线偏离率',
    description: '收盘价相对简单均线的偏离百分比',
    defaultField: 'value',
    outputs: [],
    params: [
      {
        key: 'period',
        label: '周期',
        type: 'number',
        defaultValue: 20,
        step: '1',
        min: 1,
      },
    ],
  },
] as const

export const INDICATOR_MAP: Readonly<Record<string, IndicatorSpec>> =
  Object.fromEntries(INDICATOR_CATALOG.map((item) => [item.code, item]))

export function getIndicatorSpec(
  code?: string | null,
): IndicatorSpec | undefined {
  if (!code) return undefined
  return INDICATOR_MAP[code]
}

export function getDefaultIndicatorParams(
  code?: string | null,
): Record<string, number | boolean> {
  const spec = getIndicatorSpec(code)
  if (!spec) return {}
  const defaults: Record<string, number | boolean> = {}
  for (const param of spec.params) {
    defaults[param.key] = param.defaultValue
  }
  return defaults
}

export function resolveIndicatorField(
  code?: string | null,
  field?: string | null,
): string {
  const spec = getIndicatorSpec(code)
  if (!spec) return field || 'value'
  if (spec.outputs.length === 0) return 'value'
  if (!field || field === 'value') return spec.defaultField
  if (spec.outputs.some((output) => output.value === field)) return field
  return spec.defaultField
}

export function getIndicatorOutputLabel(
  code?: string | null,
  field?: string | null,
): string {
  const spec = getIndicatorSpec(code)
  if (!spec || spec.outputs.length === 0) return ''
  const resolved = resolveIndicatorField(code, field)
  return spec.outputs.find((output) => output.value === resolved)?.label ?? ''
}
