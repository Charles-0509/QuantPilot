import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
  Bomb,
  Coins,
  LoaderCircle,
  Save,
  ShieldAlert,
  ShieldCheck,
} from 'lucide-react'
import { api, formatTime } from '../api'
import { formatErrorMessage } from '../errors'
import { cashSweepStateLabel, orderStatusLabel } from '../labels'
import {
  formatShanghaiDateTimeInput,
  formatUtcTimeShort,
  parseShanghaiDateTimeInput,
} from '../time'
import {
  CASH_SWEEP_RULES,
  RISK_LIMIT_RULES,
  hasErrors,
  numberInputAttrs,
  validateCashSweep,
  validateRiskLimits,
  type RiskLimitFieldKey,
} from '../validation'
import type {
  CashSweepStatus,
  EngineStatus,
  PortfolioSnapshot,
  RiskSettings,
} from '../types'
import {
  Button,
  Callout,
  Card,
  ErrorPanel,
  Field,
  Loading,
  PageHeader,
  SubTabPanel,
  SubTabs,
  ToggleSwitch,
  type CalloutVariant,
} from '../components/UI'
import { useUrlTab } from '../components/urlTab'
import ConfirmDialog from '../components/ConfirmDialog'
import {
  resolveEffectiveTradingMode,
  useLiveBannerOverride,
  useTradingMode,
  useWsAwareRefetchInterval,
} from '../components/shellContext'
import { useToast } from '../components/toastContext'
import RiskActions, { ProtectionPanel } from '../components/RiskActions'
import { SnapshotNotice } from '../components/PortfolioPanels'

type RiskTab = 'limits' | 'cash'

function sweepCalloutVariant(state: CashSweepStatus['state']): CalloutVariant {
  if (state === 'ready') return 'success'
  if (state === 'disabled') return 'info'
  return 'warning'
}

function pickLimitFields(source: RiskSettings) {
  return {
    max_symbol_pct: source.max_symbol_pct,
    max_total_exposure_pct: source.max_total_exposure_pct,
    max_positions: source.max_positions,
    max_daily_loss_pct: source.max_daily_loss_pct,
    max_intraday_drawdown_pct: source.max_intraday_drawdown_pct,
    stale_data_seconds: source.stale_data_seconds,
  }
}

function pickCashFields(source: RiskSettings) {
  return {
    cash_sweep_enabled: source.cash_sweep_enabled,
    cash_sweep_symbol: source.cash_sweep_symbol,
    cash_sweep_paused_until: source.cash_sweep_paused_until,
    cash_sweep_cooldown_minutes: source.cash_sweep_cooldown_minutes,
    cash_sweep_min_trade_usd: source.cash_sweep_min_trade_usd,
    cash_sweep_buffer_pct: source.cash_sweep_buffer_pct,
  }
}

