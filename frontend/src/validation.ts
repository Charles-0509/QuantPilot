import type { OptionConfig, RiskSettings } from './types'

export interface NumberFieldRule {
  label: string
  min?: number
  max?: number
  minExclusive?: boolean
  integer?: boolean
  step?: number
  htmlMin?: number
  unit?: string
  optional?: boolean
}

export type FieldErrors<K extends string> = Partial<Record<K, string>>

export function hasErrors<K extends string>(errors: FieldErrors<K>): boolean {
  return Object.values(errors).some((value) => Boolean(value))
}

function formatBound(value: number, unit?: string): string {
  if (!unit) return String(value)
  if (unit === '%') return `${value}%`
  return `${value} ${unit}`
}

export function validateNumberField(
  value: number | null | undefined,
  rule: NumberFieldRule,
): string | undefined {
  if (value == null) {
    return rule.optional ? undefined : `${rule.label}不能为空`
  }
  if (!Number.isFinite(value)) {
    return `${rule.label}必须是有效数字`
  }
  if (rule.integer && !Number.isInteger(value)) {
    return `${rule.label}必须为整数`
  }
  const belowMin =
    rule.min !== undefined &&
    (rule.minExclusive ? value <= rule.min : value < rule.min)
  const aboveMax = rule.max !== undefined && value > rule.max

  if (belowMin || aboveMax) {
    if (rule.min !== undefined && rule.max !== undefined) {
      if (rule.minExclusive) {
        return `${rule.label}须大于 ${formatBound(rule.min, rule.unit)} 且不超过 ${formatBound(rule.max, rule.unit)}`
      }
      if (rule.unit && rule.unit !== '%') {
        return `${rule.label}须在 ${rule.min} 至 ${rule.max} ${rule.unit}之间`
      }
      return `${rule.label}须在 ${formatBound(rule.min, rule.unit)} 至 ${formatBound(rule.max, rule.unit)} 之间`
    }
    if (belowMin && rule.min !== undefined) {
      return rule.minExclusive
        ? `${rule.label}须大于 ${formatBound(rule.min, rule.unit)}`
        : `${rule.label}不能小于 ${formatBound(rule.min, rule.unit)}`
    }
    if (aboveMax && rule.max !== undefined) {
      return `${rule.label}不能超过 ${formatBound(rule.max, rule.unit)}`
    }
  }
  return undefined
}

export function numberInputAttrs(rule: NumberFieldRule): {
  min?: number
  max?: number
  step?: number
} {
  return {
    min: rule.htmlMin ?? rule.min,
    max: rule.max,
    step: rule.step,
  }
}

export type RiskLimitFieldKey =
  | 'max_symbol_pct'
  | 'max_total_exposure_pct'
  | 'max_positions'
  | 'max_daily_loss_pct'
  | 'max_intraday_drawdown_pct'
  | 'stale_data_seconds'

/** Mirrors backend/app/schemas.py RiskSettingsUpdate (lines 321-327). */
export const RISK_LIMIT_RULES: Record<RiskLimitFieldKey, NumberFieldRule> = {
  max_symbol_pct: {
    label: '单只股票最大仓位',
    min: 0,
    minExclusive: true,
    max: 100,
    htmlMin: 0.1,
    step: 0.5,
    unit: '%',
  },
  max_total_exposure_pct: {
    label: '总持仓最大暴露',
    min: 0,
    minExclusive: true,
    max: 100,
    htmlMin: 0.1,
    step: 0.5,
    unit: '%',
  },
  max_positions: {
    label: '最大同时持仓只数',
    min: 1,
    max: 30,
    integer: true,
    step: 1,
    unit: '只',
  },
  max_daily_loss_pct: {
    label: '单日最大亏损',
    min: 0,
    minExclusive: true,
    max: 100,
    htmlMin: 0.1,
    step: 0.5,
    unit: '%',
  },
  max_intraday_drawdown_pct: {
    label: '日内高点最大回撤',
    min: 0,
    minExclusive: true,
    max: 100,
    htmlMin: 0.1,
    step: 0.5,
    unit: '%',
  },
  stale_data_seconds: {
    label: '行情过期阈值',
    min: 60,
    max: 86400,
    integer: true,
    step: 1,
    unit: '秒',
  },
}

export type CashSweepNumericFieldKey =
  | 'cash_sweep_cooldown_minutes'
  | 'cash_sweep_min_trade_usd'
  | 'cash_sweep_buffer_pct'

export type CashSweepFieldKey = CashSweepNumericFieldKey | 'cash_sweep_symbol'

/** Mirrors backend/app/schemas.py RiskSettingsUpdate (lines 328-333). */
export const CASH_SWEEP_RULES: Record<
  CashSweepNumericFieldKey,
  NumberFieldRule
> = {
  cash_sweep_cooldown_minutes: {
    label: '冷却时间',
    min: 0,
    max: 1440,
    integer: true,
    step: 1,
    unit: '分钟',
  },
  cash_sweep_min_trade_usd: {
    label: '最小买入金额',
    min: 0,
    max: 1_000_000,
    step: 1,
    unit: 'USD',
  },
  cash_sweep_buffer_pct: {
    label: '缓冲比例',
    min: 0,
    max: 20,
    step: 0.5,
    unit: '%',
  },
}

