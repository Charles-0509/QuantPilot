import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
  Bomb,
  Coins,
  Save,
  ShieldAlert,
  ShieldCheck,
} from 'lucide-react'
import { api, formatTime } from '../api'
import type {
  CashSweepStatus,
  EngineStatus,
  PortfolioSnapshot,
  RiskSettings,
} from '../types'
import {
  Button,
  Card,
  ErrorPanel,
  Field,
  Loading,
  PageHeader,
} from '../components/UI'
import RiskActions, { ProtectionPanel } from '../components/RiskActions'
import { SnapshotNotice } from '../components/PortfolioPanels'

export default function Risk() {
  const client = useQueryClient()
  const engine = useQuery({
    queryKey: ['engine'],
    queryFn: () => api<EngineStatus>('/api/engine'),
    refetchInterval: 5000,
  })
  const portfolio = useQuery({
    queryKey: ['portfolio'],
    queryFn: () => api<PortfolioSnapshot>('/api/portfolio'),
    retry: false,
    refetchInterval: 10000,
  })
  const active =
    !engine.error &&
    engine.data?.control_context &&
    engine.data.broker &&
    engine.data.paper != null
      ? engine.data
      : null
  const accountLabel = active
    ? `${active.broker?.toUpperCase()} ${active.paper ? '模拟账户' : '真实账户'}`
    : '账户环境待核实'
  const supportsSweep = active?.broker === 'alpaca' && active.paper
  const query = useQuery({
    queryKey: ['risk-settings'],
    queryFn: () => api<RiskSettings>('/api/risk-settings'),
  })
  const sweepStatus = useQuery({
    queryKey: ['cash-sweep-status'],
    queryFn: () => api<CashSweepStatus>('/api/cash-sweep/status'),
    refetchInterval: 30000,
  })
  const [draft, setDraft] = useState<RiskSettings | null>(null)
  const form = draft ?? query.data ?? null
  const setForm = (next: RiskSettings) => setDraft(next)
  const save = useMutation({
    mutationFn: () =>
      api<RiskSettings>('/api/risk-settings', {
        method: 'PUT',
        body: JSON.stringify(form),
      }),
    onSuccess: () => {
      setDraft(null)
      client.invalidateQueries({ queryKey: ['risk-settings'] })
      client.invalidateQueries({ queryKey: ['cash-sweep-status'] })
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
    onSettled: () =>
      ['portfolio', 'engine', 'risk-actions'].forEach((key) =>
        client.invalidateQueries({ queryKey: [key] }),
      ),
  })
  if (query.error)
    return <ErrorPanel message={(query.error as Error).message} />
  if (query.isLoading || !form) return <Loading label="正在加载风险闸门" />

  return (
    <>
      <PageHeader
        eyebrow="RISK SENTINEL"
        title="风险中心"
        description="全局限制优先于策略设置。触发单日亏损或日内回撤阈值后，引擎停止新开仓，只撤销策略尚未成交的入场单；已有持仓的止损止盈单和你的手工订单保持有效。"
        actions={
          <Button disabled={save.isPending} onClick={() => save.mutate()}>
            <Save size={14} />
            保存风控与现金管理
          </Button>
        }
      />
      {(save.error || emergency.error) && (
        <ErrorPanel
          message={String((save.error || emergency.error) as Error)}
        />
      )}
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
        <ErrorPanel message={portfolio.error.message} />
      ) : (
        <>
          <SnapshotNotice snapshot={portfolio.data} />
          <ProtectionPanel snapshot={portfolio.data} />
        </>
      )}
      <div className="dashboard-grid">
        <Card>
          <div className="form-section">
            <div className="form-section-title">
              <div>
                <h3>全局风险参数</h3>
                <p>{accountLabel} · 仓位百分比按当前账户净值计算。</p>
              </div>
            </div>
            <div className="form-grid">
              <RiskField
                label="单只股票最大仓位 %"
                keyName="max_symbol_pct"
                form={form}
                setForm={setForm}
              />
              <RiskField
                label="总持仓最大暴露 %"
                keyName="max_total_exposure_pct"
                form={form}
                setForm={setForm}
              />
              <RiskField
                label="最大同时持仓只数"
                keyName="max_positions"
                form={form}
                setForm={setForm}
              />
              <RiskField
                label="单日最大亏损 %"
                keyName="max_daily_loss_pct"
                form={form}
                setForm={setForm}
              />
              <RiskField
                label="日内高点最大回撤 %"
                keyName="max_intraday_drawdown_pct"
                form={form}
                setForm={setForm}
              />
              <RiskField
                label="行情过期阈值（秒）"
                keyName="stale_data_seconds"
                form={form}
                setForm={setForm}
              />
            </div>
          </div>
        </Card>
        <Card>
          <div className="form-section">
            <div className="form-section-title">
              <div>
                <h3>
                  <Coins
                    size={18}
                    style={{
                      display: 'inline',
                      verticalAlign: 'middle',
                      marginRight: 6,
                      color: '#f59e0b',
                    }}
                  />
                  现金管理 · {form.cash_sweep_symbol}
                </h3>
                <p>
                  {supportsSweep
                    ? '仅使用已核实的可用现金和现金管理份额。手工持仓不用于自动赎回。'
                    : '仅支持 Alpaca 模拟账户。'}
                </p>
              </div>
            </div>
            <div
              className="card-pad"
              style={{ display: 'flex', flexDirection: 'column', gap: 14 }}
            >
              <label
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: 10,
                  cursor: 'pointer',
                }}
              >
                <input
                  type="checkbox"
                  checked={form.cash_sweep_enabled}
                  disabled={!supportsSweep && !form.cash_sweep_enabled}
                  onChange={(e) =>
                    setForm({ ...form, cash_sweep_enabled: e.target.checked })
                  }
                  style={{ width: 18, height: 18 }}
                />
                <span
                  style={{
                    fontWeight: 600,
                    color: form.cash_sweep_enabled ? '#42e6a4' : '#94a3b8',
                  }}
                >
                  {form.cash_sweep_enabled
                    ? '启用自动现金管理'
                    : '关闭自动现金管理'}
                </span>
              </label>
              <div className="form-grid">
                <Field label="现金管理标的 (默认 SGOV)">
                  <input
                    type="text"
                    value={form.cash_sweep_symbol}
                    onChange={(e) =>
                      setForm({
                        ...form,
                        cash_sweep_symbol: e.target.value.toUpperCase().trim(),
                      })
                    }
                    disabled={!form.cash_sweep_enabled}
                  />
                </Field>
                <Field label="暂停自动买入至（北京时间，留空为不暂停）">
                  <input
                    type="datetime-local"
                    value={toLocalInput(form.cash_sweep_paused_until)}
                    onChange={(e) =>
                      setForm({
                        ...form,
                        cash_sweep_paused_until: e.target.value
                          ? new Date(e.target.value).toISOString()
                          : null,
                      })
                    }
                    disabled={!form.cash_sweep_enabled}
                  />
                </Field>
                <Field label="买入/赎回后冷却（分钟）">
                  <input
                    type="number"
                    value={form.cash_sweep_cooldown_minutes}
                    onChange={(e) =>
                      setForm({
                        ...form,
                        cash_sweep_cooldown_minutes: Number(e.target.value),
                      })
                    }
                    disabled={!form.cash_sweep_enabled}
                  />
                </Field>
                <Field label="最小买入金额（USD）">
                  <input
                    type="number"
                    value={form.cash_sweep_min_trade_usd}
                    onChange={(e) =>
                      setForm({
                        ...form,
                        cash_sweep_min_trade_usd: Number(e.target.value),
                      })
                    }
                    disabled={!form.cash_sweep_enabled}
                  />
                </Field>
                <Field label="赎回缓冲超额 % (默认 2%)">
                  <input
                    type="number"
                    value={form.cash_sweep_buffer_pct}
                    onChange={(e) =>
                      setForm({
                        ...form,
                        cash_sweep_buffer_pct: Number(e.target.value),
                      })
                    }
                    disabled={!form.cash_sweep_enabled}
                  />
                </Field>
              </div>
              {sweepStatus.data && (
                <div
                  className={
                    sweepStatus.data.state === 'ready'
                      ? 'warning-callout'
                      : 'danger-callout'
                  }
                >
                  <strong>
                    当前执行状态：
                    {
                      (
                        {
                          disabled: '未启用',
                          paused: '已暂停',
                          cooldown: '冷却中',
                          ready: '可执行',
                        } as Record<string, string>
                      )[sweepStatus.data.state]
                    }
                  </strong>
                  ：{sweepStatus.data.reason}
                  {sweepStatus.data.until
                    ? `，至 ${formatTime(sweepStatus.data.until)}`
                    : ''}
                  ；最近一次资金轮动{' '}
                  {formatTime(sweepStatus.data.last_rotation_at)}
                </div>
              )}
              <div
                className="warning-callout"
                style={{ borderColor: 'rgba(245,158,11,.2)', color: '#cbd5e1' }}
              >
                冷却结束后，系统按可用现金和风控上限计算买入量。策略买单资金不足时，按现金缺口加{' '}
                {form.cash_sweep_buffer_pct}%
                缓冲估算赎回股数，等待成交和余额确认。暂停期间仅允许赎回。关闭后不再发起买卖，原持仓保留。
              </div>
              {sweepStatus.error && (
                <ErrorPanel message={sweepStatus.error.message} />
              )}
              {!!sweepStatus.data?.recent_orders?.length && (
                <details>
                  <summary>现金管理最近委托及结果</summary>
                  {sweepStatus.data.recent_orders.map((row) => (
                    <p key={row.reference} className="field-hint">
                      {formatTime(row.created_at)} · {row.symbol}{' '}
                      {row.side === 'buy' ? '买入' : '赎回'}{' '}
                      {row.filled_qty ?? '—'} / {row.qty} 股 · {row.status}
                      {row.reason && ` · ${row.reason}`} · {row.reference}
                    </p>
                  ))}
                </details>
              )}
            </div>
          </div>
        </Card>
        <Card style={{ gridColumn: '1 / -1' }}>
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
            <div className="warning-callout">
              紧急平仓属于账户级处置：会先暂停交易引擎、取消全部未成交订单（包括手工订单和保护单），然后提交全部持仓的平仓请求。该操作需要浏览器二次确认。自动熔断不会执行这一步。
            </div>
            <Button
              variant="danger"
              style={{ width: '100%', marginTop: 18 }}
              disabled={!active || emergency.isPending}
              onClick={() => {
                if (
                  active?.control_context &&
                  window.confirm(
                    `确认撤销 ${accountLabel} 的全部委托并平掉所有持仓，包括手工持仓？`,
                  )
                )
                  emergency.mutate(active.control_context)
              }}
            >
              <Bomb size={16} />
              {emergency.isPending ? '正在发送指令' : '紧急撤单并全部平仓'}
            </Button>
            {emergency.isSuccess &&
              emergency.variables === active?.control_context && (
                <div className="warning-callout">
                  已发送平仓请求，成交与剩余持仓请查看处置记录。
                </div>
              )}
          </div>
        </Card>
      </div>
      <RiskActions />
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
  return (
    <Card className="risk-gauge">
      <div className="stat-topline">
        <span>{title}</span>
        <span className="stat-icon">{icon}</span>
      </div>
      <div className="stat-value">{value}%</div>
      <div className="risk-bar">
        <span style={{ width: `${Math.min(100, value)}%` }} />
      </div>
    </Card>
  )
}
function RiskField({
  label,
  keyName,
  form,
  setForm,
}: {
  label: string
  keyName: keyof RiskSettings
  form: RiskSettings
  setForm: (value: RiskSettings) => void
}) {
  return (
    <Field label={label}>
      <input
        type="number"
        value={form[keyName] as number}
        onChange={(e) =>
          setForm({ ...form, [keyName]: Number(e.target.value) })
        }
      />
    </Field>
  )
}

function toLocalInput(value: string | null) {
  if (!value) return ''
  const date = new Date(value)
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000)
    .toISOString()
    .slice(0, 16)
}
