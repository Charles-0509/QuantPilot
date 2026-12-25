import { useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  BarChart3,
  Bot,
  Copy,
  LoaderCircle,
  Play,
  Plus,
  Settings2,
  Sparkles,
  Square,
  Trash2,
} from 'lucide-react'
import { Link, useNavigate } from 'react-router-dom'
import { api } from '../api'
import { timeframeLabel } from '../labels'
import { formatErrorMessage } from '../errors'
import type { Strategy } from '../types'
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
import LiveAccountBanner from '../components/LiveAccountBanner'
import { useTradingMode } from '../components/shellContext'
import { useToast } from '../components/toastContext'
import { TRADE_KIND_LABEL, tradeKind } from '../components/instrumentHelpers'

const PRESET_GROUPS = [
  { label: '全部', value: 'ALL' },
  { label: '已启用', value: 'RUNNING' },
  { label: '未启用', value: 'DISABLED' },
  { label: '15分钟线', value: '15Min' },
  { label: '日线', value: '1Day' },
]

type StrategyAction = 'clone' | 'enable' | 'disable' | 'delete'

const ACTION_PENDING_LABELS: Record<StrategyAction, string> = {
  clone: '正在复制...',
  enable: '正在启用...',
  disable: '正在停止...',
  delete: '正在删除...',
}

const ACTION_SUCCESS_MESSAGES: Record<StrategyAction, string> = {
  clone: '策略已复制，正在打开编辑器',
  enable: '策略已启用',
  disable: '策略已停止',
  delete: '策略已删除',
}

