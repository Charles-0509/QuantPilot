import type { OptionConfig, RuleDefinition } from '../types'
import { Field } from './UI'
import {
  DEFAULT_OPTION,
  TRADE_KIND_LABEL,
  tradeKind,
  withTradeKind,
  type TradeKind,
} from './instrumentHelpers'
import {
  OPTION_RULES,
  numberInputAttrs,
  validateOptionConfig,
} from '../validation'

const KIND_HINT: Record<TradeKind, string> = {
  long: '条件成立时买入，离场条件成立时卖出。',
  short:
    '条件成立时卖出开空，离场条件成立时买入平空。只做易借券股票、整股；止损在上方，止盈在下方；不能用移动止损。账户净值需至少 2,000 美元。',
  option:
    '条件在标的K线上计算，成立时买入一张符合规则的期权合约（看涨或看跌），只买入开仓、不卖出开仓。期权报价来自免费 indicative 数据。',
}

export default function InstrumentPanel({
  definition,
  disabled,
  onChange,
}: {
  definition: RuleDefinition
  disabled?: boolean
  onChange: (definition: RuleDefinition) => void
}) {
  const kind = tradeKind(definition)
  const option = definition.option ?? DEFAULT_OPTION
  const optionErrors = kind === 'option' ? validateOptionConfig(option) : {}
  const setOption = (patch: Partial<OptionConfig>) =>
    onChange({ ...definition, option: { ...option, ...patch } })
  const number = (value: string) => (value === '' ? 0 : Number(value))
  return (
    <div className="form-section">
      <div className="form-section-title">
        <div>
          <h3>交易方向与品种</h3>
          <p>{KIND_HINT[kind]}</p>
        </div>
      </div>
      <div className="segmented" role="radiogroup" aria-label="交易方向与品种">
        {(['long', 'short', 'option'] as TradeKind[]).map((item) => (
          <button
            key={item}
            type="button"
            role="radio"
            aria-checked={kind === item}
            className={kind === item ? 'active' : ''}
            disabled={disabled}
            onClick={() => onChange(withTradeKind(definition, item))}
          >
            {TRADE_KIND_LABEL[item]}
          </button>
        ))}
      </div>
      {kind === 'option' && (
        <>
          <div className="form-grid-3" style={{ marginTop: 14 }}>
            <Field label="合约类型">
              <select
                aria-label="合约类型"
                value={option.right}
                disabled={disabled}
                onChange={(e) =>
                  setOption({ right: e.target.value as OptionConfig['right'] })
                }
              >
                <option value="call">看涨期权（Call）</option>
                <option value="put">看跌期权（Put）</option>
              </select>
            </Field>
            <Field label="最短到期天数" error={optionErrors.min_dte}>
              <input
                aria-label="最短到期天数"
                aria-invalid={Boolean(optionErrors.min_dte)}
                type="number"
                {...numberInputAttrs(OPTION_RULES.min_dte)}
                value={option.min_dte}
                disabled={disabled}
                onChange={(e) => setOption({ min_dte: number(e.target.value) })}
              />
            </Field>
            <Field label="最长到期天数" error={optionErrors.max_dte}>
              <input
                aria-label="最长到期天数"
                aria-invalid={Boolean(optionErrors.max_dte)}
                type="number"
                {...numberInputAttrs(OPTION_RULES.max_dte)}
                value={option.max_dte}
                disabled={disabled}
                onChange={(e) => setOption({ max_dte: number(e.target.value) })}
              />
            </Field>
            <Field label="行权价" hint="平值取最接近现价的行权价">
              <select
                aria-label="行权价"
                value={option.strike_mode}
                disabled={disabled}
                onChange={(e) =>
                  setOption({
                    strike_mode: e.target.value as OptionConfig['strike_mode'],
                    strike_offset_pct:
                      e.target.value === 'atm'
                        ? 0
                        : option.strike_offset_pct || 5,
                  })
                }
              >
                <option value="atm">平值</option>
                <option value="otm_pct">虚值（按现价百分比）</option>
                <option value="itm_pct">实值（按现价百分比）</option>
              </select>
            </Field>
            <Field label="行权价偏移 %" error={optionErrors.strike_offset_pct}>
              <input
                aria-label="行权价偏移"
                aria-invalid={Boolean(optionErrors.strike_offset_pct)}
                type="number"
                {...numberInputAttrs(OPTION_RULES.strike_offset_pct)}
                value={option.strike_offset_pct}
                disabled={disabled || option.strike_mode === 'atm'}
                onChange={(e) =>
                  setOption({ strike_offset_pct: number(e.target.value) })
                }
              />
            </Field>
            <Field
              label="到期前几天平仓"
              hint="必须小于最短到期天数"
              error={optionErrors.close_dte}
            >
              <input
                aria-label="到期前几天平仓"
                aria-invalid={Boolean(optionErrors.close_dte)}
                type="number"
                {...numberInputAttrs(OPTION_RULES.close_dte)}
                value={option.close_dte}
                disabled={disabled}
                onChange={(e) =>
                  setOption({ close_dte: number(e.target.value) })
                }
              />
            </Field>
            <Field
              label="权利金止损 %"
              hint="留空表示不止损"
              error={optionErrors.stop_loss_pct}
            >
              <input
                aria-label="权利金止损"
                aria-invalid={Boolean(optionErrors.stop_loss_pct)}
                type="number"
                {...numberInputAttrs(OPTION_RULES.stop_loss_pct)}
                value={option.stop_loss_pct ?? ''}
                disabled={disabled}
                onChange={(e) =>
                  setOption({
                    stop_loss_pct:
                      e.target.value === '' ? null : Number(e.target.value),
                  })
                }
              />
            </Field>
            <Field
              label="权利金止盈 %"
              hint="留空表示不止盈"
              error={optionErrors.take_profit_pct}
            >
              <input
                aria-label="权利金止盈"
                aria-invalid={Boolean(optionErrors.take_profit_pct)}
                type="number"
                {...numberInputAttrs(OPTION_RULES.take_profit_pct)}
                value={option.take_profit_pct ?? ''}
                disabled={disabled}
                onChange={(e) =>
                  setOption({
                    take_profit_pct:
                      e.target.value === '' ? null : Number(e.target.value),
                  })
                }
              />
            </Field>
            <Field label="最大买卖价差 %" error={optionErrors.max_spread_pct}>
              <input
                aria-label="最大买卖价差"
                aria-invalid={Boolean(optionErrors.max_spread_pct)}
                type="number"
                {...numberInputAttrs(OPTION_RULES.max_spread_pct)}
                value={option.max_spread_pct}
                disabled={disabled}
                onChange={(e) =>
                  setOption({ max_spread_pct: number(e.target.value) })
                }
              />
            </Field>
            <Field
              label="最小持仓量（张）"
              error={optionErrors.min_open_interest}
            >
              <input
                aria-label="最小持仓量"
                aria-invalid={Boolean(optionErrors.min_open_interest)}
                type="number"
                {...numberInputAttrs(OPTION_RULES.min_open_interest)}
                value={option.min_open_interest}
                disabled={disabled}
                onChange={(e) =>
                  setOption({ min_open_interest: number(e.target.value) })
                }
              />
            </Field>
          </div>
          <p className="field-hint">
            仓位按权利金计算：每张合约 = 权利金 ×
            100。合约在每次入场时从当前上市合约中选择，同一标的同时只持有规则选出的合约。
          </p>
        </>
      )}
    </div>
  )
}
