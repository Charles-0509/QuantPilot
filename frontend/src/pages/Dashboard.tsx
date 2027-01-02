import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import {
  Activity,
  CircleDollarSign,
  Landmark,
  Power,
  Radio,
  WalletCards,
} from 'lucide-react'
import { api, formatTime, money } from '../api'
import {
  actionLabel,
  actionTone,
  eventCategoryLabel,
  operationLabel,
  signalStatusLabel,
} from '../labels'
import { connectionPresentation, enginePresentation } from '../status'
import type { DashboardData, PortfolioOrder, PortfolioPosition } from '../types'
import {
  Badge,
  Callout,
  Card,
  Empty,
  ErrorPanel,
  Loading,
  PageHeader,
  StatCard,
} from '../components/UI'
import {
  OrdersTable,
  PositionsTable,
  SnapshotNotice,
} from '../components/PortfolioPanels'
import {
  CancelOrderDialog,
  ClosePositionDialog,
} from '../components/InlinePortfolioDialogs'
import { portfolioReady } from '../components/portfolioHelpers'
import ExecutionIncidents from '../components/ExecutionIncidents'
import { ProtectionPanel } from '../components/RiskActions'
import {
  resolveEffectiveTradingMode,
  useLiveBannerOverride,
  useTradingMode,
  useWsStatus,
  wsAwareRefetchInterval,
} from '../components/shellContext'

const EVENT_SEVERITIES = [
  { id: 'all', label: '全部级别' },
  { id: 'error', label: '错误' },
  { id: 'warning', label: '警告' },
  { id: 'info', label: '信息' },
] as const

type EventSeverityFilter = (typeof EVENT_SEVERITIES)[number]['id']