export function validateRiskLimits(
  settings: Pick<RiskSettings, RiskLimitFieldKey>,
): FieldErrors<RiskLimitFieldKey> {
  const errors: FieldErrors<RiskLimitFieldKey> = {}
  for (const key of Object.keys(RISK_LIMIT_RULES) as RiskLimitFieldKey[]) {
    const err = validateNumberField(settings[key], RISK_LIMIT_RULES[key])
    if (err) errors[key] = err
  }
  return errors
}

export function validateCashSweep(
  settings: Pick<
    RiskSettings,
    | 'cash_sweep_symbol'
    | 'cash_sweep_cooldown_minutes'
    | 'cash_sweep_min_trade_usd'
    | 'cash_sweep_buffer_pct'
  >,
): FieldErrors<CashSweepFieldKey> {
  const errors: FieldErrors<CashSweepFieldKey> = {}
  if (settings.cash_sweep_symbol.length > 16) {
    errors.cash_sweep_symbol = '现金管理标的最多 16 个字符'
  }
  for (const key of Object.keys(
    CASH_SWEEP_RULES,
  ) as CashSweepNumericFieldKey[]) {
    const err = validateNumberField(settings[key], CASH_SWEEP_RULES[key])
    if (err) errors[key] = err
  }
  return errors
}

export type BacktestAdvancedFieldKey =
  'initial_cash' | 'slippage_bps' | 'commission'

/** Mirrors backend/app/schemas.py BacktestRequest (lines 253-255). */
export const BACKTEST_ADVANCED_RULES: Record<
  BacktestAdvancedFieldKey,
  NumberFieldRule
> = {
  initial_cash: {
    label: '初始资金',
    min: 0,
    minExclusive: true,
    htmlMin: 1,
    step: 1000,
  },
  slippage_bps: {
    label: '滑点',
    min: 0,
    max: 1000,
    step: 1,
    unit: '基点',
  },
  commission: {
    label: '每笔佣金',
    min: 0,
    step: 0.01,
    unit: '美元',
  },
}

export function validateBacktestAdvanced(values: {
  initial_cash: number
  slippage_bps: number
  commission: number
}): FieldErrors<BacktestAdvancedFieldKey> {
  const errors: FieldErrors<BacktestAdvancedFieldKey> = {}
  for (const key of Object.keys(
    BACKTEST_ADVANCED_RULES,
  ) as BacktestAdvancedFieldKey[]) {
    const err = validateNumberField(values[key], BACKTEST_ADVANCED_RULES[key])
    if (err) errors[key] = err
  }
  return errors
}

export type OptionNumericFieldKey =
  | 'min_dte'
  | 'max_dte'
  | 'strike_offset_pct'
  | 'close_dte'
  | 'stop_loss_pct'
  | 'take_profit_pct'
  | 'max_spread_pct'
  | 'min_open_interest'

/** Mirrors backend/app/schemas.py OptionConfig (lines 124-152). */
export const OPTION_RULES: Record<OptionNumericFieldKey, NumberFieldRule> = {
  min_dte: {
    label: '最短到期天数',
    min: 1,
    max: 365,
    integer: true,
    step: 1,
    unit: '天',
  },
  max_dte: {
    label: '最长到期天数',
    min: 1,
    max: 730,
    integer: true,
    step: 1,
    unit: '天',
  },
  strike_offset_pct: {
    label: '行权价偏移',
    min: 0,
    max: 50,
    step: 0.5,
    unit: '%',
  },
  close_dte: {
    label: '到期前平仓天数',
    min: 0,
    max: 60,
    integer: true,
    step: 1,
    unit: '天',
  },
  stop_loss_pct: {
    label: '权利金止损',
    min: 0,
    minExclusive: true,
    max: 100,
    htmlMin: 0.1,
    step: 1,
    unit: '%',
    optional: true,
  },
  take_profit_pct: {
    label: '权利金止盈',
    min: 0,
    minExclusive: true,
    max: 1000,
    htmlMin: 0.1,
    step: 1,
    unit: '%',
    optional: true,
  },
  max_spread_pct: {
    label: '最大买卖价差',
    min: 0,
    minExclusive: true,
    max: 100,
    htmlMin: 0.1,
    step: 0.5,
    unit: '%',
  },
  min_open_interest: {
    label: '最小持仓量',
    min: 0,
    max: 1_000_000,
    integer: true,
    step: 1,
    unit: '张',
  },
}

export function validateOptionConfig(
  option: OptionConfig,
): FieldErrors<OptionNumericFieldKey> {
  const errors: FieldErrors<OptionNumericFieldKey> = {}
  for (const key of Object.keys(OPTION_RULES) as OptionNumericFieldKey[]) {
    const err = validateNumberField(option[key], OPTION_RULES[key])
    if (err) errors[key] = err
  }
  if (!errors.min_dte && !errors.max_dte && option.max_dte < option.min_dte) {
    errors.max_dte = '期权最长到期天数不能小于最短到期天数'
  }
  if (
    !errors.min_dte &&
    !errors.close_dte &&
    option.close_dte >= option.min_dte
  ) {
    errors.close_dte =
      '到期前平仓天数必须小于最短到期天数，否则买入后会立即平仓'
  }
  if (
    !errors.strike_offset_pct &&
    option.strike_mode === 'atm' &&
    option.strike_offset_pct !== 0
  ) {
    errors.strike_offset_pct = '平值期权不需要行权价偏移'
  }
  return errors
}
