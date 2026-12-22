import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, Code2, Save, ShieldCheck } from 'lucide-react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api } from '../api'
import type { RuleDefinition, Strategy } from '../types'
import RuleBuilder from '../components/RuleBuilder'
import StrategyAssistant from '../components/StrategyAssistant'
import InstrumentPanel from '../components/InstrumentPanel'
import { tradeKind } from '../components/instrumentHelpers'
import {
  Badge,
  Button,
  Card,
  ErrorPanel,
  Field,
  Loading,
  PageHeader,
} from '../components/UI'

const defaultDefinition: RuleDefinition = {
  version: 1,
  name: '我的量化策略',
  description: '使用条件卡片创建的自定义策略。',
  symbols: ['SPY'],
  timeframe: '15Min',
  warmup_bars: 220,
  schedule: { session: 'regular', weekdays: [0, 1, 2, 3, 4] },
  entry: {
    type: 'group',
    op: 'AND',
    negate: false,
    children: [
      {
        type: 'condition',
        left: { kind: 'price', field: 'close' },
        operator: 'crosses_above',
        right: {
          kind: 'indicator',
          indicator: 'SMA',
          field: 'value',
          params: { period: 20 },
        },
        label: '价格上穿 SMA20',
      },
    ],
  },
  exit: {
    type: 'group',
    op: 'AND',
    negate: false,
    children: [
      {
        type: 'condition',
        left: { kind: 'price', field: 'close' },
        operator: 'crosses_below',
        right: {
          kind: 'indicator',
          indicator: 'SMA',
          field: 'value',
          params: { period: 20 },
        },
        label: '价格下穿 SMA20',
      },
    ],
  },
  position: {
    mode: 'percent_equity',
    value: 10,
    allow_pyramiding: false,
    max_additions: 1,
  },
  order: {
    type: 'market',
    limit_offset_bps: 10,
    time_in_force: 'day',
    stop_loss: { mode: 'percent', value: 2, atr_period: 14 },
    take_profit: { mode: 'percent', value: 4, atr_period: 14 },
    trailing_stop: null,
  },
  risk: { max_symbol_pct: 10, max_positions: 8, cooldown_bars: 2 },
}

