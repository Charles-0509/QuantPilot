import { Fragment } from 'react'
import { Link } from 'react-router-dom'
import { formatTime, money, number } from '../api'
import { orderStatusLabel, orderTypeLabel } from '../labels'
import type {
  PortfolioOrder,
  PortfolioPosition,
  PortfolioSnapshot,
} from '../types'
import { Badge, Button, Callout, Empty } from './UI'
import BrokerSetupGate from './BrokerSetupGate'
import { isUnconfiguredSnapshot, portfolioReady } from './portfolioHelpers'

export function SnapshotNotice({
  snapshot,
  unconfiguredMessage,
}: {
  snapshot?: PortfolioSnapshot
  unconfiguredMessage?: string
}) {
  if (!snapshot?.status) return null
  if (snapshot.status === 'ok') {
    return (
      <p className="field-hint">
        券商快照 {formatTime(snapshot.as_of)} · 来源{' '}
        {snapshot.source === 'ibkr' ? 'IBKR' : 'Alpaca'}
        {snapshot.snapshot_id && ` · #${snapshot.snapshot_id}`}
        {snapshot.checks?.length ? ` · ${snapshot.checks.join('；')}` : ''}
      </p>
    )
  }
  if (isUnconfiguredSnapshot(snapshot)) {
    return (
      <BrokerSetupGate
        variant="banner"
        description={
          unconfiguredMessage || '尚未配置券商连接，无法读取实时账户快照'
        }
        actionLabel="配置券商 →"
        style={{ marginBottom: 16 }}
      />
    )
  }
  return (
    <Callout
      variant={snapshot.status === 'suspect' ? 'warning' : 'danger'}
      style={{ marginBottom: 16 }}
    >
      <strong>
        {snapshot.status === 'suspect'
          ? '账户数据核对未通过，金额暂不显示'
          : '账户快照暂不可用'}
      </strong>
      ：
      {[...(snapshot.errors || []), ...(snapshot.checks || [])].join('；') ||
        '等待券商返回完整数据'}
    </Callout>
  )
}

