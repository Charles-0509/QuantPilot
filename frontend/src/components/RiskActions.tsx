import { useQuery } from '@tanstack/react-query'
import { ShieldCheck } from 'lucide-react'
import { api, formatTime, number } from '../api'
import type {
  PortfolioSnapshot,
  ProtectionRow,
  RiskAction,
  RiskActionItem,
} from '../types'
import { Badge, Card, Empty, ErrorPanel, Loading } from './UI'
import { useWsAwareRefetchInterval } from './shellContext'

const KIND_LABELS: Record<RiskAction['kind'], string> = {
  circuit_breaker: '自动熔断',
  user_pause: '用户暂停',
  strategy_entries: '撤销策略入场单',
  account_cancel: '账户级紧急撤单',
  emergency_liquidate: '紧急全部平仓',
  single_order_cancel: '单笔撤单',
  single_position_close: '单标的平仓',
}

const SCOPE_LABELS: Record<RiskAction['scope'], string> = {
  entries: '只撤策略未成交入场单',
  strategy: '只撤指定策略入场单',
  account: '账户全部订单',
  order: '指定单笔订单',
  position: '指定单标的持仓',
}

const PROTECTION_LABELS: Record<
  ProtectionRow['status'],
  { label: string; tone: 'success' | 'danger' | 'warning' | 'neutral' }
> = {
  protected: { label: '保护有效', tone: 'success' },
  unprotected: { label: '保护不足', tone: 'danger' },
  over_protected: { label: '保护数量超过持仓', tone: 'danger' },
  not_configured: { label: '策略未设止损', tone: 'neutral' },
  engine_managed: { label: '期权由引擎管理', tone: 'neutral' },
  unknown: { label: '保护状态待核', tone: 'warning' },
}

