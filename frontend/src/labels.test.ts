import { describe, expect, it } from 'vitest'
import {
  actionLabel,
  backtestStatusLabel,
  cashSweepStateLabel,
  eventCategoryLabel,
  operationLabel,
  orderStatusLabel,
  orderTypeLabel,
  signalStatusLabel,
  timeframeLabel,
} from './labels'

describe('centralized Chinese label mappers', () => {
  it('maps timeframes and preserves unknown codes', () => {
    expect(timeframeLabel('5Min')).toBe('5分钟')
    expect(timeframeLabel('15Min')).toBe('15分钟')
    expect(timeframeLabel('30Min')).toBe('30分钟')
    expect(timeframeLabel('1Hour')).toBe('1小时')
    expect(timeframeLabel('1Day')).toBe('日线')
    expect(timeframeLabel('2Hour')).toBe('2Hour')
    expect(timeframeLabel(null)).toBe('—')
  })

  it('maps order types and statuses with safe fallbacks', () => {
    expect(orderTypeLabel('market')).toBe('市价单')
    expect(orderTypeLabel('limit')).toBe('限价单')
    expect(orderTypeLabel('stop')).toBe('止损单')
    expect(orderTypeLabel('trailing_stop')).toBe('移动止损单')
    expect(orderTypeLabel('OrderType.LIMIT')).toBe('限价单')
    expect(orderTypeLabel('custom_type')).toBe('custom_type')

    expect(orderStatusLabel('new')).toBe('待成交')
    expect(orderStatusLabel('accepted')).toBe('已受理')
    expect(orderStatusLabel('partially_filled')).toBe('部分成交')
    expect(orderStatusLabel('filled')).toBe('已成交')
    expect(orderStatusLabel('canceled')).toBe('已撤单')
    expect(orderStatusLabel('cancelled')).toBe('已撤单')
    expect(orderStatusLabel('held')).toBe('挂起待触发')
    expect(orderStatusLabel('custom_status')).toBe('custom_status')
  })

  it('maps signal statuses, event categories, cash sweep states, and operations', () => {
    expect(actionLabel('buy')).toBe('买入')
    expect(signalStatusLabel('submitted')).toBe('已提交')
    expect(signalStatusLabel('risk_rejected')).toBe('风控拦截')
    expect(signalStatusLabel('unknown_signal')).toBe('unknown_signal')

    expect(eventCategoryLabel('risk')).toBe('风控')
    expect(eventCategoryLabel('order')).toBe('订单')
    expect(eventCategoryLabel('market_data')).toBe('行情')
    expect(eventCategoryLabel('custom_cat')).toBe('custom_cat')

    expect(cashSweepStateLabel('ready')).toBe('可执行')
    expect(cashSweepStateLabel('disabled')).toBe('未启用')
    expect(cashSweepStateLabel('paused')).toBe('已暂停')
    expect(cashSweepStateLabel('cooldown')).toBe('冷却中')
    expect(cashSweepStateLabel('other')).toBe('other')

    expect(operationLabel('option_bars')).toBe('期权K线')
    expect(operationLabel('orders:open')).toBe('开放订单')
    expect(operationLabel('custom_op')).toBe('custom_op')
  })

  it('maps backtest statuses with backtest-specific overrides and safe fallbacks', () => {
    expect(backtestStatusLabel('rejected')).toBe('风控拒绝')
    expect(backtestStatusLabel('expired')).toBe('限价单到期')
    expect(backtestStatusLabel('cancelled')).toBe('已撤单')
    expect(backtestStatusLabel('accepted')).toBe('已受理')
    expect(backtestStatusLabel('OrderStatus.REJECTED')).toBe('风控拒绝')
    expect(backtestStatusLabel('EXPIRED')).toBe('限价单到期')
    expect(backtestStatusLabel('')).toBe('—')
    expect(backtestStatusLabel(null)).toBe('—')
    expect(backtestStatusLabel(undefined)).toBe('—')
    expect(backtestStatusLabel('unknown_backtest_status')).toBe(
      'unknown_backtest_status',
    )
  })
})
