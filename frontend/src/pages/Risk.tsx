import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Bomb, Coins, LoaderCircle, Save, ShieldAlert, ShieldCheck } from 'lucide-react'
import { api, formatTime } from '../api'
import { cashSweepStateLabel, orderStatusLabel } from '../labels'
import { formatErrorMessage } from '../errors'
import type { CashSweepStatus, EngineStatus, PortfolioSnapshot, RiskSettings } from '../types'
import { Button, Callout, Card, ErrorPanel, Field, Loading, PageHeader, ToggleSwitch, type CalloutVariant } from '../components/UI'
import ConfirmDialog from '../components/ConfirmDialog'
import { useToast } from '../components/Toast'
import RiskActions, { ProtectionPanel } from '../components/RiskActions'
import { SnapshotNotice } from '../components/PortfolioPanels'

export default function Risk() {
  const client = useQueryClient()
  const toast = useToast()
  const engine = useQuery({ queryKey: ['engine'], queryFn: () => api<EngineStatus>('/api/engine'), refetchInterval: 5000 })
  const portfolio = useQuery({ queryKey: ['portfolio'], queryFn: () => api<PortfolioSnapshot>('/api/portfolio'), retry: false, refetchInterval: 10000 })
  const active = !engine.error && engine.data?.control_context && engine.data.broker && engine.data.paper != null ? engine.data : null
  const accountLabel = active ? `${active.broker?.toUpperCase()} ${active.paper ? '模拟账户' : '真实账户'}` : '账户环境待核实'
  const supportsSweep = active?.broker === 'alpaca' && active.paper
  const query = useQuery({ queryKey: ['risk-settings'], queryFn: () => api<RiskSettings>('/api/risk-settings') })
  const sweepStatus = useQuery({ queryKey: ['cash-sweep-status'], queryFn: () => api<CashSweepStatus>('/api/cash-sweep/status'), refetchInterval: 30000 })
  const [form, setForm] = useState<RiskSettings | null>(null)
  const [liquidateOpen, setLiquidateOpen] = useState(false)
  const [liquidateError, setLiquidateError] = useState('')
  const [dirty, setDirty] = useState(false)
  useEffect(() => {
    if (query.data && !dirty) {
      setForm(query.data)
    }
  }, [query.data, dirty])
  const updateForm = (next: RiskSettings) => {
    setForm(next)
    setDirty(true)
  }
  const save = useMutation({
    mutationFn: () => api<RiskSettings>('/api/risk-settings', { method: 'PUT', body: JSON.stringify(form) }),
    onSuccess: (saved) => {
      setForm(saved)
      setDirty(false)
      client.setQueryData(['risk-settings'], saved)
      client.invalidateQueries({ queryKey: ['risk-settings'] })
      client.invalidateQueries({ queryKey: ['cash-sweep-status'] })
      toast.success('风控与现金管理设置已保存')
    },
    onError: (err) => {
      toast.error(formatErrorMessage(err, '保存风控设置失败'))
    },
  })
  const emergency = useMutation({
    mutationFn: (context: string) => api('/api/engine/emergency-liquidate', {
      method: 'POST', body: JSON.stringify({ reason: '用户从风险中心触发紧急平仓', confirm_account_scope: true, control_context: context }),
    }),
    onError: (err) => {
      toast.error(formatErrorMessage(err, '紧急平仓指令发送失败'))
    },
    onSettled: () => ['portfolio', 'engine', 'risk-actions'].forEach(key => client.invalidateQueries({ queryKey: [key] })),
  })
  if (query.error) {
    return (
      <ErrorPanel
        title="暂时无法加载风险闸门"
        error={query.error}
        onRetry={() => query.refetch()}
        retrying={query.isFetching}
        secondaryAction={{ label: '返回总览', to: '/' }}
      />
    )
  }
  if (query.isLoading || !form) return <Loading label="正在加载风险闸门" />

  const sweepCalloutVariant = (state: CashSweepStatus['state']): CalloutVariant => {
    if (state === 'ready') return 'success'
    if (state === 'disabled') return 'info'
    return 'warning'
  }

  return <>
    <PageHeader
      eyebrow="RISK SENTINEL"
      title="风险中心"
      description="全局限制优先于策略设置。触发单日亏损或日内回撤阈值后，引擎停止新开仓，只撤销策略尚未成交的入场单；已有持仓的止损止盈单和你的手工订单保持有效。"
      actions={
        <Button disabled={save.isPending} onClick={() => save.mutate()}>
          {save.isPending ? <LoaderCircle className="spin" size={14} /> : <Save size={14} />}
          {save.isPending ? '正在保存...' : '保存风控与现金管理'}
        </Button>
      }
    />
    {(save.error || emergency.error) && <ErrorPanel error={save.error || emergency.error} />}
    <div className="three-column" style={{ marginBottom: 16 }}>
      <RiskGauge title="单股票仓位上限" value={form.max_symbol_pct} icon={<ShieldCheck size={18} />} />
      <RiskGauge title="总持仓暴露上限" value={form.max_total_exposure_pct} icon={<ShieldAlert size={18} />} />
      <RiskGauge title="日内回撤熔断" value={form.max_intraday_drawdown_pct} icon={<AlertTriangle size={18} />} />
    </div>
    {portfolio.error ? <ErrorPanel error={portfolio.error} onRetry={() => portfolio.refetch()} retrying={portfolio.isFetching} /> : <>
      <SnapshotNotice snapshot={portfolio.data} />
      <ProtectionPanel snapshot={portfolio.data} />
    </>}
    <div className="dashboard-grid">
      <Card>
        <div className="form-section"><div className="form-section-title"><div><h3>全局风险参数</h3><p>{accountLabel} · 仓位百分比按当前账户净值计算。</p></div></div>
          <div className="form-grid">
            <RiskField label="单只股票最大仓位 %" keyName="max_symbol_pct" form={form} setForm={updateForm} />
            <RiskField label="总持仓最大暴露 %" keyName="max_total_exposure_pct" form={form} setForm={updateForm} />
            <RiskField label="最大同时持仓只数" keyName="max_positions" form={form} setForm={updateForm} />
            <RiskField label="单日最大亏损 %" keyName="max_daily_loss_pct" form={form} setForm={updateForm} />
            <RiskField label="日内高点最大回撤 %" keyName="max_intraday_drawdown_pct" form={form} setForm={updateForm} />
            <RiskField label="行情过期阈值（秒）" keyName="stale_data_seconds" form={form} setForm={updateForm} />
          </div>
        </div>
      </Card>
      <Card>
        <div className="form-section">
          <div className="form-section-title">
            <div>
              <h3><Coins size={18} style={{ display: 'inline', verticalAlign: 'middle', marginRight: 6, color: '#f59e0b' }} />现金管理 · {form.cash_sweep_symbol}</h3>
              <p>{supportsSweep ? '仅使用已核实的可用现金和现金管理份额。手工持仓不用于自动赎回。' : '仅支持 Alpaca 模拟账户。'}</p>
            </div>
          </div>
          <div className="card-pad" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <ToggleSwitch
              label="启用自动现金管理"
              hint={`开启后将按风控与现金阈值自动申赎 ${form.cash_sweep_symbol || 'SGOV'}`}
              checked={form.cash_sweep_enabled}
              disabled={!supportsSweep && !form.cash_sweep_enabled}
              onChange={(checked) => updateForm({ ...form, cash_sweep_enabled: checked })}
            />
            <div className="form-grid">
              <Field label="现金管理标的 (默认 SGOV)">
                <input
                  type="text"
                  value={form.cash_sweep_symbol}
                  onChange={(e) => updateForm({ ...form, cash_sweep_symbol: e.target.value.toUpperCase().trim() })}
                  disabled={!form.cash_sweep_enabled}
                />
              </Field>
              <Field label="暂停自动买入至（北京时间，留空为不暂停）">
                <input
                  type="datetime-local"
                  value={toLocalInput(form.cash_sweep_paused_until)}
                  onChange={(e) => updateForm({ ...form, cash_sweep_paused_until: e.target.value ? new Date(e.target.value).toISOString() : null })}
                  disabled={!form.cash_sweep_enabled}
                />
              </Field>
              <Field label="买入/赎回后冷却（分钟）">
                <input type="number" value={form.cash_sweep_cooldown_minutes} onChange={(e) => updateForm({ ...form, cash_sweep_cooldown_minutes: Number(e.target.value) })} disabled={!form.cash_sweep_enabled} />
              </Field>
              <Field label="最小买入金额（USD）">
                <input type="number" value={form.cash_sweep_min_trade_usd} onChange={(e) => updateForm({ ...form, cash_sweep_min_trade_usd: Number(e.target.value) })} disabled={!form.cash_sweep_enabled} />
              </Field>
              <Field label="赎回缓冲超额 % (默认 2%)">
                <input
                  type="number"
                  value={form.cash_sweep_buffer_pct}
                  onChange={(e) => updateForm({ ...form, cash_sweep_buffer_pct: Number(e.target.value) })}
                  disabled={!form.cash_sweep_enabled}
                />
              </Field>
            </div>
            {sweepStatus.data && <Callout variant={sweepCalloutVariant(sweepStatus.data.state)}>
              <strong>当前执行状态：{cashSweepStateLabel(sweepStatus.data.state)}</strong>
              ：{sweepStatus.data.reason}{sweepStatus.data.until ? `，至 ${formatTime(sweepStatus.data.until)}` : ''}；最近一次资金轮动 {formatTime(sweepStatus.data.last_rotation_at)}
            </Callout>}
            <Callout variant="info">
              冷却结束后，系统按可用现金和风控上限计算买入量。策略买单资金不足时，按现金缺口加 {form.cash_sweep_buffer_pct}% 缓冲估算赎回股数，等待成交和余额确认。暂停期间仅允许赎回。关闭后不再发起买卖，原持仓保留。
            </Callout>
            {sweepStatus.error && <ErrorPanel error={sweepStatus.error} onRetry={() => sweepStatus.refetch()} retrying={sweepStatus.isFetching} />}
            {!!sweepStatus.data?.recent_orders?.length && <details>
              <summary>现金管理最近委托及结果</summary>
              {sweepStatus.data.recent_orders.map(row => <p key={row.reference} className="field-hint">
                {formatTime(row.created_at)} · {row.symbol} {row.side === 'buy' ? '买入' : '赎回'} {row.filled_qty ?? '—'} / {row.qty} 股 · {orderStatusLabel(row.status)}
                {row.reason && ` · ${row.reason}`} · {row.reference}
              </p>)}
            </details>}
          </div>
        </div>
      </Card>
      <Card style={{ gridColumn: '1 / -1' }}>
        <div className="card-header"><div><h2>紧急控制区</h2><p>{accountLabel}{active?.paper === false && ' · 会直接影响真实资金'}</p></div><Bomb size={18} color="#ff647c" /></div>
        <div className="card-pad">
          <Callout variant="warning">紧急平仓属于账户级处置：会先暂停交易引擎、取消全部未成交订单（包括手工订单和保护单），然后提交全部持仓的平仓请求。该操作需要输入确认短语进行二次确认。自动熔断不会执行这一步。</Callout>
          <Button variant="danger" style={{ width: '100%', marginTop: 18 }} disabled={!active || emergency.isPending}
            onClick={() => { if (active?.control_context) { setLiquidateError(''); setLiquidateOpen(true) } }}>
            <Bomb size={16} />{emergency.isPending ? '正在发送指令' : '紧急撤单并全部平仓'}</Button>
          {emergency.isSuccess && emergency.variables === active?.control_context && <Callout variant="info" role="status" style={{ marginTop: 12 }}>已发送平仓请求，成交与剩余持仓请查看处置记录。</Callout>}
        </div>
      </Card>
    </div>
    <RiskActions />
    <ConfirmDialog
      open={liquidateOpen}
      onClose={() => { if (!emergency.isPending) { setLiquidateOpen(false); setLiquidateError('') } }}
      onConfirm={() => {
        if (!active?.control_context) return
        setLiquidateError('')
        emergency.mutate(active.control_context, {
          onSuccess: () => setLiquidateOpen(false),
          onError: (err) => setLiquidateError((err as Error).message || '紧急平仓请求失败，请稍后重试'),
        })
      }}
      tier="critical"
      tone="danger"
      title="确认紧急撤单并全部平仓"
      badge={active ? {
        label: accountLabel,
        tone: active.paper ? 'info' : 'danger',
      } : undefined}
      description="此操作将立即暂停交易引擎、撤销该账户下的全部开放订单（包括手工订单和保护单），并提交全部持仓（含手工持仓）的平仓请求，且无法撤销。"
      scopeItems={[
        {
          label: '目标账户',
          value: accountLabel,
        },
        {
          label: '影响范围',
          value: portfolio.data && (portfolio.data.positions != null || portfolio.data.orders != null)
            ? `${portfolio.data.positions?.length ?? 0} 个持仓 · ${portfolio.data.orders?.length ?? 0} 笔开放订单`
            : '全部持仓与开放订单（含手工）',
        },
      ]}
      confirmPhrase="确认平仓"
      confirmLabel="确认撤单并全部平仓"
      pendingLabel="正在发送平仓指令..."
      pending={emergency.isPending}
      error={liquidateError}
    />
  </>
}

function RiskGauge({ title, value, icon }: { title: string; value: number; icon: React.ReactNode }) {
  return <Card className="risk-gauge"><div className="stat-topline"><span>{title}</span><span className="stat-icon">{icon}</span></div><div className="stat-value">{value}%</div><div className="risk-bar"><span style={{ width: `${Math.min(100, value)}%` }} /></div></Card>
}
function RiskField({ label, keyName, form, setForm }: { label: string; keyName: keyof RiskSettings; form: RiskSettings; setForm: (value: RiskSettings) => void }) {
  return <Field label={label}><input type="number" value={form[keyName] as number} onChange={(e) => setForm({ ...form, [keyName]: Number(e.target.value) })} /></Field>
}

function toLocalInput(value: string | null) {
  if (!value) return ''
  const date = new Date(value)
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16)
}