export function ProtectionPanel({
  snapshot,
}: {
  snapshot?: PortfolioSnapshot
}) {
  if (!snapshot || snapshot.status !== 'ok' || !snapshot.protection?.length)
    return null
  const attention = (row: ProtectionRow) =>
    ['unprotected', 'over_protected', 'unknown'].includes(row.status)
  const rows = [...snapshot.protection].sort(
    (left, right) => Number(attention(right)) - Number(attention(left)),
  )
  const count = rows.filter(attention).length
  return (
    <Card className="protection-panel">
      <div className="card-header">
        <div>
          <h2>持仓保护核对</h2>
          <p>按策略统计止损覆盖 · {formatTime(snapshot.as_of)}</p>
        </div>
        <Badge tone={count ? 'warning' : 'neutral'}>
          {count ? `${count} 项需核查` : `${rows.length} 项已核对`}
        </Badge>
      </div>
      <div className="table-scroll">
        <table className="data-table">
          <thead>
            <tr>
              <th>代码</th>
              <th>策略</th>
              <th>持仓</th>
              <th>止损覆盖</th>
              <th>当前状态</th>
              <th>处理说明</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => {
              const label =
                PROTECTION_LABELS[row.status] || PROTECTION_LABELS.unknown
              return (
                <tr key={`${row.strategy_id}-${row.symbol}`}>
                  <td className="symbol-cell">{row.symbol}</td>
                  <td>{row.strategy_name || '历史策略'}</td>
                  <td>{row.owned_qty}</td>
                  <td>
                    {['unknown', 'engine_managed', 'not_configured'].includes(
                      row.status,
                    )
                      ? '—'
                      : row.protected_qty}
                  </td>
                  <td>
                    <Badge tone={label.tone}>
                      {row.review_required ? '价格越界待核' : label.label}
                    </Badge>
                  </td>
                  <td>
                    {row.message ||
                      (attention(row)
                        ? '需核对券商委托，暂缓该标的新增风险'
                        : '—')}
                    {row.quote_at && (
                      <p className="field-hint">
                        买一 {row.bid ?? '—'} · {formatTime(row.quote_at)}
                      </p>
                    )}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </Card>
  )
}

function orderLine(item: RiskActionItem) {
  return `${item.symbol} ${item.side === 'buy' ? '买' : '卖'} ${number(item.remaining_qty, 4)} · ${item.role_label} · ${item.order_id.slice(0, 8)}`
}

function RiskActionCard({ action }: { action: RiskAction }) {
  const details = action.details || {}
  const cancelled = [
    ...new Map(
      [...(details.initial_cancelled || []), ...(details.cancelled || [])].map(
        (item) => [item.order_id, item],
      ),
    ).values(),
  ]
  const kept = details.kept || []
  const protection = details.protection || []
  const pending = action.status === 'pending_reconciliation'
  return (
    <div className="risk-action" data-testid={`risk-action-${action.id}`}>
      <div className="risk-action-head">
        <div>
          <strong>{KIND_LABELS[action.kind] || action.kind}</strong> · #
          {action.id} · {formatTime(action.created_at)}
          <p className="field-hint">
            {action.reason} · 范围：{SCOPE_LABELS[action.scope] || action.scope}
          </p>
        </div>
        <Badge tone={pending ? 'warning' : 'success'}>
          {pending ? '待对账' : '已核对'}
        </Badge>
      </div>
      {details.note && <p className="field-hint">{details.note}</p>}
      {!!details.initial_snapshot?.protection?.length && (
        <details>
          <summary>
            查看首次核对 · {formatTime(details.initial_snapshot.observed_at)}
          </summary>
          {details.initial_snapshot.protection.map((row) => (
            <p key={`${row.strategy_id}-${row.symbol}`}>
              {row.symbol} · 持仓 {row.owned_qty} · 止损覆盖{' '}
              {row.status === 'unknown' ? '待核' : row.protected_qty}
            </p>
          ))}
        </details>
      )}
      <div className="risk-action-grid">
        <div>
          <h4>已撤销（{cancelled.length}）</h4>
          {cancelled.length ? (
            <ul>
              {cancelled.map((item) => (
                <li key={item.order_id}>{orderLine(item)}</li>
              ))}
            </ul>
          ) : (
            <p className="field-hint">无</p>
          )}
        </div>
        <div>
          <h4>核对时仍开放（{kept.length}）</h4>
          {kept.length ? (
            <ul>
              {kept.map((item) => (
                <li key={item.order_id}>{orderLine(item)}</li>
              ))}
            </ul>
          ) : (
            <p className="field-hint">无</p>
          )}
        </div>
        <div>
          <h4>持仓保护核对</h4>
          {protection.length ? (
            <ul>
              {protection.map((row) => (
                <li key={`${row.strategy_id}-${row.symbol}`}>
                  {row.symbol} 持仓 {number(row.owned_qty, 4)} / 止损覆盖{' '}
                  {row.status === 'unknown'
                    ? '—'
                    : number(row.protected_qty, 4)}{' '}
                  <Badge tone={PROTECTION_LABELS[row.status].tone}>
                    {PROTECTION_LABELS[row.status].label}
                  </Badge>
                </li>
              ))}
            </ul>
          ) : (
            <p className="field-hint">
              {!details.protection
                ? '该次处置未记录持仓明细'
                : '核对时没有策略持仓'}
            </p>
          )}
        </div>
      </div>
      {details.other_terminal?.map((item) => (
        <p key={item.order_id} className="field-hint">
          {item.symbol} · {item.order_id.slice(0, 8)} · 撤单核对时已
          {(
            { filled: '成交', rejected: '拒绝', expired: '到期' } as Record<
              string,
              string
            >
          )[item.status] || item.status}
        </p>
      ))}
      {pending && (
        <div className="warning-callout" style={{ marginTop: 10 }}>
          {details.unconfirmed?.length
            ? `以下订单终态待核 ${details.unconfirmed.map((id) => id.slice(0, 8)).join('、')}。`
            : details.still_open?.length
              ? `仍有 ${details.still_open.length} 张委托未确认撤销。`
              : ''}
          {details.protection_problems?.length
            ? `${details.protection_problems.length} 个持仓的保护待核对。`
            : ''}
          {details.errors && Object.keys(details.errors).length
            ? '部分请求尚未确认。'
            : ''}
          {action.kind === 'emergency_liquidate'
            ? '系统仅核对成交和剩余仓位，不会重复提交平仓。'
            : '系统将对照券商回报，只重试撤销原处置范围内的委托，不会新下订单。'}
        </div>
      )}
      {details.checks && details.checks.length > 1 && (
        <p className="field-hint">
          已核对 {details.checks.length} 次，最近{' '}
          {formatTime(details.checks[details.checks.length - 1].observed_at)}
        </p>
      )}
    </div>
  )
}

export default function RiskActions({ limit = 10 }: { limit?: number }) {
  const refetchInterval = useWsAwareRefetchInterval(15_000, false)
  const query = useQuery({
    queryKey: ['risk-actions', limit],
    queryFn: () => api<RiskAction[]>(`/api/risk/actions?limit=${limit}`),
    refetchInterval,
  })
  if (query.isLoading) return <Loading label="正在核对处置记录" />
  if (query.error) {
    return (
      <ErrorPanel
        error={query.error}
        onRetry={() => query.refetch()}
        retrying={query.isFetching}
      />
    )
  }
  const rows = Array.isArray(query.data) ? query.data : []
  const pending = rows.filter(
    (row) => row.status === 'pending_reconciliation',
  ).length
  return (
    <Card style={{ marginTop: 16 }}>
      <div className="card-header">
        <div>
          <h2>熔断与撤单记录</h2>
          <p>每次熔断、暂停或紧急撤单都记录撤了哪些单、哪些保护仍有效</p>
        </div>
        {pending ? (
          <Badge tone="warning">{pending} 项待对账</Badge>
        ) : (
          <ShieldCheck size={17} color="#42e6a4" />
        )}
      </div>
      {rows.length ? (
        <div className="card-pad stack">
          {rows.map((row) => (
            <RiskActionCard action={row} key={row.id} />
          ))}
        </div>
      ) : (
        <Empty
          title="还没有熔断或撤单记录"
          detail="自动熔断只撤销策略未成交的入场单，止损止盈和手工订单保持有效。"
        />
      )}
    </Card>
  )
}
