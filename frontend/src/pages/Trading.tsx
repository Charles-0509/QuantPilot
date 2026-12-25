import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import {
  AlertOctagon,
  Bot,
  CheckCircle,
  Pause,
  Play,
  RefreshCw,
  ShieldAlert,
  XCircle,
} from 'lucide-react'
import { api, formatTime, money } from '../api'
import { formatErrorMessage } from '../errors'
import {
  actionLabel,
  actionTone,
  signalStatusLabel,
  timeframeLabel,
} from '../labels'
import { enginePresentation } from '../status'
import type {
  ConnectionStatus,
  EngineStatus,
  EvaluationHealth,
  PortfolioOrder,
  PortfolioSnapshot,
  Strategy,
} from '../types'
import BrokerSetupGate from '../components/BrokerSetupGate'
import { OrdersTable, SnapshotNotice } from '../components/PortfolioPanels'
import { isUnconfiguredSnapshot } from '../components/portfolioHelpers'
import {
  CancelOrderDialog,
  CancelStrategyEntriesDialog,
} from '../components/InlinePortfolioDialogs'
import {
  Badge,
  Button,
  Card,
  Empty,
  ErrorPanel,
  Loading,
  PageHeader,
} from '../components/UI'
import ConfirmDialog from '../components/ConfirmDialog'
import ExecutionIncidents from '../components/ExecutionIncidents'
import LiveAccountBanner from '../components/LiveAccountBanner'
import RiskActions, { ProtectionPanel } from '../components/RiskActions'
import { useWsAwareRefetchInterval } from '../components/shellContext'
import {
  resolveEffectiveTradingMode,
  useTradingMode,
} from '../components/shellContext'
import TableToolbar from '../components/TableToolbar'
import { downloadCsv } from '../utils/csv'

