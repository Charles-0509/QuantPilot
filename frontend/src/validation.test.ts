import { describe, expect, it } from 'vitest'
import {
  CASH_SWEEP_RULES,
  OPTION_RULES,
  RISK_LIMIT_RULES,
  hasErrors,
  numberInputAttrs,
  validateBacktestAdvanced,
  validateCashSweep,
  validateOptionConfig,
  validateRiskLimits,
} from './validation'
import type { OptionConfig } from './types'

const validOption: OptionConfig = {
  right: 'call',
  min_dte: 14,
  max_dte: 45,
  strike_mode: 'atm',
  strike_offset_pct: 0,
  min_open_interest: 100,
  max_spread_pct: 25,
  stop_loss_pct: 50,
  take_profit_pct: 100,
  close_dte: 1,
}

describe('declarative validation rules', () => {
  it('validates risk limit bounds matching backend RiskSettingsUpdate', () => {
    expect(
      hasErrors(
        validateRiskLimits({
          max_symbol_pct: 10,
          max_total_exposure_pct: 80,
          max_positions: 8,
          max_daily_loss_pct: 3,
          max_intraday_drawdown_pct: 5,
          stale_data_seconds: 900,
        }),
      ),
    ).toBe(false)

    const errors = validateRiskLimits({
      max_symbol_pct: 0,
      max_total_exposure_pct: 120,
      max_positions: 31,
      max_daily_loss_pct: -1,
      max_intraday_drawdown_pct: 0,
      stale_data_seconds: 30,
    })
    expect(errors.max_symbol_pct).toContain('0%')
    expect(errors.max_total_exposure_pct).toContain('100%')
    expect(errors.max_positions).toContain('1 至 30')
    expect(errors.max_daily_loss_pct).toContain('0%')
    expect(errors.max_intraday_drawdown_pct).toContain('0%')
    expect(errors.stale_data_seconds).toContain('60 至 86400')
    expect(numberInputAttrs(RISK_LIMIT_RULES.max_positions)).toEqual({
      min: 1,
      max: 30,
      step: 1,
    })
  })

  it('validates cash sweep bounds', () => {
    expect(
      hasErrors(
        validateCashSweep({
          cash_sweep_symbol: 'SGOV',
          cash_sweep_cooldown_minutes: 60,
          cash_sweep_min_trade_usd: 1000,
          cash_sweep_buffer_pct: 2,
        }),
      ),
    ).toBe(false)

    const errors = validateCashSweep({
      cash_sweep_symbol: 'A'.repeat(17),
      cash_sweep_cooldown_minutes: 2000,
      cash_sweep_min_trade_usd: -10,
      cash_sweep_buffer_pct: 25,
    })
    expect(errors.cash_sweep_symbol).toContain('16')
    expect(errors.cash_sweep_cooldown_minutes).toBe(
      '冷却时间须在 0 至 1440 分钟之间',
    )
    expect(errors.cash_sweep_min_trade_usd).toContain('0 至 1000000')
    expect(errors.cash_sweep_buffer_pct).toBe('缓冲比例须在 0% 至 20% 之间')
    expect(
      numberInputAttrs(CASH_SWEEP_RULES.cash_sweep_cooldown_minutes),
    ).toEqual({
      min: 0,
      max: 1440,
      step: 1,
    })
  })

  it('validates backtest advanced fields', () => {
    expect(
      hasErrors(
        validateBacktestAdvanced({
          initial_cash: 100000,
          slippage_bps: 5,
          commission: 0,
        }),
      ),
    ).toBe(false)

    const errors = validateBacktestAdvanced({
      initial_cash: 0,
      slippage_bps: -1,
      commission: -0.5,
    })
    expect(errors.initial_cash).toContain('大于 0')
    expect(errors.slippage_bps).toContain('0 至 1000')
    expect(errors.commission).toContain('0')
  })

  it('validates option bounds and cross-field DTE rules', () => {
    expect(hasErrors(validateOptionConfig(validOption))).toBe(false)
    expect(
      hasErrors(
        validateOptionConfig({
          ...validOption,
          stop_loss_pct: null,
          take_profit_pct: null,
        }),
      ),
    ).toBe(false)

    const dteErrors = validateOptionConfig({
      ...validOption,
      min_dte: 30,
      max_dte: 14,
      close_dte: 30,
    })
    expect(dteErrors.max_dte).toBe('期权最长到期天数不能小于最短到期天数')
    expect(dteErrors.close_dte).toContain('必须小于最短到期天数')

    const boundErrors = validateOptionConfig({
      ...validOption,
      min_dte: 400,
      strike_mode: 'otm_pct',
      strike_offset_pct: -2,
      max_spread_pct: 120,
      min_open_interest: -1,
    })
    expect(boundErrors.min_dte).toContain('1 至 365')
    expect(boundErrors.strike_offset_pct).toContain('0% 至 50%')
    expect(boundErrors.max_spread_pct).toContain('100%')
    expect(boundErrors.min_open_interest).toContain('0 至 1000000')
    expect(numberInputAttrs(OPTION_RULES.max_dte)).toEqual({
      min: 1,
      max: 730,
      step: 1,
    })
  })
})