export default function Strategies() {
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const toast = useToast()
  const tradingMode = useTradingMode()
  const [filter, setFilter] = useState('ALL')
  const [search, setSearch] = useState('')
  const [deleteTarget, setDeleteTarget] = useState<Strategy | null>(null)
  const [deleteError, setDeleteError] = useState('')
  const [enableTarget, setEnableTarget] = useState<Strategy | null>(null)
  const [enableError, setEnableError] = useState('')
  const pendingIdsRef = useRef<Set<string>>(new Set())

  const strategies = useQuery({
    queryKey: ['strategies'],
    queryFn: () => api<Strategy[]>('/api/strategies'),
  })
  const mutate = useMutation({
    mutationFn: ({ id, action }: { id: string; action: StrategyAction }) => {
      if (action === 'delete') {
        return api<Strategy | null>(`/api/strategies/${id}`, {
          method: 'DELETE',
        })
      }
      return api<Strategy>(`/api/strategies/${id}/${action}`, {
        method: 'POST',
      })
    },
    onSuccess: (strategy, variables) => {
      queryClient.invalidateQueries({ queryKey: ['strategies'] })
      toast.success(ACTION_SUCCESS_MESSAGES[variables.action])
      if (variables.action === 'clone' && strategy?.id) {
        navigate(`/strategies/${strategy.id}`)
      }
    },
    onError: (err) => {
      toast.error(formatErrorMessage(err, '策略操作失败，请稍后重试'))
    },
    onSettled: (_data, _error, variables) => {
      if (variables?.id) pendingIdsRef.current.delete(variables.id)
    },
  })

  const handleAction = (id: string, action: StrategyAction) => {
    if (pendingIdsRef.current.has(id)) return
    if (mutate.isPending && mutate.variables?.id === id) return
    pendingIdsRef.current.add(id)
    mutate.mutate({ id, action })
  }

  if (strategies.isLoading) return <Loading label="正在加载策略库" />
  if (strategies.error) {
    return (
      <ErrorPanel
        title="暂时无法加载策略库"
        error={strategies.error}
        onRetry={() => strategies.refetch()}
        retrying={strategies.isFetching}
        secondaryAction={{ label: '返回总览', to: '/' }}
      />
    )
  }

  const allStrategies = strategies.data || []
  const filterFn = (item: Strategy) => {
    if (
      search &&
      !item.name.toLowerCase().includes(search.toLowerCase()) &&
      !item.definition.symbols.some((s) =>
        s.toLowerCase().includes(search.toLowerCase()),
      )
    ) {
      return false
    }
    if (filter === 'RUNNING') return item.enabled
    if (filter === 'DISABLED') return !item.enabled && !item.is_template
    if (filter === '15Min') return item.definition.timeframe === '15Min'
    if (filter === '1Day') return item.definition.timeframe === '1Day'
    return true
  }

  const custom = allStrategies
    .filter((item) => !item.is_template)
    .filter(filterFn)
  const templates = allStrategies
    .filter((item) => item.is_template)
    .filter(filterFn)

  return (
    <>
      <PageHeader
        eyebrow="STRATEGY MATRIX"
        title="策略库"
        description="从常见规则模板开始，复制后使用条件卡片调整指标、股票池、仓位、订单和风控。"
        actions={
          <div style={{ display: 'flex', gap: 10 }}>
            <Link to="/strategies/new">
              <Button>
                <Plus size={15} />
                新建空白策略
              </Button>
            </Link>
          </div>
        }
      />
      <LiveAccountBanner />

      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          marginBottom: 20,
          flexWrap: 'wrap',
          gap: 12,
        }}
      >
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          {PRESET_GROUPS.map((g) => (
            <button
              key={g.value}
              className={`badge ${filter === g.value ? 'badge-info' : 'badge-neutral'}`}
              style={{
                cursor: 'pointer',
                padding: '6px 12px',
                fontSize: 13,
                border: 'none',
              }}
              onClick={() => setFilter(g.value)}
            >
              {g.label}
            </button>
          ))}
        </div>
        <input
          type="text"
          placeholder="搜索策略名称或代码..."
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          style={{
            background: 'rgba(255, 255, 255, 0.05)',
            border: '1px solid rgba(255, 255, 255, 0.1)',
            borderRadius: 6,
            padding: '6px 12px',
            color: '#fff',
            width: 220,
            fontSize: 13,
          }}
        />
      </div>

      <div className="card-header" style={{ padding: '0 0 13px' }}>
        <div>
          <h2>我的策略</h2>
          <p>{tradingMode.copy.strategiesSectionSubtitle}</p>
        </div>
        <Badge tone="info">{custom.length} 个策略</Badge>
      </div>

      {custom.length ? (
        <div className="strategy-grid" style={{ marginBottom: 32 }}>
          {custom.map((strategy) => (
            <StrategyCard
              key={strategy.id}
              strategy={strategy}
              enableLabel={tradingMode.copy.strategyEnableButton}
              pendingAction={
                mutate.isPending && mutate.variables?.id === strategy.id
                  ? mutate.variables.action
                  : null
              }
              onAction={(action) => {
                if (action === 'enable' && tradingMode.isLive) {
                  setEnableError('')
                  setEnableTarget(strategy)
                  return
                }
                handleAction(strategy.id, action)
              }}
              onRequestDelete={() => {
                setDeleteError('')
                setDeleteTarget(strategy)
              }}
              onQuickBacktest={() =>
                navigate(`/backtests?strategy=${strategy.id}`)
              }
            />
          ))}
        </div>
      ) : (
        <Card style={{ marginBottom: 32 }}>
          <Empty
            title="没有符合条件的自定义策略"
            detail={tradingMode.copy.strategiesEmptyDetail}
          />
        </Card>
      )}

      <div className="card-header" style={{ padding: '0 0 13px' }}>
        <div>
          <h2>内置规则模板</h2>
          <p>经典量化交易策略模板，复制后可自由调整参数或拓展股票池</p>
        </div>
        <Badge tone="info">{templates.length} 个模板</Badge>
      </div>

      {templates.length ? (
        <div className="strategy-grid">
          {templates.map((strategy) => (
            <StrategyCard
              key={strategy.id}
              strategy={strategy}
              pendingAction={
                mutate.isPending && mutate.variables?.id === strategy.id
                  ? mutate.variables.action
                  : null
              }
              onAction={(action) => handleAction(strategy.id, action)}
              onQuickBacktest={() =>
                navigate(`/backtests?strategy=${strategy.id}`)
              }
            />
          ))}
        </div>
      ) : (
        <Card>
          <Empty title="无匹配模板" detail="尝试切换筛选器查看全部模板。" />
        </Card>
      )}

      {mutate.error && !deleteTarget && !enableTarget && (
        <div style={{ marginTop: 16 }}>
          <ErrorPanel error={mutate.error} />
        </div>
      )}
      <ConfirmDialog
        open={Boolean(enableTarget)}
        onClose={() => {
          if (!mutate.isPending) {
            setEnableTarget(null)
            setEnableError('')
          }
        }}
        onConfirm={() => {
          if (!enableTarget) return
          setEnableError('')
          if (pendingIdsRef.current.has(enableTarget.id)) return
          pendingIdsRef.current.add(enableTarget.id)
          mutate.mutate(
            { id: enableTarget.id, action: 'enable' },
            {
              onSuccess: () => setEnableTarget(null),
              onError: (err) =>
                setEnableError(
                  formatErrorMessage(err, '启用实盘策略失败，请稍后重试'),
                ),
            },
          )
        }}
        tier="standard"
        tone="danger"
        title="确认启用实盘策略"
        badge={{ label: tradingMode.accountName, tone: 'danger' }}
        description={
          enableTarget
            ? `启用策略“${enableTarget.name}”后，当交易引擎运行且触发信号时，系统将向 ${tradingMode.accountName} 提交真实资金委托。`
            : ''
        }
        scopeItems={
          enableTarget
            ? [
                {
                  label: '目标账户',
                  value: tradingMode.accountName,
                },
                {
                  label: '策略与标的',
                  value: `${enableTarget.name}（${enableTarget.definition.symbols.join(' · ')}）`,
                },
              ]
            : undefined
        }
        confirmLabel="确认启用实盘交易"
        pendingLabel="正在启用..."
        pending={mutate.isPending}
        error={enableError}
      />
      <ConfirmDialog
        open={Boolean(deleteTarget)}
        onClose={() => {
          if (!mutate.isPending) {
            setDeleteTarget(null)
            setDeleteError('')
          }
        }}
        onConfirm={() => {
          if (!deleteTarget) return
          setDeleteError('')
          if (pendingIdsRef.current.has(deleteTarget.id)) return
          pendingIdsRef.current.add(deleteTarget.id)
          mutate.mutate(
            { id: deleteTarget.id, action: 'delete' },
            {
              onSuccess: () => setDeleteTarget(null),
              onError: (err) =>
                setDeleteError(
                  formatErrorMessage(err, '删除策略失败，请稍后重试'),
                ),
            },
          )
        }}
        tier="standard"
        tone="danger"
        title="确认删除策略"
        description={
          deleteTarget
            ? `确定要永久删除策略“${deleteTarget.name}”吗？删除后该策略配置将无法恢复。`
            : ''
        }
        confirmLabel="确认删除"
        pendingLabel="正在删除..."
        pending={mutate.isPending}
        error={deleteError}
      />
    </>
  )
}