export default function Trading() {
  const [searchParams] = useSearchParams()
  const linkedStrategy = searchParams.get('strategy') || ''
  const client = useQueryClient()
  const engineInterval = useWsAwareRefetchInterval(5000, 60_000)
  const signalsInterval = useWsAwareRefetchInterval(8000, false)
  const portfolioInterval = useWsAwareRefetchInterval(8000, 60_000)
  const tradingMode = useTradingMode()
  const connection = useQuery({
    queryKey: ['connection'],
    queryFn: () => api<ConnectionStatus>('/api/connection'),
    retry: false,
    refetchInterval: false,
  })
  const engine = useQuery({
    queryKey: ['engine'],
    queryFn: () => api<EngineStatus>('/api/engine'),
    refetchInterval: engineInterval,
  })
  const strategies = useQuery({
    queryKey: ['strategies'],
    queryFn: () => api<Strategy[]>('/api/strategies'),
  })
  type SignalRow = {
    id: string
    strategy_id?: string | null
    created_at: string
    symbol: string
    action: string
    price: number
    status: string
    execution_status?: string | null
    filled_qty?: number | null
    execution_error?: string | null
    reason: string
  }
  const signals = useQuery({
    queryKey: ['signals'],
    queryFn: () => api<SignalRow[]>('/api/signals?limit=80'),
    refetchInterval: signalsInterval,
  })
  const [signalSearch, setSignalSearch] = useState('')
  const [signalStatusFilter, setSignalStatusFilter] = useState('all')
  const [signalStrategyFilter, setSignalStrategyFilter] = useState('all')
  const [signalSortBy, setSignalSortBy] = useState<
    'created_at' | 'price' | 'filled_qty'
  >('created_at')
  const [signalSortDir, setSignalSortDir] = useState<'asc' | 'desc'>('desc')
  const portfolio = useQuery({
    queryKey: ['portfolio'],
    queryFn: () => api<PortfolioSnapshot>('/api/portfolio'),
    retry: false,
    refetchInterval: portfolioInterval,
  })
  const action = useMutation({
    mutationFn: ({
      path,
      reason,
      extra,
    }: {
      path: string
      reason: string
      extra?: Record<string, unknown>
    }) =>
      api<unknown>(`/api/engine/${path}`, {
        method: 'POST',
        body: JSON.stringify({ reason, ...extra }),
      }),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ['engine'] })
      client.invalidateQueries({ queryKey: ['portfolio'] })
      client.invalidateQueries({ queryKey: ['risk-actions'] })
    },
  })
  const [cancelModalOpen, setCancelModalOpen] = useState(false)
  const [cancelError, setCancelError] = useState('')
  const [cancelOrderTarget, setCancelOrderTarget] = useState<{
    value: PortfolioOrder
    context: string | undefined
  } | null>(null)
  const [cancelStrategyTarget, setCancelStrategyTarget] = useState<{
    value: Strategy
    context: string | undefined
  } | null>(null)
  const [resumeModalOpen, setResumeModalOpen] = useState(false)
  const [resumeError, setResumeError] = useState('')
  const [cancelContext, setCancelContext] = useState<string>()
  const validContext =
    !engine.error && !portfolio.error && portfolio.data?.status === 'ok'
      ? engine.data?.control_context
      : undefined
  if (cancelOrderTarget && cancelOrderTarget.context !== validContext)
    setCancelOrderTarget(null)
  if (cancelStrategyTarget && cancelStrategyTarget.context !== validContext)
    setCancelStrategyTarget(null)
  if (
    cancelModalOpen &&
    (engine.error || cancelContext !== engine.data?.control_context)
  )
    setCancelModalOpen(false)
  const accountCancel = () => {
    const context = engine.data?.control_context
    if (
      !context ||
      engine.error ||
      !engine.data?.broker ||
      engine.data.paper == null
    )
      return
    setCancelError('')
    setCancelContext(context)
    setCancelModalOpen(true)
  }
  const confirmAccountCancel = () => {
    const context = engine.data?.control_context
    if (
      !context ||
      engine.error ||
      !engine.data?.broker ||
      engine.data.paper == null
    )
      return
    setCancelError('')
    if (context !== cancelContext) return
    action.mutate(
      {
        path: 'cancel-orders',
        reason: '用户从自动交易页面触发账户级紧急撤单',
        extra: { confirm_account_scope: true, control_context: context },
      },
      {
        onSuccess: () => setCancelModalOpen(false),
        onError: (err) =>
          setCancelError((err as Error).message || '撤单请求失败，请稍后重试'),
      },
    )
  }
  const [clearIncidentModalOpen, setClearIncidentModalOpen] = useState(false)
  const [clearIncidentError, setClearIncidentError] = useState('')
  const clearIncident = useMutation({
    mutationFn: (symbol?: string) =>
      api<unknown>('/api/engine/clear-incidents', {
        method: 'POST',
        body: JSON.stringify({ symbol }),
      }),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ['engine'] })
      client.invalidateQueries({ queryKey: ['portfolio'] })
    },
  })
  const confirmClearIncidents = () => {
    setClearIncidentError('')
    clearIncident.mutate(undefined, {
      onSuccess: () => {
        setClearIncidentModalOpen(false)
        setClearIncidentError('')
      },
      onError: (err) =>
        setClearIncidentError(
          (err as Error).message || '解除隔离失败，请稍后重试',
        ),
    })
  }

  const strategyNames = useMemo(
    () => new Map((strategies.data || []).map((item) => [item.id, item.name])),
    [strategies.data],
  )
  const signalRows = useMemo(() => signals.data ?? [], [signals.data])
  const signalStatusOptions = useMemo(() => {
    const statuses = Array.from(
      new Set(
        signalRows
          .map((item) => (item.execution_status || item.status || '').trim())
          .filter(Boolean),
      ),
    )
    return [
      { value: 'all', label: '全部状态' },
      ...statuses.map((status) => ({
        value: status,
        label: `状态: ${signalStatusLabel(status)}`,
      })),
    ]
  }, [signalRows])
  const signalStrategyOptions = useMemo(() => {
    const ids = Array.from(
      new Set(signalRows.map((item) => item.strategy_id).filter(Boolean)),
    ) as string[]
    return [
      { value: 'all', label: '全部策略' },
      ...ids.map((id) => ({
        value: id,
        label: strategyNames.get(id) || id,
      })),
    ]
  }, [signalRows, strategyNames])
  const filteredSignals = useMemo(() => {
    const q = signalSearch.trim().toLowerCase()
    const list = signalRows.filter((signal) => {
      const effectiveStatus = signal.execution_status || signal.status
      if (
        signalStatusFilter !== 'all' &&
        effectiveStatus !== signalStatusFilter
      ) {
        return false
      }
      if (
        signalStrategyFilter !== 'all' &&
        signal.strategy_id !== signalStrategyFilter
      ) {
        return false
      }
      if (q) {
        const strategyLabel = signal.strategy_id
          ? strategyNames.get(signal.strategy_id) || signal.strategy_id
          : ''
        const hay =
          `${signal.symbol} ${strategyLabel} ${signal.execution_error || signal.reason || ''}`.toLowerCase()
        if (!hay.includes(q)) return false
      }
      return true
    })
    const factor = signalSortDir === 'asc' ? 1 : -1
    return [...list].sort((a, b) => {
      if (signalSortBy === 'created_at') {
        return (a.created_at || '').localeCompare(b.created_at || '') * factor
      }
      return (
        (Number(a[signalSortBy] ?? 0) - Number(b[signalSortBy] ?? 0)) * factor
      )
    })
  }, [
    signalRows,
    signalSearch,
    signalSortBy,
    signalSortDir,
    signalStatusFilter,
    signalStrategyFilter,
    strategyNames,
  ])
  const exportSignalsCsv = () => {
    downloadCsv(
      'trading-signals.csv',
      [
        '时间',
        '代码',
        '策略',
        '动作',
        '信号价',
        '执行状态',
        '已成交数量',
        '原因',
      ],
      filteredSignals.map((signal) => [
        formatTime(signal.created_at),
        signal.symbol,
        signal.strategy_id
          ? strategyNames.get(signal.strategy_id) || signal.strategy_id
          : '',
        actionLabel(signal.action),
        signal.price,
        signalStatusLabel(signal.execution_status || signal.status),
        signal.filled_qty ?? '',
        signal.execution_error || signal.reason || '',
      ]),
    )
  }

  if (engine.isLoading) return <Loading label="正在读取交易引擎" />
  if (engine.error) {
    return (
      <ErrorPanel
        title="暂时无法读取交易引擎"
        error={engine.error}
        onRetry={() => engine.refetch()}
        retrying={engine.isFetching}
        secondaryAction={{ label: '返回总览', to: '/' }}
      />
    )
  }
  const running = engine.data?.status === 'running'
  const brokerUnconfigured =
    connection.data?.configured === false ||
    connection.data?.state === 'unconfigured'
  const engineView = enginePresentation(engine.data)
  const activeIncidents = engine.data?.active_incidents || []
  const enabled =
    strategies.data?.filter((item) => item.enabled && !item.is_template) || []
  const reactorColor =
    engineView.tone === 'success'
      ? '#3df6de'
      : engineView.tone === 'danger'
        ? '#ff647c'
        : '#f2bd5c'
  const engineReason =
    engineView.operationalStatus === 'paused'
      ? engine.data?.reason
      : engine.data?.operational_reason || engine.data?.reason
  const effectiveMode = resolveEffectiveTradingMode(
    tradingMode,
    engine.data?.paper,
    engine.data?.broker,
  )

  return (
    <>
      <PageHeader
        eyebrow={effectiveMode.copy.tradingEyebrow}
        title="自动交易"
        description="后台引擎使用已完成K线评估策略，通过唯一信号键、风险闸门和订单对账保证交易可追踪。"
        actions={<Badge tone={engineView.tone}>{engineView.label}</Badge>}
      />
      <LiveAccountBanner
        isLive={effectiveMode.isLive}
        broker={effectiveMode.broker}
      />
      {brokerUnconfigured && (
        <BrokerSetupGate
          variant="card"
          badge="需要券商连接"
          title="连接券商模拟账户，解锁自动交易与实时快照"
          description="完成 Alpaca Paper 或 IBKR 模拟连接后，即可启动策略引擎并查看实时持仓与开放订单。"
          actionLabel="配置券商连接 →"
          secondaryAction={{ label: '先浏览策略库', to: '/strategies' }}
        />
      )}
      <Card className="engine-hero">
        <div className="engine-visual">
          <div className="reactor">
            <Bot size={29} color={reactorColor} />
          </div>
          <div className="engine-copy">
            <h2>{engineView.title}</h2>
            <p>
              {engineReason} · 最后心跳{' '}
              {formatTime(engine.data?.last_heartbeat)}
            </p>
            <p className="field-hint">
              最近成功对账 {formatTime(engine.data?.last_reconciled_at)}
              {engine.data?.reconciliation_error &&
                ` · 最新对账失败 ${engine.data.reconciliation_error}`}
            </p>
          </div>
        </div>
        <div className="engine-actions">
          <Button
            disabled={
              running ||
              action.isPending ||
              activeIncidents.length > 0 ||
              brokerUnconfigured
            }
            title={
              brokerUnconfigured
                ? '请先在设置页配置券商连接后再启动引擎'
                : undefined
            }
            onClick={() => {
              if (effectiveMode.isLive) {
                setResumeError('')
                setResumeModalOpen(true)
                return
              }
              action.mutate({
                path: 'resume',
                reason: '用户从自动交易页面开启',
              })
            }}
          >
            <Play size={15} />
            {effectiveMode.copy.startEngineButton}
          </Button>
          <Button
            variant="secondary"
            disabled={!running || action.isPending}
            title="停止生成新信号并撤销策略未成交的入场单；止损止盈与手工订单保持有效"
            onClick={() =>
              action.mutate({ path: 'pause', reason: '用户从自动交易页面暂停' })
            }
          >
            <Pause size={15} />
            暂停（撤销未成交入场单）
          </Button>
          <Button
            variant="ghost"
            disabled={
              action.isPending ||
              !engine.data?.control_context ||
              !!engine.error
            }
            onClick={accountCancel}
          >
            <XCircle size={15} />
            账户级紧急撤单
          </Button>
        </div>
      </Card>
      {action.error && !cancelModalOpen && !resumeModalOpen && (
        <div style={{ marginTop: 16 }}>
          <ErrorPanel error={action.error} />
        </div>
      )}
      {!!engine.data?.blocked_symbols?.length && (
        <div className="warning-callout">
          暂缓新增风险 · {engine.data.blocked_symbols.join('、')}
          。请核对下方的持仓保护、隔离与未决委托。
        </div>
      )}
      {!!engine.data?.unresolved_orders?.length && (
        <div className="warning-callout">
          委托结果待核 ·{' '}
          {engine.data.unresolved_orders
            .map(
              (item) =>
                `${item.symbol} ${item.qty} 股 · ${formatTime(item.created_at)}${item.reference ? ' · #' + item.reference : ''}${item.error ? ' · ' + item.error : ''}`,
            )
            .join('，')}
        </div>
      )}
      <ProtectionPanel
        snapshot={portfolio.error ? undefined : portfolio.data}
      />
      {activeIncidents.length > 0 && (
        <div
          className="danger-callout"
          style={{
            marginTop: 16,
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
          }}
        >
          <div>
            <strong>
              <ShieldAlert
                size={16}
                style={{
                  display: 'inline',
                  verticalAlign: 'middle',
                  marginRight: 6,
                }}
              />
              执行安全隔离：
            </strong>
            {activeIncidents.join('、')}{' '}
            检测到持仓或开放订单与策略归属不一致（多头超卖、未归属空头或做空数量不符）。
          </div>
          <Button
            variant="secondary"
            disabled={clearIncident.isPending}
            onClick={() => {
              setClearIncidentError('')
              setClearIncidentModalOpen(true)
            }}
          >
            <CheckCircle size={14} />
            确认安全并解除隔离
          </Button>
        </div>
      )}
      <ExecutionIncidents incidents={engine.data?.execution_incidents} />
      <RiskActions limit={5} />
      {clearIncident.error && !clearIncidentModalOpen && (
        <div style={{ marginTop: 16 }}>
          <ErrorPanel error={clearIncident.error} />
        </div>
      )}
      <div className="two-column" style={{ marginTop: 16 }}>
        <Card>
          <div className="card-header">
            <div>
              <h2>已启用策略</h2>
              <p>只有自定义策略可进入执行队列</p>
            </div>
            <Badge tone="info">{strategies.error ? '—' : enabled.length}</Badge>
          </div>
          {strategies.isLoading ? (
            <Loading label="正在读取策略" />
          ) : strategies.error ? (
            <div style={{ padding: 16 }}>
              <ErrorPanel
                title="暂时无法加载已启用策略"
                error={strategies.error}
                onRetry={() => strategies.refetch()}
                retrying={strategies.isFetching}
              />
            </div>
          ) : enabled.length ? (
            <div className="card-pad stack">
              {enabled.map((strategy) => (
                <div
                  className={`toggle-row trading-strategy-row ${linkedStrategy === strategy.id ? 'highlighted' : ''}`}
                  key={strategy.id}
                >
                  <div>
                    <Link
                      className="strategy-inline-link"
                      to={`/strategies/${strategy.id}`}
                    >
                      <strong>{strategy.name}</strong>
                    </Link>
                    <p className="field-hint">
                      {strategy.definition.symbols.join(' · ')} /{' '}
                      {timeframeLabel(strategy.definition.timeframe)}
                    </p>
                  </div>
                  <div className="trading-strategy-actions">
                    <Button
                      type="button"
                      variant="ghost"
                      className="table-action-btn"
                      aria-label={`撤未成交单 ${strategy.name}`}
                      disabled={
                        portfolio.data?.status !== 'ok' ||
                        !!portfolio.error ||
                        !!engine.error ||
                        !engine.data?.control_context
                      }
                      onClick={() =>
                        setCancelStrategyTarget({
                          value: strategy,
                          context: engine.data?.control_context,
                        })
                      }
                    >
                      撤未成交单
                    </Button>
                    <Link
                      className="button button-ghost"
                      style={{
                        minHeight: 30,
                        padding: '4px 10px',
                        fontSize: 11,
                      }}
                      to={`/performance?strategy=${strategy.id}`}
                    >
                      查看绩效
                    </Link>
                    <Badge tone={engineView.strategyTone}>
                      {engineView.strategyLabel}
                    </Badge>
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <Empty
              title="没有启用策略"
              detail="请在策略库复制模板、完成回测并启用。"
              action={
                <Link className="button button-secondary" to="/strategies">
                  前往策略库
                </Link>
              }
            />
          )}
        </Card>
        <Card>
          <div className="card-header">
            <div>
              <h2>开放订单</h2>
              <p>与总览共用同一券商快照</p>
            </div>
            <RefreshCw size={16} color="#a775ff" />
          </div>
          {portfolio.isLoading ? (
            <Loading label="正在确认开放订单" />
          ) : portfolio.error ? (
            <div style={{ padding: 16 }}>
              <ErrorPanel
                error={portfolio.error}
                onRetry={() => portfolio.refetch()}
                retrying={portfolio.isFetching}
              />
            </div>
          ) : (
            <>
              <div style={{ padding: '0 16px' }}>
                <SnapshotNotice
                  snapshot={portfolio.data}
                  unconfiguredMessage="尚未配置券商连接，无法读取开放订单"
                />
              </div>
              {!isUnconfiguredSnapshot(portfolio.data) && (
                <OrdersTable
                  snapshot={portfolio.data}
                  onCancelOrder={(order) =>
                    setCancelOrderTarget({
                      value: order,
                      context: engine.data?.control_context,
                    })
                  }
                  actionsDisabled={
                    portfolio.data?.status !== 'ok' ||
                    !engine.data?.control_context
                  }
                />
              )}
            </>
          )}
        </Card>
      </div>
      <EvaluationHealthCard health={engine.data?.evaluation_health} />
      <Card style={{ marginTop: 16 }}>
        <div className="card-header">
          <div>
            <h2>信号与执行记录</h2>
            <p>重复的策略ID、代码、K线时间和动作不会再次下单</p>
          </div>
          <AlertOctagon size={17} color="#f2bd5c" />
        </div>
        {signals.isLoading ? (
          <Loading label="正在读取信号记录" />
        ) : signals.error ? (
          <div style={{ padding: 16 }}>
            <ErrorPanel
              title="暂时无法加载信号记录"
              error={signals.error}
              onRetry={() => signals.refetch()}
              retrying={signals.isFetching}
            />
          </div>
        ) : signals.data?.length ? (
          <>
            <div style={{ padding: '12px 22px 0' }}>
              <TableToolbar
                searchValue={signalSearch}
                onSearchChange={setSignalSearch}
                searchPlaceholder="搜索代码、策略或原因"
                searchAriaLabel="搜索信号记录"
                filters={[
                  {
                    id: 'signal-status',
                    label: '按执行状态筛选',
                    value: signalStatusFilter,
                    onChange: setSignalStatusFilter,
                    options: signalStatusOptions,
                  },
                  {
                    id: 'signal-strategy',
                    label: '按策略筛选',
                    value: signalStrategyFilter,
                    onChange: setSignalStrategyFilter,
                    options: signalStrategyOptions,
                  },
                ]}
                sort={{
                  label: '信号排序',
                  value: signalSortBy,
                  direction: signalSortDir,
                  onChange: (value) =>
                    setSignalSortBy(
                      value as 'created_at' | 'price' | 'filled_qty',
                    ),
                  onToggleDirection: () =>
                    setSignalSortDir((dir) => (dir === 'asc' ? 'desc' : 'asc')),
                  options: [
                    { value: 'created_at', label: '按时间排序' },
                    { value: 'price', label: '按信号价排序' },
                    { value: 'filled_qty', label: '按成交数量排序' },
                  ],
                }}
                onExportCsv={exportSignalsCsv}
                exportDisabled={filteredSignals.length === 0}
                summary={`显示 ${filteredSignals.length} / ${signals.data.length} 条`}
              />
            </div>
            {filteredSignals.length ? (
              <div className="table-scroll">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>时间</th>
                      <th>代码</th>
                      <th>策略</th>
                      <th>动作</th>
                      <th>信号价</th>
                      <th>执行状态</th>
                      <th>已成交数量</th>
                      <th>原因</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredSignals.map((signal) => (
                      <tr key={signal.id}>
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
                            <Link
                              className="strategy-inline-link"
                              to={`/strategies/${signal.strategy_id}`}
                            >
                              {strategyNames.get(signal.strategy_id) ||
                                signal.strategy_id}
                            </Link>
                          ) : (
                            '—'
                          )}
                        </td>
                        <td>
                          <Badge tone={actionTone(signal.action)}>
                            {actionLabel(signal.action)}
                          </Badge>
                        </td>
                        <td>{money(signal.price)}</td>
                        <td>
                          {signalStatusLabel(
                            signal.execution_status || signal.status,
                          )}
                        </td>
                        <td>{signal.filled_qty ?? '—'}</td>
                        <td>{signal.execution_error || signal.reason}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <Empty
                title="没有符合筛选条件的信号"
                detail="请调整代码搜索、状态或策略筛选条件。"
              />
            )}
          </>
        ) : (
          <Empty title="尚无信号记录" />
        )}
      </Card>
      <ConfirmDialog
        open={
          cancelModalOpen &&
          !engine.error &&
          engine.data?.control_context === cancelContext
        }
        onClose={() => {
          if (!action.isPending) {
            setCancelModalOpen(false)
            setCancelError('')
          }
        }}
        onConfirm={confirmAccountCancel}
        tier="critical"
        tone="danger"
        title="确认账户级紧急撤单"
        badge={
          engine.data?.broker && engine.data.paper != null
            ? {
                label: `${engine.data.broker.toUpperCase()} ${engine.data.paper ? '模拟账户' : '真实账户'}`,
                tone: engine.data.paper ? 'info' : 'danger',
              }
            : undefined
        }
        description="此操作将立即撤销该账户下的全部开放订单，包括手工订单以及现有持仓的止损与止盈保护单，且无法撤销。"
        scopeItems={[
          {
            label: '目标账户',
            value:
              engine.data?.broker && engine.data.paper != null
                ? `${engine.data.broker.toUpperCase()} ${engine.data.paper ? '模拟账户' : '真实账户'}`
                : '当前活动账户',
          },
          {
            label: '影响范围',
            value: portfolio.data?.orders
              ? `${portfolio.data.orders.length} 笔开放订单（含保护单与手工单）`
              : '全部开放订单与保护单',
          },
        ]}
        confirmPhrase="确认撤单"
        confirmLabel="确认撤销全部开放订单"
        pendingLabel="正在撤销订单..."
        pending={action.isPending}
        error={cancelError}
      />
      <CancelOrderDialog
        order={
          !engine.error &&
          !portfolio.error &&
          portfolio.data?.status === 'ok' &&
          cancelOrderTarget?.context &&
          cancelOrderTarget.context === engine.data?.control_context
            ? cancelOrderTarget.value
            : null
        }
        controlContext={cancelOrderTarget?.context}
        onClose={() => setCancelOrderTarget(null)}
      />
      <CancelStrategyEntriesDialog
        controlContext={cancelStrategyTarget?.context}
        strategy={
          !engine.error &&
          !portfolio.error &&
          portfolio.data?.status === 'ok' &&
          cancelStrategyTarget?.context &&
          cancelStrategyTarget.context === engine.data?.control_context
            ? cancelStrategyTarget.value
            : null
        }
        onClose={() => setCancelStrategyTarget(null)}
      />
      <ConfirmDialog
        open={resumeModalOpen}
        onClose={() => {
          if (!action.isPending) {
            setResumeModalOpen(false)
            setResumeError('')
          }
        }}
        onConfirm={() => {
          setResumeError('')
          action.mutate(
            {
              path: 'resume',
              reason: '用户确认启动实盘引擎',
            },
            {
              onSuccess: () => setResumeModalOpen(false),
              onError: (err) =>
                setResumeError(
                  formatErrorMessage(err, '启动实盘引擎失败，请稍后重试'),
                ),
            },
          )
        }}
        tier="standard"
        tone="danger"
        title="确认启动实盘自动交易"
        badge={{ label: effectiveMode.accountName, tone: 'danger' }}
        description={`恢复运行实盘引擎后，系统将根据已完成K线信号自动向 ${effectiveMode.accountName} 提交真实资金委托。请确认当前风控阈值与仓位上限设置无误。`}
        scopeItems={[
          {
            label: '目标账户',
            value: effectiveMode.accountName,
          },
          {
            label: '已启用策略',
            value: `${enabled.length} 个实盘策略`,
          },
        ]}
        confirmLabel="确认启动实盘引擎"
        pendingLabel="正在启动实盘引擎..."
        pending={action.isPending}
        error={resumeError}
      />
      <ConfirmDialog
        open={clearIncidentModalOpen}
        onClose={() => {
          if (!clearIncident.isPending) {
            setClearIncidentModalOpen(false)
            setClearIncidentError('')
            clearIncident.reset()
          }
        }}
        onConfirm={confirmClearIncidents}
        tier="critical"
        tone="danger"
        title="确认解除执行安全隔离"
        badge={
          engine.data?.broker && engine.data.paper != null
            ? {
                label: `${engine.data.broker.toUpperCase()} ${engine.data.paper ? '模拟账户' : '真实账户'}`,
                tone: engine.data.paper ? 'info' : 'danger',
              }
            : undefined
        }
        description="解除执行安全隔离后，系统将解锁交易引擎的恢复能力。请先核对相关标的的券商持仓、开放订单与策略归属是否已一致，确认无异常后再解除。"
        scopeItems={[
          {
            label: '受影响标的',
            value: activeIncidents.join('、') || '全部隔离事件',
          },
          {
            label: '解除后影响',
            value: '解锁交易引擎启动能力（需手动确认后恢复）',
          },
        ]}
        confirmPhrase="确认解除隔离"
        confirmLabel="确认安全并解除隔离"
        pendingLabel="正在解除隔离..."
        pending={clearIncident.isPending}
        error={clearIncidentError}
      />
    </>
  )
}

const OUTCOME_LABELS: Record<string, string> = {
  no_trigger: '条件未触发',
  entry_signal: '已提交入场',
  exit_signal: '触发离场',
  entry_blocked: '未生成入场委托',
  protection_blocked: '保护待核',
  risk_rejected: '风控拦截',
  missing_bars: '缺少行情',
  submitted: '已提交',
  rejected: '已拒绝',
  cancelled: '已撤销',
  pending_submission: '等待提交',
  pending_reconciliation: '等待对账',
  entry_matched_holding: '入场成立但已有持仓',
  max_additions_reached: '入场成立但已达最大建仓次数',
  cooldown: '入场成立但仍在冷却期',
  insufficient_bars: 'K线不足',
  unsupported: '当前券商不支持',
  validation_finished: '验证已结束',
  waiting_reconciliation: '等待订单对账',
  error: '评估出错',
}

function EvaluationHealthCard({ health }: { health?: EvaluationHealth }) {
  return (
    <Card style={{ marginTop: 16 }}>
      <div className="card-header">
        <div>
          <h2>策略评估心跳</h2>
          <p>每个策略/标的最近一次检查；用于区分“条件没触发”和“评估停止”</p>
        </div>
        {health && (
          <Badge
            tone={
              health.stalled.length
                ? 'danger'
                : health.missing?.length || !health.tracked
                  ? 'warning'
                  : 'success'
            }
          >
            {health.stalled.length
              ? `${health.stalled.length} 项滞后`
              : `已评估 ${health.tracked} / ${health.expected ?? health.tracked}`}
          </Badge>
        )}
      </div>
      {!!health?.missing?.length && (
        <div className="card-pad field-hint">
          本版本尚未评估 · {health.missing.join('、')}
        </div>
      )}
      {health?.rows.length ? (
        <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                <th>策略</th>
                <th>代码</th>
                <th>周期</th>
                <th>最近K线</th>
                <th>结果</th>
                <th>最近检查</th>
              </tr>
            </thead>
            <tbody>
              {health.rows.map((row) => (
                <tr key={`${row.strategy_id}-${row.symbol}`}>
                  <td>
                    <Link
                      className="strategy-inline-link"
                      to={`/strategies/${row.strategy_id}`}
                    >
                      {row.strategy_name}
                    </Link>
                  </td>
                  <td className="symbol-cell">
                    <Link
                      className="symbol-link"
                      to={`/market?symbol=${encodeURIComponent(row.symbol)}`}
                    >
                      {row.symbol}
                    </Link>
                  </td>
                  <td>{timeframeLabel(row.timeframe)}</td>
                  <td>{formatTime(row.bar_timestamp)}</td>
                  <td>
                    {row.stalled ? <Badge tone="danger">滞后</Badge> : null}{' '}
                    {OUTCOME_LABELS[row.outcome] || row.outcome}
                    {row.error ? `：${row.error}` : ''}
                  </td>
                  <td>{formatTime(row.checked_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <Empty
          title="尚无评估记录"
          detail="引擎重启后，首次进入交易时段评估后才会出现；休市期间不评估。"
        />
      )}
    </Card>
  )
}