export default function StrategyEditor() {
  const { id } = useParams()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const strategy = useQuery({
    queryKey: ['strategy', id],
    queryFn: () => api<Strategy>(`/api/strategies/${id}`),
    enabled: Boolean(id),
  })
  const [draft, setDraft] = useState<{
    id: string | undefined
    definition: RuleDefinition
    symbolsText: string
  } | null>(null)
  const activeDraft = draft && draft.id === id ? draft : null
  const definition =
    activeDraft?.definition ?? strategy.data?.definition ?? defaultDefinition
  const symbolsText =
    activeDraft?.symbolsText ??
    (strategy.data ? strategy.data.definition.symbols.join(', ') : 'SPY')
  const setDefinition = (next: RuleDefinition) =>
    setDraft({ id, definition: next, symbolsText })
  const setSymbolsText = (next: string) =>
    setDraft({ id, definition, symbolsText: next })
  const save = useMutation({
    mutationFn: () =>
      api<Strategy>(id ? `/api/strategies/${id}` : '/api/strategies', {
        method: id ? 'PUT' : 'POST',
        body: JSON.stringify({
          definition: {
            ...definition,
            symbols: symbolsText
              .split(',')
              .map((item) => item.trim().toUpperCase())
              .filter(Boolean),
          },
        }),
      }),
    onSuccess: (saved) => {
      setDraft(null)
      queryClient.invalidateQueries({ queryKey: ['strategies'] })
      navigate(`/strategies/${saved.id}`, { replace: true })
    },
  })
  if (id && strategy.isLoading) return <Loading label="正在读取策略定义" />
  if (strategy.error)
    return <ErrorPanel message={(strategy.error as Error).message} />
  const readOnly = strategy.data?.is_template
  const bracket = Boolean(
    definition.order.stop_loss && definition.order.take_profit,
  )
  const trailing = Boolean(definition.order.trailing_stop)
  const kind = tradeKind(definition)
  const orderHint =
    kind === 'short'
      ? '做空策略：信号成立后卖出开空，离场时买入平空；只用整股。'
      : kind === 'option'
        ? '期权策略：按权利金预算买入整张合约，当日有效。'
        : '策略只做多；信号生成后在下一次执行阶段提交订单。'

  return (
    <>
      <PageHeader
        eyebrow="RULE DEFINITION V1"
        title={id ? '策略规则编辑器' : '创建量化策略'}
        description="使用递归条件树组合价格、成交量和技术指标。所有条件在完成K线后计算。"
        actions={
          <>
            <Link to="/strategies">
              <Button variant="ghost">
                <ArrowLeft size={14} />
                返回策略库
              </Button>
            </Link>
            <Button
              disabled={save.isPending || readOnly}
              onClick={() => save.mutate()}
            >
              <Save size={14} />
              保存新版本
            </Button>
          </>
        }
      />
      {readOnly && (
        <div className="warning-callout" style={{ marginBottom: 16 }}>
          内置模板保持只读。请从策略库点击“复制并编辑”。
        </div>
      )}
      {save.error && (
        <div style={{ marginBottom: 16 }}>
          <ErrorPanel message={(save.error as Error).message} />
        </div>
      )}
      <StrategyAssistant
        current={
          id
            ? {
                ...definition,
                symbols: symbolsText
                  .split(',')
                  .map((item) => item.trim().toUpperCase())
                  .filter(Boolean),
              }
            : null
        }
        disabled={readOnly}
        onDraft={(nextDraft) =>
          setDraft({
            id,
            definition: nextDraft,
            symbolsText: nextDraft.symbols.join(', '),
          })
        }
      />
      <div className="editor-layout">
        <div className="stack">
          <Card>
            <div className="form-section">
              <div className="form-section-title">
                <div>
                  <h3>策略身份与市场</h3>
                  <p>定义策略名称、股票池、时间周期和指标预热长度。</p>
                </div>
                <Badge tone="info">STRATEGY</Badge>
              </div>
              <div className="form-grid">
                <Field label="策略名称">
                  <input
                    value={definition.name}
                    disabled={readOnly}
                    onChange={(e) =>
                      setDefinition({ ...definition, name: e.target.value })
                    }
                  />
                </Field>
                <Field
                  label="股票池"
                  hint="英文逗号分隔，启用策略合计最多30个代码"
                >
                  <input
                    value={symbolsText}
                    disabled={readOnly}
                    onChange={(e) =>
                      setSymbolsText(e.target.value.toUpperCase())
                    }
                  />
                  <div
                    style={{
                      display: 'flex',
                      gap: 6,
                      marginTop: 6,
                      flexWrap: 'wrap',
                    }}
                  >
                    <span
                      style={{
                        fontSize: 11,
                        color: '#657891',
                        alignSelf: 'center',
                      }}
                    >
                      常用组合:
                    </span>
                    {[
                      { label: '标普ETF (SPY)', symbols: 'SPY' },
                      { label: '纳指ETF (QQQ)', symbols: 'QQQ' },
                      {
                        label: '科技巨头 (AAPL,GOOGL,NVDA,MSFT)',
                        symbols: 'AAPL, GOOGL, NVDA, MSFT',
                      },
                      {
                        label: '三大指数 (SPY,QQQ,DIA)',
                        symbols: 'SPY, QQQ, DIA',
                      },
                      { label: '高息红利 (SCHD,VYM)', symbols: 'SCHD, VYM' },
                    ].map((preset) => (
                      <button
                        key={preset.label}
                        type="button"
                        disabled={readOnly}
                        className="badge badge-neutral"
                        style={{
                          cursor: 'pointer',
                          fontSize: 11,
                          padding: '2px 8px',
                          border: 'none',
                        }}
                        onClick={() => setSymbolsText(preset.symbols)}
                      >
                        +{preset.label}
                      </button>
                    ))}
                  </div>
                </Field>
              </div>
              <Field label="策略说明">
                <textarea
                  value={definition.description}
                  disabled={readOnly}
                  onChange={(e) =>
                    setDefinition({
                      ...definition,
                      description: e.target.value,
                    })
                  }
                />
              </Field>
              <div className="form-grid-3">
                <Field label="K线周期">
                  <select
                    value={definition.timeframe}
                    disabled={readOnly}
                    onChange={(e) =>
                      setDefinition({
                        ...definition,
                        timeframe: e.target
                          .value as RuleDefinition['timeframe'],
                      })
                    }
                  >
                    <option value="5Min">5分钟</option>
                    <option value="15Min">15分钟</option>
                    <option value="30Min">30分钟</option>
                    <option value="1Hour">1小时</option>
                    <option value="1Day">日线</option>
                  </select>
                </Field>
                <Field label="预热K线">
                  <input
                    type="number"
                    value={definition.warmup_bars}
                    disabled={readOnly}
                    onChange={(e) =>
                      setDefinition({
                        ...definition,
                        warmup_bars: Number(e.target.value),
                      })
                    }
                  />
                </Field>
                <Field label="交易时段">
                  <input value="美股常规交易时段" disabled />
                </Field>
              </div>
            </div>
          </Card>
          <Card>
            <InstrumentPanel
              definition={definition}
              disabled={readOnly}
              onChange={setDefinition}
            />
          </Card>
          <Card>
            <div className="form-section">
              <RuleBuilder
                title={
                  kind === 'short'
                    ? '开空条件'
                    : kind === 'option'
                      ? '买入期权条件（按标的K线）'
                      : '入场条件'
                }
                value={definition.entry}
                onChange={(entry) => setDefinition({ ...definition, entry })}
              />
            </div>
          </Card>
          <Card>
            <div className="form-section">
              <RuleBuilder
                title={
                  kind === 'short'
                    ? '平空条件'
                    : kind === 'option'
                      ? '卖出期权条件（按标的K线）'
                      : '离场条件'
                }
                value={definition.exit}
                onChange={(exit) => setDefinition({ ...definition, exit })}
              />
            </div>
          </Card>
          <Card>
            <div className="form-section">
              <div className="form-section-title">
                <div>
                  <h3>仓位与订单</h3>
                  <p>{orderHint}</p>
                </div>
              </div>
              <div className="form-grid-3">
                <Field label="仓位模式">
                  <select
                    value={definition.position.mode}
                    onChange={(e) =>
                      setDefinition({
                        ...definition,
                        position: {
                          ...definition.position,
                          mode: e.target
                            .value as RuleDefinition['position']['mode'],
                        },
                      })
                    }
                  >
                    <option value="percent_equity">账户净值百分比</option>
                    <option value="fixed_notional">固定金额</option>
                    <option value="fixed_qty">
                      {kind === 'option' ? '固定张数' : '固定股数'}
                    </option>
                    {kind !== 'option' && (
                      <option value="risk_based">按止损风险百分比</option>
                    )}
                  </select>
                </Field>
                <Field label="仓位数值">
                  <input
                    type="number"
                    step="0.1"
                    value={definition.position.value}
                    onChange={(e) =>
                      setDefinition({
                        ...definition,
                        position: {
                          ...definition.position,
                          value: Number(e.target.value),
                        },
                      })
                    }
                  />
                </Field>
                <Field label="订单类型">
                  <select
                    value={definition.order.type}
                    onChange={(e) =>
                      setDefinition({
                        ...definition,
                        order: {
                          ...definition.order,
                          type: e.target.value as 'market' | 'limit',
                        },
                      })
                    }
                  >
                    <option value="market">市价单</option>
                    <option value="limit">限价单</option>
                  </select>
                </Field>
              </div>
              {definition.order.type === 'limit' && (
                <Field label="限价偏移（基点）">
                  <input
                    type="number"
                    value={definition.order.limit_offset_bps}
                    onChange={(e) =>
                      setDefinition({
                        ...definition,
                        order: {
                          ...definition.order,
                          limit_offset_bps: Number(e.target.value),
                        },
                      })
                    }
                  />
                </Field>
              )}
              <div className="toggle-row">
                <div>
                  <strong>允许追加仓位</strong>
                  <p className="field-hint">
                    适合定投；达到最大建仓次数或仓位上限后停止。超过仓位上限的单笔加仓会被整单拒绝，不会自动缩量。
                  </p>
                </div>
                <button
                  className={`toggle ${definition.position.allow_pyramiding ? 'on' : ''}`}
                  onClick={() =>
                    setDefinition({
                      ...definition,
                      position: {
                        ...definition.position,
                        allow_pyramiding: !definition.position.allow_pyramiding,
                      },
                    })
                  }
                >
                  <span />
                </button>
              </div>
              {definition.position.allow_pyramiding && (
                <Field
                  label="最大建仓次数（含首次建仓）"
                  hint="例如 3 表示首次建仓后最多再加仓 2 次；回测与模拟盘按同一规则计数。"
                >
                  <input
                    type="number"
                    min="1"
                    max="20"
                    value={definition.position.max_additions}
                    onChange={(e) =>
                      setDefinition({
                        ...definition,
                        position: {
                          ...definition.position,
                          max_additions: Number(e.target.value),
                        },
                      })
                    }
                  />
                </Field>
              )}
              {kind !== 'option' && definition.symbols.length > 1 && (
                <div className="form-grid">
                  <Field
                    label="多个标的同时触发时"
                    hint="资金或持仓名额不够时决定谁先成交；回测与模拟盘使用同一顺序，落选原因会写入逐笔决策。"
                  >
                    <select
                      value={definition.position.allocation || 'list_order'}
                      onChange={(e) =>
                        setDefinition({
                          ...definition,
                          position: {
                            ...definition.position,
                            allocation: e.target.value as
                              'list_order' | 'score' | 'budget_split',
                          },
                        })
                      }
                    >
                      <option value="list_order">按股票池顺序优先</option>
                      <option value="score">按近期涨幅排序（强者优先）</option>
                      <option value="budget_split">平分可用资金</option>
                    </select>
                  </Field>
                  {definition.position.allocation === 'score' && (
                    <Field
                      label="涨幅回看K线数"
                      hint="按最近 N 根K线的涨幅从高到低排序，涨幅相同按代码字母顺序。"
                    >
                      <input
                        type="number"
                        min="1"
                        max="500"
                        value={definition.position.score_lookback ?? 20}
                        onChange={(e) =>
                          setDefinition({
                            ...definition,
                            position: {
                              ...definition.position,
                              score_lookback: Number(e.target.value),
                            },
                          })
                        }
                      />
                    </Field>
                  )}
                </div>
              )}
            </div>
            {kind !== 'option' && (
              <div className="form-section">
                <div className="form-section-title">
                  <div>
                    <h3>保护性订单</h3>
                    <p>Bracket 与移动止损互斥；前后端都会进行校验。</p>
                  </div>
                  <ShieldCheck size={18} color="#3df6de" />
                </div>
                <div className="toggle-row">
                  <div>
                    <strong>Bracket 止损止盈</strong>
                    <p className="field-hint">
                      {kind === 'short'
                        ? '开空成交后由券商管理：止损在开空价上方，止盈在下方。'
                        : '买单成交后由当前券商管理止损和止盈。'}
                    </p>
                  </div>
                  <button
                    className={`toggle ${bracket ? 'on' : ''}`}
                    onClick={() =>
                      setDefinition({
                        ...definition,
                        order: {
                          ...definition.order,
                          stop_loss: bracket
                            ? null
                            : { mode: 'percent', value: 2, atr_period: 14 },
                          take_profit: bracket
                            ? null
                            : { mode: 'percent', value: 4, atr_period: 14 },
                          trailing_stop: null,
                        },
                      })
                    }
                  >
                    <span />
                  </button>
                </div>
                {bracket && (
                  <div className="form-grid">
                    <Guard
                      label="止损"
                      value={definition.order.stop_loss!}
                      onChange={(stop_loss) =>
                        setDefinition({
                          ...definition,
                          order: { ...definition.order, stop_loss },
                        })
                      }
                    />
                    <Guard
                      label="止盈"
                      value={definition.order.take_profit!}
                      onChange={(take_profit) =>
                        setDefinition({
                          ...definition,
                          order: { ...definition.order, take_profit },
                        })
                      }
                    />
                  </div>
                )}
                {kind === 'long' && (
                  <div className="toggle-row">
                    <div>
                      <strong>独立移动止损</strong>
                      <p className="field-hint">
                        Alpaca 支持移动止损；当前 IBKR
                        接入暂不支持，启用时会拦截。
                      </p>
                    </div>
                    <button
                      className={`toggle ${trailing ? 'on' : ''}`}
                      onClick={() =>
                        setDefinition({
                          ...definition,
                          order: {
                            ...definition.order,
                            trailing_stop: trailing
                              ? null
                              : { mode: 'percent', value: 3 },
                            stop_loss: null,
                            take_profit: null,
                          },
                        })
                      }
                    >
                      <span />
                    </button>
                  </div>
                )}
                {kind === 'long' && trailing && (
                  <div className="form-grid">
                    <Field label="移动方式">
                      <select
                        value={definition.order.trailing_stop!.mode}
                        onChange={(e) =>
                          setDefinition({
                            ...definition,
                            order: {
                              ...definition.order,
                              trailing_stop: {
                                ...definition.order.trailing_stop!,
                                mode: e.target.value as 'percent' | 'price',
                              },
                            },
                          })
                        }
                      >
                        <option value="percent">百分比</option>
                        <option value="price">固定美元距离</option>
                      </select>
                    </Field>
                    <Field label="移动距离">
                      <input
                        type="number"
                        step="0.1"
                        value={definition.order.trailing_stop!.value}
                        onChange={(e) =>
                          setDefinition({
                            ...definition,
                            order: {
                              ...definition.order,
                              trailing_stop: {
                                ...definition.order.trailing_stop!,
                                value: Number(e.target.value),
                              },
                            },
                          })
                        }
                      />
                    </Field>
                  </div>
                )}
              </div>
            )}
            <div className="form-section">
              <div className="form-section-title">
                <div>
                  <h3>策略级风控</h3>
                  <p>全局风险中心仍会应用更严格的限制。</p>
                </div>
              </div>
              <div className="form-grid-3">
                <Field label="单股票上限 %">
                  <input
                    type="number"
                    value={definition.risk.max_symbol_pct}
                    onChange={(e) =>
                      setDefinition({
                        ...definition,
                        risk: {
                          ...definition.risk,
                          max_symbol_pct: Number(e.target.value),
                        },
                      })
                    }
                  />
                </Field>
                <Field label="最大持仓只数">
                  <input
                    type="number"
                    value={definition.risk.max_positions}
                    onChange={(e) =>
                      setDefinition({
                        ...definition,
                        risk: {
                          ...definition.risk,
                          max_positions: Number(e.target.value),
                        },
                      })
                    }
                  />
                </Field>
                <Field
                  label="冷却K线数"
                  hint="上次入场成交后需再经过的已完成K线数，周末和休市不计；平仓后重新入场同样适用。"
                >
                  <input
                    type="number"
                    value={definition.risk.cooldown_bars}
                    onChange={(e) =>
                      setDefinition({
                        ...definition,
                        risk: {
                          ...definition.risk,
                          cooldown_bars: Number(e.target.value),
                        },
                      })
                    }
                  />
                </Field>
              </div>
            </div>
          </Card>
        </div>
        <Card className="editor-sidebar">
          <div className="card-header">
            <div>
              <h2>规则 JSON 预览</h2>
              <p>保存后使用 RuleDefinition v1 解释执行</p>
            </div>
            <Code2 size={17} color="#a775ff" />
          </div>
          <div className="card-pad">
            <pre className="json-preview">
              {JSON.stringify(
                {
                  ...definition,
                  symbols: symbolsText
                    .split(',')
                    .map((item) => item.trim().toUpperCase())
                    .filter(Boolean),
                },
                null,
                2,
              )}
            </pre>
          </div>
        </Card>
      </div>
    </>
  )
}

function Guard({
  label,
  value,
  onChange,
}: {
  label: string
  value: NonNullable<RuleDefinition['order']['stop_loss']>
  onChange: (value: NonNullable<RuleDefinition['order']['stop_loss']>) => void
}) {
  return (
    <div className="form-grid">
      <Field label={`${label}模式`}>
        <select
          value={value.mode}
          onChange={(e) =>
            onChange({ ...value, mode: e.target.value as 'percent' | 'atr' })
          }
        >
          <option value="percent">百分比</option>
          <option value="atr">ATR倍数</option>
        </select>
      </Field>
      <Field label={`${label}数值`}>
        <input
          type="number"
          step="0.1"
          value={value.value}
          onChange={(e) =>
            onChange({ ...value, value: Number(e.target.value) })
          }
        />
      </Field>
    </div>
  )
}