function StrategyCard({
  strategy,
  enableLabel = '启用',
  pendingAction,
  onAction,
  onRequestDelete,
  onQuickBacktest,
}: {
  strategy: Strategy
  enableLabel?: string
  pendingAction: StrategyAction | null
  onAction: (action: StrategyAction) => void
  onRequestDelete?: () => void
  onQuickBacktest: () => void
}) {
  const isBusy = pendingAction !== null

  return (
    <Card className="strategy-card">
      <div className="strategy-card-top">
        <div className="strategy-orb">
          {strategy.is_template ? (
            <Sparkles size={19} />
          ) : (
            <Settings2 size={19} />
          )}
        </div>
        <Badge
          tone={
            strategy.is_template
              ? 'info'
              : strategy.enabled
                ? 'success'
                : 'neutral'
          }
        >
          {strategy.is_template
            ? '内置模板'
            : strategy.enabled
              ? '已启用'
              : '未启用'}
        </Badge>
      </div>
      <h3>{strategy.name}</h3>
      <p style={{ minHeight: 38 }}>{strategy.description}</p>
      <div className="strategy-meta">
        <Badge>{timeframeLabel(strategy.definition.timeframe)}</Badge>
        {tradeKind(strategy.definition) !== 'long' && (
          <Badge tone="warning">
            {TRADE_KIND_LABEL[tradeKind(strategy.definition)]}
            {strategy.definition.instrument === 'option' &&
            strategy.definition.option
              ? strategy.definition.option.right === 'call'
                ? ' · 看涨'
                : ' · 看跌'
              : ''}
          </Badge>
        )}
        <Badge>{strategy.definition.symbols.join(' · ')}</Badge>
      </div>
      <div
        className="strategy-actions"
        style={{ marginTop: 14, display: 'flex', gap: 6, flexWrap: 'wrap' }}
      >
        {strategy.is_template ? (
          <>
            <Button
              variant="secondary"
              disabled={isBusy}
              onClick={() => onAction('clone')}
            >
              {pendingAction === 'clone' ? (
                <LoaderCircle className="spin" size={14} />
              ) : (
                <Copy size={14} />
              )}
              {pendingAction === 'clone'
                ? ACTION_PENDING_LABELS.clone
                : '复制并编辑'}
            </Button>
            <Button variant="ghost" disabled={isBusy} onClick={onQuickBacktest}>
              <BarChart3 size={14} />
              快速回测
            </Button>
          </>
        ) : (
          <>
            {isBusy ? (
              <Button variant="ghost" disabled>
                <Settings2 size={14} />
                编辑
              </Button>
            ) : (
              <Link to={`/strategies/${strategy.id}`}>
                <Button variant="ghost">
                  <Settings2 size={14} />
                  编辑
                </Button>
              </Link>
            )}
            <Button variant="ghost" disabled={isBusy} onClick={onQuickBacktest}>
              <BarChart3 size={14} />
              回测
            </Button>
            <Button
              variant={strategy.enabled ? 'danger' : 'primary'}
              disabled={isBusy}
              onClick={() => onAction(strategy.enabled ? 'disable' : 'enable')}
            >
              {pendingAction === 'enable' || pendingAction === 'disable' ? (
                <LoaderCircle className="spin" size={13} />
              ) : strategy.enabled ? (
                <Square size={13} />
              ) : (
                <Play size={13} />
              )}
              {pendingAction === 'enable'
                ? ACTION_PENDING_LABELS.enable
                : pendingAction === 'disable'
                  ? ACTION_PENDING_LABELS.disable
                  : strategy.enabled
                    ? '停止'
                    : enableLabel}
            </Button>
            {strategy.enabled && (
              <Link to={`/trading?strategy=${strategy.id}`}>
                <Button variant="ghost">
                  <Bot size={14} />
                  自动交易
                </Button>
              </Link>
            )}
            {!strategy.enabled && (
              <Button
                type="button"
                variant="ghost"
                disabled={isBusy}
                aria-label={
                  pendingAction === 'delete'
                    ? ACTION_PENDING_LABELS.delete
                    : `删除策略 ${strategy.name}`
                }
                title={`删除策略 ${strategy.name}`}
                style={{ color: '#ff647c' }}
                onClick={() => onRequestDelete?.()}
              >
                {pendingAction === 'delete' ? (
                  <LoaderCircle className="spin" size={13} />
                ) : (
                  <Trash2 size={13} />
                )}
                {pendingAction === 'delete'
                  ? ACTION_PENDING_LABELS.delete
                  : null}
              </Button>
            )}
          </>
        )}
      </div>
    </Card>
  )
}
