import type { OptionConfig, RuleDefinition } from '../types'

export type TradeKind = 'long' | 'short' | 'option'

export const DEFAULT_OPTION: OptionConfig = {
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

export function tradeKind(definition: RuleDefinition): TradeKind {
  if (definition.instrument === 'option') return 'option'
  return definition.direction === 'short' ? 'short' : 'long'
}

export const TRADE_KIND_LABEL: Record<TradeKind, string> = {
  long: '股票做多',
  short: '股票做空',
  option: '买入期权',
}

/** Switch kind and clear settings the backend rejects for that kind. */
export function withTradeKind(
  definition: RuleDefinition,
  kind: TradeKind,
): RuleDefinition {
  const base = { ...definition }
  delete (base as Record<string, unknown>).paper_validation
  // Options carry no bracket; coming back to stocks restores the default protection instead of none.
  const order =
    definition.instrument === 'option' &&
    !base.order.stop_loss &&
    !base.order.trailing_stop
      ? {
          ...base.order,
          stop_loss: { mode: 'percent' as const, value: 2, atr_period: 14 },
          take_profit: { mode: 'percent' as const, value: 4, atr_period: 14 },
        }
      : base.order
  if (kind === 'long')
    return {
      ...base,
      order,
      direction: 'long',
      instrument: 'stock',
      option: null,
    }
  if (kind === 'short')
    return {
      ...base,
      direction: 'short',
      instrument: 'stock',
      option: null,
      order: { ...order, trailing_stop: null },
    }
  return {
    ...base,
    direction: 'long',
    instrument: 'option',
    option: definition.option ?? DEFAULT_OPTION,
    order: {
      ...base.order,
      stop_loss: null,
      take_profit: null,
      trailing_stop: null,
      time_in_force: 'day',
    },
    position:
      base.position.mode === 'risk_based'
        ? { ...base.position, mode: 'percent_equity', value: 2 }
        : base.position,
  }
}