export default function Risk() {
  const client = useQueryClient()
  const toast = useToast()
  const engineInterval = useWsAwareRefetchInterval(5000, 60_000)
  const portfolioInterval = useWsAwareRefetchInterval(10_000, 60_000)
  const sweepInterval = useWsAwareRefetchInterval(30_000, 120_000)
  const tradingMode = useTradingMode()
  const engine = useQuery({
    queryKey: ['engine'],
    queryFn: () => api<EngineStatus>('/api/engine'),
    refetchInterval: engineInterval,
  })
  const portfolio = useQuery({
    queryKey: ['portfolio'],
    queryFn: () => api<PortfolioSnapshot>('/api/portfolio'),
    retry: false,
    refetchInterval: portfolioInterval,
  })
  const active =
    !engine.error &&
    engine.data?.control_context &&
    engine.data.broker &&
    engine.data.paper != null
      ? engine.data
      : null
  const effectiveMode = resolveEffectiveTradingMode(
    tradingMode,
    engine.data?.paper,
    engine.data?.broker,
  )
  useLiveBannerOverride(
    engine.data?.paper === false
      ? {
          isLive: true,
          broker: effectiveMode.broker,
          accountId: effectiveMode.accountId,
        }
      : null,
  )
  const accountLabel = active
    ? `${active.broker?.toUpperCase()} ${active.paper ? '模拟账户' : '真实账户'}`
    : '账户环境待核实'
  const supportsSweep = Boolean(active?.broker === 'alpaca' && active.paper)
  const validTabs = useMemo<readonly RiskTab[]>(
    () => (supportsSweep ? ['limits', 'cash'] : ['limits']),
    [supportsSweep],
  )
  const [activeTab, setActiveTab] = useUrlTab<RiskTab>(validTabs, 'limits')
  const query = useQuery({
    queryKey: ['risk-settings'],
    queryFn: () => api<RiskSettings>('/api/risk-settings'),
  })
  const sweepStatus = useQuery({
    queryKey: ['cash-sweep-status'],
    queryFn: () => api<CashSweepStatus>('/api/cash-sweep/status'),
    enabled: supportsSweep,
    refetchInterval: sweepInterval,
  })
  const [form, setForm] = useState<RiskSettings | null>(null)
  const [limitsNotice, setLimitsNotice] = useState('')
  const [cashNotice, setCashNotice] = useState('')
  const [liquidateOpen, setLiquidateOpen] = useState(false)
  const [liquidateError, setLiquidateError] = useState('')

  if (query.data && !form) {
    setForm(query.data)
  }

  const saveLimits = useMutation({
    mutationFn: () => {
      const persisted = query.data ?? form!
      const payload: RiskSettings = { ...persisted, ...pickLimitFields(form!) }
      return api<RiskSettings>('/api/risk-settings', {
        method: 'PUT',
        body: JSON.stringify(payload),
      })
    },
    onSuccess: (saved) => {
      setLimitsNotice('全局风控参数已保存')
      if (saved) {
        client.setQueryData(['risk-settings'], saved)
        setForm((current) =>
          current ? { ...current, ...pickLimitFields(saved) } : saved,
        )
      }
      client.invalidateQueries({ queryKey: ['risk-settings'] })
      toast.success('全局风控参数已保存')
    },
    onError: (err) => {
      toast.error(formatErrorMessage(err, '保存风控设置失败'))
    },
  })

  const saveCash = useMutation({
    mutationFn: () => {
      const persisted = query.data ?? form!
      const payload: RiskSettings = { ...persisted, ...pickCashFields(form!) }
      return api<RiskSettings>('/api/risk-settings', {
        method: 'PUT',
        body: JSON.stringify(payload),
      })
    },
    onSuccess: (saved) => {
      setCashNotice('现金管理设置已保存')
      if (saved) {
        client.setQueryData(['risk-settings'], saved)
        setForm((current) =>
          current ? { ...current, ...pickCashFields(saved) } : saved,
        )
      }
      client.invalidateQueries({ queryKey: ['risk-settings'] })
      client.invalidateQueries({ queryKey: ['cash-sweep-status'] })
      toast.success('现金管理设置已保存')
    },
    onError: (err) => {
      toast.error(formatErrorMessage(err, '保存现金管理设置失败'))
    },
  })

  const emergency = useMutation({
    mutationFn: (context: string) =>
      api('/api/engine/emergency-liquidate', {
        method: 'POST',
        body: JSON.stringify({
          reason: '用户从风险中心触发紧急平仓',
          confirm_account_scope: true,
          control_context: context,
        }),
      }),
    onSuccess: () => {
      setLiquidateOpen(false)
      setLiquidateError('')
      toast.success('已发送紧急撤单与平仓请求')
    },
    onError: (err) => {
      setLiquidateError(formatErrorMessage(err, '发送紧急平仓请求失败'))
    },
    onSettled: () =>
      ['portfolio', 'engine', 'risk-actions'].forEach((key) =>
        client.invalidateQueries({ queryKey: [key] }),
      ),
  })

  if (query.error) {
    return (
      <ErrorPanel
        title="暂时无法加载风险配置"
        error={query.error}
        onRetry={() => query.refetch()}
        retrying={query.isFetching}
        secondaryAction={{ label: '返回总览', to: '/' }}
      />
    )
  }
  if (query.isLoading || !form) return <Loading label="正在加载风险闸门" />

  const limitErrors = validateRiskLimits(form)
  const hasLimitErrors = hasErrors(limitErrors)
  const cashErrors = validateCashSweep(form)
  const hasCashErrors = hasErrors(cashErrors)
  const pausedUtcShort = formatUtcTimeShort(form.cash_sweep_paused_until)
  const pausedHint = pausedUtcShort
    ? `按北京时间 (UTC+8) 保存 · 对应 UTC ${pausedUtcShort}`
    : '按北京时间 (UTC+8) 保存'

  return (
    <>
      <PageHeader
        eyebrow="RISK SENTINEL"
        title="风险中心"
        description="全局限制优先于策略设置。触发单日亏损或日内回撤阈值后，引擎停止新开仓，只撤销策略尚未成交的入场单；已有持仓的止损止盈单和你的手工订单保持有效。"
      />
      <SubTabs
        idPrefix="risk-tabs"
        ariaLabel="风险中心分区"
        value={activeTab}
        onChange={setActiveTab}
        tabs={[
          { id: 'limits', label: '全局风控' },
          { id: 'cash', label: '现金管理', hidden: !supportsSweep },
        ]}
      />
      {(saveLimits.error || saveCash.error || emergency.error) && (
        <ErrorPanel
          error={saveLimits.error || saveCash.error || emergency.error}
        />
      )}

      {activeTab === 'limits' && (
        <SubTabPanel idPrefix="risk-tabs" tabId="limits">
          <div className="three-column" style={{ marginBottom: 16 }}>
            <RiskGauge
              title="单股票仓位上限"
              value={form.max_symbol_pct}
              icon={<ShieldCheck size={18} />}
            />
            <RiskGauge
              title="总持仓暴露上限"
              value={form.max_total_exposure_pct}
              icon={<ShieldAlert size={18} />}
            />
            <RiskGauge
              title="日内回撤熔断"
              value={form.max_intraday_drawdown_pct}
              icon={<AlertTriangle size={18} />}
            />
          </div>
          {portfolio.error ? (
            <ErrorPanel
              title="暂时无法核对账户持仓与保护状态"
              error={portfolio.error}
              onRetry={() => portfolio.refetch()}
              retrying={portfolio.isFetching}
            />
          ) : (
            <>
              <SnapshotNotice snapshot={portfolio.data} />
              <ProtectionPanel snapshot={portfolio.data} />
            </>
          )}
          <div className="stack">
            <Card>
              <div className="form-section">
                <div className="form-section-title">
                  <div>
                    <h3>全局风险参数</h3>
                    <p>{accountLabel} · 仓位百分比按当前账户净值计算。</p>
                  </div>
                  <Button
                    disabled={saveLimits.isPending || hasLimitErrors}
                    onClick={() => {
                      if (hasLimitErrors) return
                      setLimitsNotice('')
                      saveLimits.mutate()
                    }}
                  >
                    {saveLimits.isPending ? (
                      <LoaderCircle className="spin" size={14} />
                    ) : (
                      <Save size={14} />
                    )}
                    {saveLimits.isPending ? '正在保存...' : '保存风控参数'}
                  </Button>
                </div>
                <div className="form-grid">
                  <RiskField
                    label="单只股票最大仓位 %"
                    keyName="max_symbol_pct"
                    form={form}
                    error={limitErrors.max_symbol_pct}
                    setForm={(next) => {
                      setLimitsNotice('')
                      setForm(next)
                    }}
                  />
                  <RiskField
                    label="总持仓最大暴露 %"
                    keyName="max_total_exposure_pct"
                    form={form}
                    error={limitErrors.max_total_exposure_pct}
                    setForm={(next) => {
                      setLimitsNotice('')
                      setForm(next)
                    }}
                  />
                  <RiskField
                    label="最大同时持仓只数"
                    keyName="max_positions"
                    form={form}
                    error={limitErrors.max_positions}
                    setForm={(next) => {
                      setLimitsNotice('')
                      setForm(next)
                    }}
                  />
                  <RiskField
                    label="单日最大亏损 %"
                    keyName="max_daily_loss_pct"
                    form={form}
                    error={limitErrors.max_daily_loss_pct}
                    setForm={(next) => {
                      setLimitsNotice('')
                      setForm(next)
                    }}
                  />
                  <RiskField
                    label="日内高点最大回撤 %"
                    keyName="max_intraday_drawdown_pct"
                    form={form}
                    error={limitErrors.max_intraday_drawdown_pct}
                    setForm={(next) => {
                      setLimitsNotice('')
                      setForm(next)
                    }}
                  />
                  <RiskField
                    label="行情过期阈值（秒）"
                    keyName="stale_data_seconds"
                    form={form}
                    error={limitErrors.stale_data_seconds}
                    setForm={(next) => {
                      setLimitsNotice('')
                      setForm(next)
                    }}
                  />
                </div>
                {limitsNotice && (
                  <Callout variant="success" role="status">
                    {limitsNotice}
                  </Callout>
                )}
              </div>
            </Card>
            <Card>
              <div className="card-header">
                <div>
                  <h2>紧急控制区</h2>
                  <p>
                    {accountLabel}
                    {active?.paper === false && ' · 会直接影响真实资金'}
                  </p>
                </div>
                <Bomb size={18} color="#ff647c" />
              </div>
              <div className="card-pad">
                <Callout variant="warning">
                  紧急平仓属于账户级处置：会先暂停交易引擎、取消全部未成交订单（包括手工订单和保护单），然后提交全部持仓的平仓请求。该操作需要输入确认短语进行二次确认。自动熔断不会执行这一步。
                </Callout>
                <Button
                  variant="danger"
                  style={{ width: '100%', marginTop: 18 }}
                  disabled={!active || emergency.isPending}
                  onClick={() => {
                    if (active?.control_context) {
                      setLiquidateError('')
                      setLiquidateOpen(true)
                    }
                  }}
                >
                  <Bomb size={16} />
                  {emergency.isPending ? '正在发送指令' : '紧急撤单并全部平仓'}
                </Button>
                {emergency.isSuccess &&
                  emergency.variables === active?.control_context && (
                    <Callout variant="warning" style={{ marginTop: 12 }}>
                      已发送平仓请求，成交与剩余持仓请查看处置记录。
                    </Callout>
                  )}
              </div>
            </Card>
          </div>
          <RiskActions />
        </SubTabPanel>
      )}

      {activeTab === 'cash' && supportsSweep && (
        <SubTabPanel idPrefix="risk-tabs" tabId="cash">
          <Card>
            <div className="form-section">
              <div className="form-section-title">
                <div>
                  <h3 className="section-heading-inline">
                    <Coins size={16} aria-hidden="true" />
                    闲置资金自动收益管理
                  </h3>
                  <p>{effectiveMode.copy.riskCashSweepSubtitle}</p>
                </div>
                <Button
                  disabled={saveCash.isPending || hasCashErrors}
                  onClick={() => {
                    setCashNotice('')
                    saveCash.mutate()
                  }}
                >
                  {saveCash.isPending ? (
                    <LoaderCircle className="spin" size={14} />
                  ) : (
                    <Save size={14} />
                  )}
                  {saveCash.isPending ? '正在保存...' : '保存现金管理设置'}
                </Button>
              </div>
              <div
                className="card-pad"
                style={{ display: 'flex', flexDirection: 'column', gap: 14 }}
              >
                <ToggleSwitch
                  label="启用自动现金管理"
                  hint={`开启后将按风控与现金阈值自动申赎 ${form.cash_sweep_symbol || 'SGOV'}`}
                  checked={form.cash_sweep_enabled}
                  disabled={!supportsSweep && !form.cash_sweep_enabled}
                  onChange={(checked) => {
                    setCashNotice('')
                    setForm({ ...form, cash_sweep_enabled: checked })
                  }}
                />
                <div className="form-grid-responsive">
                  <Field
                    label="现金管理标的 (默认 SGOV)"
                    error={cashErrors.cash_sweep_symbol}
                  >
                    <input
                      type="text"
                      maxLength={16}
                      aria-invalid={Boolean(cashErrors.cash_sweep_symbol)}
                      value={form.cash_sweep_symbol}
                      onChange={(e) => {
                        setCashNotice('')
                        setForm({
                          ...form,
                          cash_sweep_symbol: e.target.value
                            .toUpperCase()
                            .trim(),
                        })
                      }}
                      disabled={!form.cash_sweep_enabled}
                    />
                  </Field>
                  <Field
                    label="暂停自动买入至（北京时间，留空为不暂停）"
                    hint={pausedHint}
                  >
                    <input
                      type="datetime-local"
                      value={formatShanghaiDateTimeInput(
                        form.cash_sweep_paused_until,
                      )}
                      onChange={(e) => {
                        setCashNotice('')
                        setForm({
                          ...form,
                          cash_sweep_paused_until: parseShanghaiDateTimeInput(
                            e.target.value,
                          ),
                        })
                      }}
                      disabled={!form.cash_sweep_enabled}
                    />
                  </Field>
                  <Field
                    label="买入/赎回后冷却（分钟）"
                    error={cashErrors.cash_sweep_cooldown_minutes}
                  >
                    <input
                      type="number"
                      {...numberInputAttrs(
                        CASH_SWEEP_RULES.cash_sweep_cooldown_minutes,
                      )}
                      aria-invalid={Boolean(
                        cashErrors.cash_sweep_cooldown_minutes,
                      )}
                      value={form.cash_sweep_cooldown_minutes}
                      onChange={(e) => {
                        setCashNotice('')
                        setForm({
                          ...form,
                          cash_sweep_cooldown_minutes: Number(e.target.value),
                        })
                      }}
                      disabled={!form.cash_sweep_enabled}
                    />
                  </Field>
                  <Field
                    label="最小买入金额（USD）"
                    error={cashErrors.cash_sweep_min_trade_usd}
                  >
                    <input
                      type="number"
                      {...numberInputAttrs(
                        CASH_SWEEP_RULES.cash_sweep_min_trade_usd,
                      )}
                      aria-invalid={Boolean(
                        cashErrors.cash_sweep_min_trade_usd,
                      )}
                      value={form.cash_sweep_min_trade_usd}
                      onChange={(e) => {
                        setCashNotice('')
                        setForm({
                          ...form,
                          cash_sweep_min_trade_usd: Number(e.target.value),
                        })
                      }}
                      disabled={!form.cash_sweep_enabled}
                    />
                  </Field>
                  <Field
                    label="赎回缓冲超额 % (默认 2%)"
                    error={cashErrors.cash_sweep_buffer_pct}
                  >
                    <input
                      type="number"
                      {...numberInputAttrs(
                        CASH_SWEEP_RULES.cash_sweep_buffer_pct,
                      )}
                      aria-invalid={Boolean(cashErrors.cash_sweep_buffer_pct)}
                      value={form.cash_sweep_buffer_pct}
                      onChange={(e) => {
                        setCashNotice('')
                        setForm({
                          ...form,
                          cash_sweep_buffer_pct: Number(e.target.value),
                        })
                      }}
                      disabled={!form.cash_sweep_enabled}
                    />
                  </Field>
                </div>
                {cashNotice && (
                  <Callout variant="success" role="status">
                    {cashNotice}
                  </Callout>
                )}
                {sweepStatus.data && (
                  <Callout
                    variant={sweepCalloutVariant(sweepStatus.data.state)}
                  >
                    <strong>
                      当前执行状态：
                      {cashSweepStateLabel(sweepStatus.data.state)}
                    </strong>
                    ：{sweepStatus.data.reason}
                    {sweepStatus.data.until
                      ? `，至 ${formatTime(sweepStatus.data.until)}`
                      : ''}
                    ；最近一次资金轮动{' '}
                    {formatTime(sweepStatus.data.last_rotation_at)}
                  </Callout>
                )}
                <Callout variant="info">
                  冷却结束后，系统按可用现金和风控上限计算买入量。策略买单资金不足时，按现金缺口加{' '}
                  {form.cash_sweep_buffer_pct}%
                  缓冲估算赎回股数，等待成交和余额确认。暂停期间仅允许赎回。关闭后不再发起买卖，原持仓保留。
                </Callout>
                {sweepStatus.error && (
                  <ErrorPanel
                    error={sweepStatus.error}
                    onRetry={() => sweepStatus.refetch()}
                    retrying={sweepStatus.isFetching}
                  />
                )}
                {!!sweepStatus.data?.recent_orders?.length && (
                  <details>
                    <summary>现金管理最近委托及结果</summary>
                    {sweepStatus.data.recent_orders.map((row) => (
                      <p key={row.reference} className="field-hint">
                        {formatTime(row.created_at)} · {row.symbol}{' '}
                        {row.side === 'buy' ? '买入' : '赎回'}{' '}
                        {row.filled_qty ?? '—'} / {row.qty} 股 ·{' '}
                        {orderStatusLabel(row.status)}
                        {row.reason && ` · ${row.reason}`} · {row.reference}
                      </p>
                    ))}
                  </details>
                )}
              </div>
            </div>
          </Card>
        </SubTabPanel>
      )}

      <ConfirmDialog
        open={liquidateOpen}
        onClose={() => {
          if (!emergency.isPending) {
            setLiquidateOpen(false)
            setLiquidateError('')
          }
        }}
        onConfirm={() => {
          if (!active?.control_context) return
          setLiquidateError('')
          emergency.mutate(active.control_context)
        }}
        tier="critical"
        tone="danger"
        title="确认紧急撤单并全部平仓"
        badge={
          active
            ? {
                label: accountLabel,
                tone: active.paper ? 'info' : 'danger',
              }
            : undefined
        }
        description="该操作属于账户级紧急处置：会立即暂停交易引擎，撤销该账户下的全部开放委托（包括手工订单与止损止盈保护单），并提交全部持仓（包括手工持仓）的平仓请求。"
        confirmPhrase="确认平仓"
        confirmLabel="确认撤单并全部平仓"
        pendingLabel="正在发送指令..."
        pending={emergency.isPending}
        error={liquidateError}
        scopeItems={[
          {
            label: '目标账户',
            value: accountLabel,
          },
          {
            label: '影响范围',
            value:
              portfolio.data &&
              (portfolio.data.positions != null ||
                portfolio.data.orders != null)
                ? `${portfolio.data.positions?.length ?? 0} 个持仓 · ${portfolio.data.orders?.length ?? 0} 笔开放订单`
                : '全部持仓与开放订单（含手工）',
          },
        ]}
      />
    </>
  )
}

function RiskGauge({
  title,
  value,
  icon,
}: {
  title: string
  value: number
  icon: React.ReactNode
}) {
  const clamped = Math.max(0, Math.min(100, Number.isFinite(value) ? value : 0))
  return (
    <Card className="risk-gauge">
      <div className="stat-topline">
        <span>{title}</span>
        <span className="stat-icon">{icon}</span>
      </div>
      <div className="stat-value">{value}%</div>
      <div className="risk-bar">
        <span style={{ width: `${clamped}%` }} />
      </div>
    </Card>
  )
}
function RiskField({
  label,
  keyName,
  form,
  setForm,
  error,
}: {
  label: string
  keyName: RiskLimitFieldKey
  form: RiskSettings
  setForm: (value: RiskSettings) => void
  error?: string
}) {
  return (
    <Field label={label} error={error}>
      <input
        type="number"
        {...numberInputAttrs(RISK_LIMIT_RULES[keyName])}
        aria-invalid={Boolean(error)}
        value={form[keyName] as number}
        onChange={(e) =>
          setForm({ ...form, [keyName]: Number(e.target.value) })
        }
      />
    </Field>
  )
}
