import { useQuery } from '@tanstack/react-query'
import { ShieldCheck } from 'lucide-react'
import { api, formatTime, number } from '../api'
import type { ProtectionRow, RiskAction, RiskActionItem } from '../types'
import { Badge, Card, Empty } from './UI'

const KIND_LABELS: Record<RiskAction['kind'], string> = {
  circuit_breaker: '自动熔断',
  user_pause: '用户暂停',
  strategy_entries: '撤销策略入场单',
  account_cancel: '账户级紧急撤单',
  emergency_liquidate: '紧急全部平仓',
}

const SCOPE_LABELS: Record<RiskAction['scope'], string> = {
  entries: '只撤策略未成交入场单',
  strategy: '只撤指定策略入场单',
  account: '账户全部订单',
}

const PROTECTION_LABELS: Record<ProtectionRow['status'], { label: string; tone: 'success' | 'danger' | 'warning' | 'neutral' }> = {
  protected: { label: '保护有效', tone: 'success' },
  unprotected: { label: '保护不足', tone: 'danger' },
  over_protected: { label: '保护数量超过持仓', tone: 'danger' },
  not_configured: { label: '策略未设止损', tone: 'neutral' },
  engine_managed: { label: '期权由引擎管理', tone: 'neutral' },
}

function orderLine(item: RiskActionItem) {
  return `${item.symbol} ${item.side === 'buy' ? '买' : '卖'} ${number(item.remaining_qty, 4)} · ${item.role_label} · ${item.order_id.slice(0, 8)}`
}

export function RiskActionCard({ action }: { action: RiskAction }) {
  const details = action.details || {}
  const cancelled = details.initial_cancelled?.length ? details.initial_cancelled : details.cancelled || []
  const kept = details.kept || []
  const protection = details.protection || []
  const pending = action.status === 'pending_reconciliation'
  return <div className="risk-action" data-testid={`risk-action-${action.id}`}>
    <div className="risk-action-head">
      <div><strong>{KIND_LABELS[action.kind] || action.kind}</strong> · {formatTime(action.created_at)}
        <p className="field-hint">{action.reason} · 范围：{SCOPE_LABELS[action.scope] || action.scope}</p></div>
      <Badge tone={pending ? 'warning' : 'success'}>{pending ? '待对账' : '已核对'}</Badge>
    </div>
    {details.note && <p className="field-hint">{details.note}</p>}
    <div className="risk-action-grid">
      <div><h4>已撤销（{cancelled.length}）</h4>{cancelled.length ? <ul>{cancelled.map((item) => <li key={item.order_id}>{orderLine(item)}</li>)}</ul> : <p className="field-hint">无</p>}</div>
      <div><h4>仍有效（{kept.length}）</h4>{kept.length ? <ul>{kept.map((item) => <li key={item.order_id}>{orderLine(item)}</li>)}</ul> : <p className="field-hint">无</p>}</div>
      <div><h4>持仓保护核对</h4>{protection.length ? <ul>{protection.map((row) => <li key={`${row.strategy_id}-${row.symbol}`}>
        {row.symbol} 持仓 {number(row.owned_qty, 4)} / 止损覆盖 {number(row.protected_qty, 4)} <Badge tone={PROTECTION_LABELS[row.status].tone}>{PROTECTION_LABELS[row.status].label}</Badge></li>)}</ul> : <p className="field-hint">没有策略持仓</p>}</div>
    </div>
    {pending && <div className="warning-callout" style={{ marginTop: 10 }}>
      {details.still_open?.length ? `仍有 ${details.still_open.length} 张入场单未确认撤销；` : ''}
      {details.protection_problems?.length ? `${details.protection_problems.length} 个持仓的保护数量与持仓不符；` : ''}
      {details.errors && Object.keys(details.errors).length ? '部分撤单请求没有收到确认；' : ''}
      系统会在每次对账时以券商状态为准重新核对，只重试撤销原来的入场单，不会新下订单。
    </div>}
    {details.checks && details.checks.length > 1 && <p className="field-hint">已核对 {details.checks.length} 次，最近 {formatTime(details.checks[details.checks.length - 1].observed_at)}</p>}
  </div>
}

export default function RiskActions({ limit = 10 }: { limit?: number }) {
  const query = useQuery({ queryKey: ['risk-actions'], queryFn: () => api<RiskAction[]>(`/api/risk/actions?limit=${limit}`), refetchInterval: 15000 })
  const rows = Array.isArray(query.data) ? query.data : []
  const pending = rows.filter((row) => row.status === 'pending_reconciliation').length
  return <Card style={{ marginTop: 16 } as any}>
    <div className="card-header"><div><h2>熔断与撤单记录</h2><p>每次熔断、暂停或紧急撤单都记录撤了哪些单、哪些保护仍有效</p></div>
      {pending ? <Badge tone="warning">{pending} 项待对账</Badge> : <ShieldCheck size={17} color="#42e6a4" />}</div>
    {rows.length ? <div className="card-pad stack">{rows.map((row) => <RiskActionCard action={row} key={row.id} />)}</div>
      : <Empty title="还没有熔断或撤单记录" detail="自动熔断只撤销策略未成交的入场单，止损止盈和手工订单保持有效。" />}
  </Card>
}