export function PositionsTable({
  snapshot,
  onClosePosition,
  closingSymbol,
  actionsDisabled,
}: {
  snapshot?: PortfolioSnapshot
  onClosePosition?: (position: PortfolioPosition) => void
  closingSymbol?: string | null
  actionsDisabled?: boolean
}) {
  if (!portfolioReady(snapshot))
    return (
      <Empty
        title="持仓数据暂不可用"
        detail="系统未取得一致的券商快照，不会把缺失数据显示为零持仓。"
      />
    )
  const positions = snapshot!.positions || []
  if (!positions.length)
    return (
      <Empty
        title="暂时没有持仓"
        detail="启用策略并启动交易引擎后，新成交形成的持仓会显示在这里。"
      />
    )
  const snapshotBlocked = snapshot?.status !== 'ok'
  return (
    <div className="table-scroll" style={{ paddingTop: 12 }}>
      <table className="data-table">
        <thead>
          <tr>
            <th>代码</th>
            <th>数量</th>
            <th>归属</th>
            <th>成本价</th>
            <th>现价</th>
            <th>市值</th>
            <th>未实现盈亏</th>
            <th>今日</th>
            {onClosePosition && <th className="actions-col">操作</th>}
          </tr>
        </thead>
        <tbody>
          {positions.map((position) => (
            <tr key={position.symbol}>
              <td className="symbol-cell">
                <Link
                  className="symbol-link"
                  to={`/market?symbol=${encodeURIComponent(
                    position.instrument === 'option' && position.underlying
                      ? position.underlying
                      : position.symbol,
                  )}`}
                >
                  {position.symbol}
                </Link>
                {position.instrument === 'option' && (
                  <div className="field-hint">
                    {position.underlying}{' '}
                    {position.option_right === 'call' ? '看涨' : '看跌'}{' '}
                    {position.strike} · {position.expiration} 到期
                  </div>
                )}
                {position.qty < 0 && (
                  <div>
                    <Badge tone="warning">空头</Badge>
                  </div>
                )}
              </td>
              <td>
                {number(position.qty, 4)}
                {position.instrument === 'option' ? ' 张' : ''}
              </td>
              <td>
                {position.owners.length
                  ? position.owners.map((owner, index) => (
                      <Fragment key={`${owner.strategy_id}-${index}`}>
                        {index > 0 ? '；' : ''}
                        <Link
                          className="strategy-inline-link"
                          to={`/strategies/${owner.strategy_id}`}
                        >
                          {owner.strategy_name}
                        </Link>{' '}
                        {number(owner.qty, 4)}
                      </Fragment>
                    ))
                  : '—'}
                {!!position.cash_management_qty && (
                  <div className="field-hint">
                    现金管理 {number(position.cash_management_qty, 4)}
                  </div>
                )}
                {position.unattributed_qty > 0 && (
                  <div className="field-hint">
                    手动/未归属 {number(position.unattributed_qty, 4)}
                  </div>
                )}
              </td>
              <td>
                {position.avg_entry_price == null
                  ? '—'
                  : money(position.avg_entry_price)}
              </td>
              <td>
                {position.current_price == null
                  ? '—'
                  : money(position.current_price)}
              </td>
              <td>
                {money(position.market_value)}
                {position.exposure_pct != null && (
                  <div className="field-hint">
                    占净值 {position.exposure_pct.toFixed(2)}%
                  </div>
                )}
              </td>
              <td
                className={
                  position.unrealized_pl == null
                    ? ''
                    : position.unrealized_pl >= 0
                      ? 'positive'
                      : 'negative'
                }
              >
                {position.unrealized_pl == null
                  ? '—'
                  : money(position.unrealized_pl)}
                {position.unrealized_plpc != null &&
                  ` (${position.unrealized_plpc.toFixed(2)}%)`}
              </td>
              <td
                className={
                  position.change_today_pct == null
                    ? ''
                    : position.change_today_pct >= 0
                      ? 'positive'
                      : 'negative'
                }
              >
                {position.change_today_pct == null
                  ? '—'
                  : `${position.change_today_pct.toFixed(2)}%`}
              </td>
              {onClosePosition && (
                <td className="actions-col">
                  <Button
                    type="button"
                    variant="ghost"
                    className="table-action-btn"
                    aria-label={`平仓 ${position.symbol}`}
                    disabled={
                      Boolean(actionsDisabled) ||
                      snapshotBlocked ||
                      closingSymbol === position.symbol
                    }
                    onClick={() => onClosePosition(position)}
                  >
                    平仓
                  </Button>
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export function OrdersTable({
  snapshot,
  onCancelOrder,
  cancellingOrderId,
  actionsDisabled,
}: {
  snapshot?: PortfolioSnapshot
  onCancelOrder?: (order: PortfolioOrder) => void
  cancellingOrderId?: string | null
  actionsDisabled?: boolean
}) {
  if (!portfolioReady(snapshot))
    return <Empty title="开放订单状态未知" detail="等待一致的券商快照。" />
  const orders = snapshot!.orders || []
  if (!orders.length) return <Empty title="没有开放订单" />
  const snapshotBlocked = snapshot?.status !== 'ok'
  return (
    <div className="table-scroll">
      <table className="data-table">
        <thead>
          <tr>
            <th>代码</th>
            <th>方向</th>
            <th>类型</th>
            <th>数量</th>
            <th>价格</th>
            <th>状态</th>
            <th>策略</th>
            <th>提交时间</th>
            {onCancelOrder && <th className="actions-col">操作</th>}
          </tr>
        </thead>
        <tbody>
          {orders.map((order) => (
            <tr key={order.id}>
              <td className="symbol-cell">
                <Link
                  className="symbol-link"
                  to={`/market?symbol=${encodeURIComponent(order.symbol)}`}
                >
                  {order.symbol}
                </Link>
              </td>
              <td>
                <Badge tone={order.side === 'buy' ? 'success' : 'warning'}>
                  {order.side === 'buy' ? '买入' : '卖出'}
                </Badge>
              </td>
              <td>
                {orderTypeLabel(order.type)}
                {order.parent_order_id || order.purpose === 'protective'
                  ? ' · 保护单'
                  : ''}
                <div className="field-hint" title={order.id}>
                  #{order.id.slice(0, 8)}
                </div>
              </td>
              <td>
                {order.qty ?? '—'}
                {Number(order.filled_qty) > 0
                  ? ` (已成交 ${order.filled_qty})`
                  : ''}
              </td>
              <td>
                {order.limit_price
                  ? `限价 ${money(order.limit_price)}`
                  : order.stop_price
                    ? `止损 ${money(order.stop_price)}`
                    : '市价'}
              </td>
              <td>{orderStatusLabel(order.status)}</td>
              <td>
                {order.strategy_id ? (
                  <Link
                    className="strategy-inline-link"
                    to={`/strategies/${order.strategy_id}`}
                  >
                    {order.strategy_name || order.strategy_id}
                  </Link>
                ) : (
                  order.strategy_name || '手动/未归属'
                )}
              </td>
              <td>{formatTime(order.submitted_at)}</td>
              {onCancelOrder && (
                <td className="actions-col">
                  <Button
                    type="button"
                    variant="ghost"
                    className="table-action-btn"
                    aria-label={`撤单 ${order.symbol}`}
                    disabled={
                      Boolean(actionsDisabled) ||
                      snapshotBlocked ||
                      cancellingOrderId === order.id
                    }
                    onClick={() => onCancelOrder(order)}
                  >
                    撤单
                  </Button>
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