export default function Dashboard() {
  const wsStatus = useWsStatus()
  const [cancelOrderTarget, setCancelOrderTarget] = useState<{
    value: PortfolioOrder
    context: string | undefined
  } | null>(null)
  const [closePositionTarget, setClosePositionTarget] = useState<{
    value: PortfolioPosition
    context: string | undefined
  } | null>(null)
  const tradingMode = useTradingMode()
  const [severityFilter, setSeverityFilter] =
    useState<EventSeverityFilter>('all')
  const [categoryFilter, setCategoryFilter] = useState<string>('all')
  const query = useQuery({
    queryKey: ['dashboard'],
    queryFn: () => api<DashboardData>('/api/dashboard'),
    retry: false,
    refetchInterval: wsAwareRefetchInterval(wsStatus, 10_000, 60_000),
  })
  const validContext =
    !query.error && portfolioReady(query.data?.portfolio)
      ? query.data?.engine.control_context
      : undefined
  if (cancelOrderTarget && cancelOrderTarget.context !== validContext)
    setCancelOrderTarget(null)
  if (closePositionTarget && closePositionTarget.context !== validContext)
    setClosePositionTarget(null)
  const rawEvents = useMemo(
    () => query.data?.events ?? [],
    [query.data?.events],
  )
  const eventCategories = useMemo(
    () =>
      Array.from(
        new Set(
          rawEvents
            .map((item) => item.category?.trim().toLowerCase())
            .filter(Boolean),
        ),
      ),
    [rawEvents],
  )
  const filteredEvents = useMemo(
    () =>
      rawEvents.filter((event) => {
        const level = (event.level || '').toLowerCase()
        const category = (event.category || '').toLowerCase()
        if (severityFilter !== 'all' && level !== severityFilter) return false
        if (categoryFilter !== 'all' && category !== categoryFilter)
          return false
        return true
      }),
    [categoryFilter, rawEvents, severityFilter],
  )
  const effectiveMode = resolveEffectiveTradingMode(
    tradingMode,
    query.data?.connection.paper,
    query.data?.connection.broker,
    query.data?.connection.account_id,
  )
  useLiveBannerOverride(
    query.data?.connection.paper === false
      ? {
          isLive: true,
          broker: effectiveMode.broker,
          accountId:
            query.data.connection.account_id ?? effectiveMode.accountId,
        }
      : null,
  )
  if (query.isLoading) return <Loading label="正在同步券商账户" />
  if (query.error) {
    return (
      <ErrorPanel
        error={query.error}
        onRetry={() => query.refetch()}
        retrying={query.isFetching}
      />
    )
  }
  const data = query.data!
  const portfolio = data.portfolio
  const ready = portfolioReady(portfolio)
  const account = ready ? portfolio!.account! : null
  const connectionView = connectionPresentation(data.connection)
  const engineView = enginePresentation(data.engine)
  const clockKnown = typeof portfolio?.market_open === 'boolean'
  const marketOpen = Boolean(portfolio?.market_open)
  const dayChange = account?.day_change_pct ?? undefined
  const isUnconfigured = connectionView.state === 'unconfigured'
  const connectionDetail = data.connection.operation_issues?.length
    ? data.connection.operation_issues
        .map(
          (item) =>
            `${operationLabel(item.operation)} · ${formatTime(item.at)}`,
        )
        .join('，')
    : data.connection.retry_at
      ? `系统会自动恢复连接，下次重试：${formatTime(data.connection.retry_at)}。`
      : '系统会在后台自动重试，恢复后无需重新启动交易引擎。'
  const engineReason =
    engineView.operationalStatus === 'paused'
      ? data.engine.reason
      : data.engine.operational_reason || data.engine.reason

  return (
    <>
      <PageHeader
        eyebrow={effectiveMode.copy.dashboardEyebrow}
        title="量化交易控制台"
        description="集中查看当前券商账户、策略引擎、持仓、信号与系统健康状态。交易环境以当前账户标识为准。"
        actions={
          <Badge tone={marketOpen ? 'success' : 'neutral'}>
            {clockKnown
              ? marketOpen
                ? '美股交易中'
                : '美股已休市'
              : '市场状态未知'}
          </Badge>
        }
      />
      {isUnconfigured ? (
        <Card className="onboarding-card">
          <div className="onboarding-head">
            <span className="onboarding-badge">
              快速开始 · 3 步完成模拟盘配置
            </span>
            <h2>连接券商模拟账户，解锁行情与自动交易</h2>
            <p>
              应用和策略模板已经可以浏览；完成 Alpaca Paper 或 IBKR
              模拟连接即可查看行情、运行回测并交易。
            </p>
          </div>
          <div className="onboarding-steps">
            <div className="onboarding-step active">
              <strong>1. 连接模拟券商</strong>
              <p>在设置页填入 Alpaca Paper 密钥或连接 IBKR</p>
            </div>
            <div className="onboarding-step">
              <strong>2. 复制策略并回测</strong>
              <p>从策略库复制模板并在回测实验室验证</p>
            </div>
            <div className="onboarding-step">
              <strong>3. 启用策略并运行</strong>
              <p>确认风控后在自动交易页启动引擎</p>
            </div>
          </div>
          <div className="onboarding-actions">
            <Link
              to="/settings#broker-credentials"
              className="button button-primary"
            >
              配置券商连接 →
            </Link>
            <Link to="/strategies" className="button button-ghost">
              先浏览策略库
            </Link>
          </div>
        </Card>
      ) : (
        <>
          {connectionView.state !== 'connected' && (
            <Callout
              variant={connectionView.tone === 'danger' ? 'danger' : 'warning'}
              style={{ marginBottom: 16 }}
            >
              <strong>{connectionView.label}</strong>：
              {data.connection.message || '暂时无法确认券商连接状态'}。
              {connectionDetail}
            </Callout>
          )}
          <SnapshotNotice snapshot={portfolio} />
        </>
      )}
      <div className="stat-grid">
        <StatCard
          label="账户净值"
          value={account ? money(account.equity) : '—'}
          trend={dayChange}
          detail={account ? '相对上一交易日收盘净值' : '等待一致的券商快照'}
          icon={<Landmark size={18} />}
        />
        <StatCard
          label="可用购买力"
          value={account ? money(account.buying_power) : '—'}
          detail={account ? `现金 ${money(account.cash)}` : '账户数据暂不可用'}
          icon={<CircleDollarSign size={18} />}
        />
        <StatCard
          label="当前持仓"
          value={ready ? `${portfolio!.positions?.length || 0} 只` : '—'}
          detail={
            ready
              ? `未成交订单 ${portfolio!.orders?.length || 0} 笔 · 仓位 ${(account?.exposure_pct ?? 0).toFixed(1)}%`
              : '开放订单状态未知'
          }
          icon={<WalletCards size={18} />}
        />
        <StatCard
          label="交易引擎"
          value={engineView.label}
          detail={`${data.engine.enabled_strategies ?? 0} 个策略已启用 · ${engineReason || '等待操作'}`}
          icon={<Power size={18} />}
        />
      </div>
      {ready && portfolio?.risk_limits && (
        <p className="field-hint">
          全局单标的上限 {portfolio.risk_limits.max_symbol_pct}% · 风控计入敞口{' '}
          {account?.risk_exposure_pct?.toFixed(2) ?? '—'}% /{' '}
          {portfolio.risk_limits.max_total_exposure_pct}% · 现金管理
          {portfolio.risk_limits.cash_sweep_enabled ? '已开启' : '已关闭'}
        </p>
      )}
      <ProtectionPanel snapshot={portfolio} />
      <ExecutionIncidents incidents={data.engine.execution_incidents} />
      <div className="dashboard-grid">
        <div className="stack">
          <Card>
            <div className="card-header">
              <div>
                <h2>实时持仓矩阵</h2>
                <p>券商持仓与策略归属；手动或未归属数量单独列出</p>
              </div>
              <Radio size={17} color="#3df6de" />
            </div>
            <PositionsTable
              snapshot={portfolio}
              onClosePosition={(position) =>
                setClosePositionTarget({
                  value: position,
                  context: data.engine.control_context,
                })
              }
              actionsDisabled={!ready || !data.engine.control_context}
            />
          </Card>
          <Card>
            <div className="card-header">
              <div>
                <h2>开放订单</h2>
                <p>同一快照中的委托与保护单</p>
              </div>
            </div>
            <OrdersTable
              snapshot={portfolio}
              onCancelOrder={(order) =>
                setCancelOrderTarget({
                  value: order,
                  context: data.engine.control_context,
                })
              }
              actionsDisabled={!ready || !data.engine.control_context}
            />
          </Card>
          <Card>
            <div className="card-header">
              <div>
                <h2>最近成交</h2>
                <p>券商实际成交价，包含止损、止盈保护单的成交</p>
              </div>
            </div>
            {data.fills?.length ? (
              <div className="table-scroll" style={{ paddingTop: 12 }}>
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>成交时间</th>
                      <th>代码</th>
                      <th>方向</th>
                      <th>数量</th>
                      <th>成交价</th>
                      <th>类型</th>
                      <th>策略</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.fills.map((fill, index) => (
                      <tr key={`${fill.filled_at}-${fill.symbol}-${index}`}>
                        <td>
                          {formatTime(fill.filled_at)}
                          {fill.time_confirmed === false && (
                            <div className="field-hint">成交时间待核</div>
                          )}
                        </td>
                        <td className="symbol-cell">
                          <Link
                            className="symbol-link"
                            to={`/market?symbol=${encodeURIComponent(fill.symbol)}`}
                          >
                            {fill.symbol}
                          </Link>
                          {fill.order_id && (
                            <div className="field-hint" title={fill.order_id}>
                              #{fill.order_id.slice(0, 8)}
                            </div>
                          )}
                        </td>
                        <td>
                          <Badge
                            tone={fill.side === 'buy' ? 'success' : 'danger'}
                          >
                            {fill.side === 'buy' ? '买入' : '卖出'}
                          </Badge>
                        </td>
                        <td>
                          {fill.qty}
                          {fill.requested_qty != null &&
                            fill.qty < fill.requested_qty && (
                              <>
                                {' / '}
                                {fill.requested_qty}
                                <div className="field-hint">
                                  {['canceled', 'cancelled'].includes(
                                    fill.status || '',
                                  )
                                    ? '部分成交后撤单'
                                    : fill.status === 'expired'
                                      ? '部分成交后到期'
                                      : '部分成交'}
                                </div>
                              </>
                            )}
                        </td>
                        <td>{fill.price == null ? '—' : money(fill.price)}</td>
                        <td>{fill.label}</td>
                        <td>
                          {fill.strategy_id ? (
                            <>
                              <Link
                                className="strategy-inline-link"
                                to={`/performance?strategy=${fill.strategy_id}`}
                              >
                                {fill.strategy_name}
                              </Link>
                              <Link
                                className="field-hint strategy-sub-link"
                                to={`/strategies/${fill.strategy_id}`}
                              >
                                编辑
                              </Link>
                            </>
                          ) : (
                            fill.strategy_name
                          )}
                          {fill.account_confirmed === false && (
                            <div className="field-hint">历史账户待核</div>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <Empty title="暂无策略成交" />
            )}
          </Card>
          <Card>
            <div className="card-header">
              <div>
                <h2>最新策略信号</h2>
                <p>信号K线收盘价，实际成交价见“最近成交”</p>
              </div>
              <Activity size={17} color="#a775ff" />
            </div>
            {data.signals.length ? (
              <div className="table-scroll" style={{ paddingTop: 12 }}>
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>时间</th>
                      <th>代码</th>
                      <th>策略</th>
                      <th>动作</th>
                      <th>信号价</th>
                      <th>状态</th>
                      <th>原因</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.signals.map((signal, index) => (
                      <tr key={`${signal.created_at}-${index}`}>
                        <td>{formatTime(signal.created_at)}</td>
                        <td className="symbol-cell">
                          <Link
                            className="symbol-link"
                            to={`/market?symbol=${encodeURIComponent(signal.symbol)}`}
                          >
                            {signal.symbol}
                          </Link>
                        </td>
                        <td>
                          {signal.strategy_id ? (
                            <>
                              <Link
                                className="strategy-inline-link"
                                to={`/strategies/${signal.strategy_id}`}
                              >
                                {signal.strategy_name || '查看策略'}
                              </Link>
                              <Link
                                className="field-hint strategy-sub-link"
                                to={`/performance?strategy=${signal.strategy_id}`}
                              >
                                绩效
                              </Link>
                            </>
                          ) : (
                            signal.strategy_name || '—'
                          )}
                        </td>
                        <td>
                          <Badge tone={actionTone(signal.action)}>
                            {actionLabel(signal.action)}
                          </Badge>
                        </td>
                        <td>{money(signal.price)}</td>
                        <td>{signalStatusLabel(signal.status)}</td>
                        <td>{signal.reason}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <Empty
                title="尚未产生交易信号"
                detail="策略只会基于已经完成的K线触发，并使用唯一键避免重复下单。"
              />
            )}
          </Card>
        </div>
        <Card>
          <div className="card-header">
            <div>
              <h2>系统事件流</h2>
              <p>连接、风控、订单和引擎事件</p>
            </div>
            {wsStatus === 'connected' ? (
              <span className="system-pulse">
                <span /> LIVE
              </span>
            ) : wsStatus === 'reconnecting' ? (
              <span className="system-pulse system-pulse-reconnecting">
                <span /> 重连中
              </span>
            ) : (
              <span className="system-pulse system-pulse-offline">
                <span /> 离线
              </span>
            )}
          </div>
          {data.events.length ? (
            <>
              <div className="event-filter-bar">
                <div
                  className="filter-chip-group"
                  role="group"
                  aria-label="按事件级别筛选"
                >
                  {EVENT_SEVERITIES.map((item) => (
                    <button
                      key={item.id}
                      type="button"
                      className={`filter-chip ${severityFilter === item.id ? 'active' : ''}`}
                      aria-pressed={severityFilter === item.id}
                      onClick={() => setSeverityFilter(item.id)}
                    >
                      {item.label}
                    </button>
                  ))}
                </div>
                {eventCategories.length > 0 && (
                  <div
                    className="filter-chip-group"
                    role="group"
                    aria-label="按事件类别筛选"
                  >
                    <button
                      type="button"
                      className={`filter-chip ${categoryFilter === 'all' ? 'active' : ''}`}
                      aria-pressed={categoryFilter === 'all'}
                      onClick={() => setCategoryFilter('all')}
                    >
                      全部类别
                    </button>
                    {eventCategories.map((category) => (
                      <button
                        key={category}
                        type="button"
                        className={`filter-chip ${categoryFilter === category ? 'active' : ''}`}
                        aria-pressed={categoryFilter === category}
                        onClick={() => setCategoryFilter(category)}
                      >
                        {eventCategoryLabel(category)}
                      </button>
                    ))}
                  </div>
                )}
              </div>
              {filteredEvents.length ? (
                <div className="timeline">
                  {filteredEvents.map((event, index) => (
                    <div
                      className="timeline-item"
                      key={`${event.created_at}-${index}`}
                    >
                      <div className={`timeline-node ${event.level}`} />
                      <div className="timeline-content">
                        <strong>{event.message}</strong>
                        <p>
                          {eventCategoryLabel(event.category)} ·{' '}
                          {formatTime(event.created_at)}
                          {event.id && ` · #${event.id}`}
                        </p>
                      </div>
                    </div>
                  ))}
                </div>
              ) : (
                <Empty
                  title="没有符合筛选条件的事件"
                  detail="切换级别或类别筛选即可查看其他系统日志。"
                  action={
                    <button
                      type="button"
                      className="button button-ghost"
                      onClick={() => {
                        setSeverityFilter('all')
                        setCategoryFilter('all')
                      }}
                    >
                      重置筛选
                    </button>
                  }
                />
              )}
            </>
          ) : (
            <Empty
              title="事件流等待中"
              detail={`最后心跳：${formatTime(data.engine.last_heartbeat)}`}
            />
          )}
        </Card>
      </div>
      <CancelOrderDialog
        order={
          ready &&
          cancelOrderTarget?.context &&
          cancelOrderTarget.context === data.engine.control_context
            ? cancelOrderTarget.value
            : null
        }
        controlContext={cancelOrderTarget?.context}
        onClose={() => setCancelOrderTarget(null)}
      />
      <ClosePositionDialog
        position={
          ready &&
          closePositionTarget?.context &&
          closePositionTarget.context === data.engine.control_context
            ? closePositionTarget.value
            : null
        }
        controlContext={closePositionTarget?.context}
        onClose={() => setClosePositionTarget(null)}
      />
    </>
  )
}
