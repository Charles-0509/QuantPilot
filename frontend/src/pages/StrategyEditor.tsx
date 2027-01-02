import { useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ArrowLeft,
  BarChart3,
  Bot,
  Clock,
  Code2,
  Copy,
  FlaskConical,
  History,
  LoaderCircle,
  Lock,
  Play,
  Save,
  ShieldCheck,
  Square,
  Undo2,
  X,
} from 'lucide-react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { api, ApiError } from '../api'
import { formatErrorMessage } from '../errors'
import type { ConnectionStatus, RuleDefinition, Strategy } from '../types'
import RuleBuilder from '../components/RuleBuilder'
import StrategyAssistant from '../components/StrategyAssistant'
import InstrumentPanel from '../components/InstrumentPanel'
import Drawer from '../components/Drawer'
import { tradeKind } from '../components/instrumentHelpers'
import {
  Badge,
  Button,
  Callout,
  Card,
  ErrorPanel,
  Field,
  Loading,
  PageHeader,
  ToggleSwitch,
} from '../components/UI'
import { useToast } from '../components/toastContext'
import { useTradingMode } from '../components/shellContext'
import { parseSymbols } from '../symbols'
import { useDirtyFormSync } from '../hooks/useDirtyFormSync'
import { useUnsavedChangesGuard } from '../hooks/useUnsavedChangesGuard'
import RemoteUpdateBanner from '../components/RemoteUpdateBanner'
import UnsavedChangesDialog from '../components/UnsavedChangesDialog'
import StrategyActivationDialog from '../components/StrategyActivationDialog'
import { needsStrategyActivationDialog } from '../components/strategyActivationUtils'
import StrategyVersionHistoryDrawer from '../components/StrategyVersionHistoryDrawer'
import DraftBacktestPanel, {
  type PreviewTab,
} from '../components/DraftBacktestPanel'

function serializeDefinition(def: RuleDefinition, symbols: string[]) {
  return JSON.stringify({ ...def, symbols })
}

function serializeStrategyServer(strategy: Strategy) {
  const normalized = parseSymbols(strategy.definition.symbols.join(', '))
  return JSON.stringify({
    id: strategy.id,
    version: strategy.version,
    updated_at: strategy.updated_at,
    is_template: strategy.is_template,
    definition: serializeDefinition(strategy.definition, normalized),
  })
}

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
        label: '收盘价 上穿 简单均线(20)',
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
        label: '收盘价 下穿 简单均线(20)',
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
  const [searchParams, setSearchParams] = useSearchParams()
  const linkedSymbol = (searchParams.get('symbol') || '').trim().toUpperCase()
  const requestedHistory = searchParams.get('history') === '1'
  const requestedVersionRaw = searchParams.get('version')
  const requestedVersion =
    requestedVersionRaw && /^\d+$/.test(requestedVersionRaw)
      ? Number(requestedVersionRaw)
      : null
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const toast = useToast()
  const tradingMode = useTradingMode()
  const strategy = useQuery({
    queryKey: ['strategy', id],
    queryFn: () => api<Strategy>(`/api/strategies/${id}`),
    enabled: Boolean(id),
  })
  const connection = useQuery({
    queryKey: ['connection'],
    queryFn: () => api<ConnectionStatus>('/api/connection'),
    retry: false,
  })
  const brokerConfigured = connection.data?.configured !== false
  const initialSymbols =
    !id && linkedSymbol ? [linkedSymbol] : defaultDefinition.symbols
  const [definition, setDefinition] = useState<RuleDefinition>(() => ({
    ...defaultDefinition,
    symbols: initialSymbols,
  }))
  const [symbolsText, setSymbolsText] = useState(() =>
    initialSymbols.join(', '),
  )
  const [baselineSnapshot, setBaselineSnapshot] = useState<string>(() =>
    serializeDefinition(
      { ...defaultDefinition, symbols: initialSymbols },
      initialSymbols,
    ),
  )
  const [jsonOpen, setJsonOpen] = useState(false)
  const [previewTab, setPreviewTab] = useState<PreviewTab>('backtest')
  const [draftRunNonce, setDraftRunNonce] = useState(0)
  const [draftRunOverride, setDraftRunOverride] =
    useState<RuleDefinition | null>(null)
  const [draftRunning, setDraftRunning] = useState(false)
  const [historyOpen, setHistoryOpen] = useState(
    Boolean(id && requestedHistory),
  )
  const [historyTargetVersion, setHistoryTargetVersion] = useState<
    number | null
  >(id && requestedHistory ? requestedVersion : null)
  const [prevHistoryParam, setPrevHistoryParam] = useState(
    `${id ?? ''}:${requestedHistory}:${requestedVersion ?? ''}`,
  )
  const jsonTriggerRef = useRef<HTMLButtonElement>(null)
  const jsonCloseRef = useRef<HTMLButtonElement>(null)
  const historyTriggerRef = useRef<HTMLButtonElement>(null)
  const historyParamKey = `${id ?? ''}:${requestedHistory}:${requestedVersion ?? ''}`
  if (historyParamKey !== prevHistoryParam) {
    setPrevHistoryParam(historyParamKey)
    if (id && requestedHistory) {
      setHistoryOpen(true)
      setHistoryTargetVersion(requestedVersion)
    } else if (!id) {
      setHistoryOpen(false)
      setHistoryTargetVersion(null)
    }
  }
  const routeKey = id ? `edit:${id}` : `new:${linkedSymbol}`
  const [prevRouteKey, setPrevRouteKey] = useState(routeKey)
  const [undoSnapshot, setUndoSnapshot] = useState<{
    definition: RuleDefinition
    symbolsText: string
  } | null>(null)
  const [assistantResetKey, setAssistantResetKey] = useState(0)

  let effectiveDefinitionState = definition
  let effectiveSymbolsText = symbolsText
  let effectiveBaselineSnapshot = baselineSnapshot

  if (routeKey !== prevRouteKey) {
    setPrevRouteKey(routeKey)
    if (!id) {
      const nextSymbols = linkedSymbol
        ? [linkedSymbol]
        : defaultDefinition.symbols
      const nextDef = { ...defaultDefinition, symbols: nextSymbols }
      const nextBaseline = serializeDefinition(nextDef, nextSymbols)
      setDefinition(nextDef)
      setSymbolsText(nextSymbols.join(', '))
      setBaselineSnapshot(nextBaseline)
      effectiveDefinitionState = nextDef
      effectiveSymbolsText = nextSymbols.join(', ')
      effectiveBaselineSnapshot = nextBaseline
    } else {
      const nextBaseline = serializeDefinition(
        definition,
        parseSymbols(symbolsText),
      )
      setBaselineSnapshot(nextBaseline)
      effectiveBaselineSnapshot = nextBaseline
    }
    setUndoSnapshot(null)
    setAssistantResetKey((count) => count + 1)
  }

  const parsedSymbols = useMemo(
    () => parseSymbols(effectiveSymbolsText),
    [effectiveSymbolsText],
  )
  const effectiveDefinition = useMemo(
    () => ({ ...effectiveDefinitionState, symbols: parsedSymbols }),
    [effectiveDefinitionState, parsedSymbols],
  )
  const currentSnapshot = useMemo(
    () => serializeDefinition(effectiveDefinitionState, parsedSymbols),
    [effectiveDefinitionState, parsedSymbols],
  )

  const readOnly = Boolean(strategy.data?.is_template)
  const canToggle = Boolean(id && strategy.data && !readOnly)
  const isEnabled = Boolean(strategy.data?.enabled)
  const isReady = !id || Boolean(strategy.data)
  const isDirty =
    !readOnly && isReady && currentSnapshot !== effectiveBaselineSnapshot

  const applyServerStrategy = (loadedStrategy: Strategy) => {
    setUndoSnapshot(null)
    setAssistantResetKey((count) => count + 1)
    const loaded = loadedStrategy.definition
    const normalized = parseSymbols(loaded.symbols.join(', '))
    setDefinition(loaded)
    setSymbolsText(loaded.symbols.join(', '))
    setBaselineSnapshot(serializeDefinition(loaded, normalized))
  }

  const { hasRemoteUpdate, reloadFromServer, keepLocalDraft, markSynced } =
    useDirtyFormSync({
      data: id ? strategy.data : undefined,
      isDirty,
      resetKey: routeKey,
      getSnapshot: serializeStrategyServer,
      onSync: applyServerStrategy,
    })

  const unsavedGuard = useUnsavedChangesGuard({
    isDirty,
    title: '放弃未保存的策略修改？',
    description:
      '当前策略有未保存的修改，离开页面将丢失这些更改。确定要放弃修改并继续吗？',
  })

  const save = useMutation({
    mutationFn: (after: 'stay' | 'backtest' = 'stay') => {
      void after
      return api<Strategy>(id ? `/api/strategies/${id}` : '/api/strategies', {
        method: id ? 'PUT' : 'POST',
        body: JSON.stringify({ definition: effectiveDefinition }),
      })
    },
    onSuccess: (saved, after) => {
      const normalized = parseSymbols(saved.definition.symbols.join(', '))
      setDefinition(saved.definition)
      setSymbolsText(saved.definition.symbols.join(', '))
      setBaselineSnapshot(serializeDefinition(saved.definition, normalized))
      markSynced(saved)
      unsavedGuard.allowNextNavigation()
      setUndoSnapshot(null)
      setAssistantResetKey((count) => count + 1)
      queryClient.invalidateQueries({ queryKey: ['strategies'] })
      queryClient.invalidateQueries({ queryKey: ['strategy', saved.id] })
      toast.success(id ? '策略新版本已保存' : '策略已创建并保存')
      if (after === 'backtest') {
        navigate(`/backtests?strategy=${saved.id}`)
      } else {
        navigate(`/strategies/${saved.id}`, { replace: true })
      }
    },
    onError: (err) => {
      toast.error(formatErrorMessage(err, '保存策略失败'))
    },
  })

  const [activationOpen, setActivationOpen] = useState(false)
  const [activationError, setActivationError] = useState('')
  const activationLockRef = useRef(false)

  const toggleEnabled = useMutation({
    mutationFn: (action: 'enable' | 'disable') =>
      api<Strategy>(`/api/strategies/${id}/${action}`, { method: 'POST' }),
    onSuccess: (updated, action) => {
      markSynced(updated)
      setActivationOpen(false)
      setActivationError('')
      queryClient.invalidateQueries({ queryKey: ['strategies'] })
      queryClient.invalidateQueries({ queryKey: ['strategy', id] })
      toast.success(
        action === 'enable'
          ? `策略已启用${tradingMode.copy.tradingLabel}`
          : '策略已停止',
      )
    },
    onError: (err, action) => {
      const msg = formatErrorMessage(
        err,
        action === 'enable'
          ? '启用策略失败，请稍后重试'
          : '停止策略失败，请稍后重试',
      )
      if (activationOpen) {
        setActivationError(msg)
      }
      toast.error(msg)
    },
    onSettled: () => {
      activationLockRef.current = false
    },
  })

  const saveAndEnable = useMutation({
    mutationFn: async () => {
      const saved = await api<Strategy>(`/api/strategies/${id}`, {
        method: 'PUT',
        body: JSON.stringify({ definition: effectiveDefinition }),
      })
      const enabled = await api<Strategy>(
        `/api/strategies/${saved.id}/enable`,
        {
          method: 'POST',
        },
      )
      return { saved, enabled }
    },
    onSuccess: ({ saved, enabled }) => {
      const normalized = parseSymbols(saved.definition.symbols.join(', '))
      setDefinition(saved.definition)
      setSymbolsText(saved.definition.symbols.join(', '))
      setBaselineSnapshot(serializeDefinition(saved.definition, normalized))
      markSynced(enabled)
      unsavedGuard.allowNextNavigation()
      setUndoSnapshot(null)
      setAssistantResetKey((count) => count + 1)
      setActivationOpen(false)
      setActivationError('')
      queryClient.invalidateQueries({ queryKey: ['strategies'] })
      queryClient.invalidateQueries({ queryKey: ['strategy', saved.id] })
      toast.success(`已保存新版本并启用${tradingMode.copy.tradingLabel}`)
    },
    onError: (err) => {
      const msg = formatErrorMessage(err, '保存并启用策略失败，请稍后重试')
      setActivationError(msg)
      toast.error(msg)
    },
    onSettled: () => {
      activationLockRef.current = false
    },
  })

  const activationPending = toggleEnabled.isPending || saveAndEnable.isPending

  const saveAsNew = useMutation({
    mutationFn: () =>
      api<Strategy>('/api/strategies', {
        method: 'POST',
        body: JSON.stringify({
          definition: {
            ...effectiveDefinition,
            name: `${effectiveDefinition.name} (副本)`,
          },
        }),
      }),
    onSuccess: (created) => {
      const normalized = parseSymbols(created.definition.symbols.join(', '))
      setDefinition(created.definition)
      setSymbolsText(created.definition.symbols.join(', '))
      setBaselineSnapshot(serializeDefinition(created.definition, normalized))
      markSynced(created)
      unsavedGuard.allowNextNavigation()
      setUndoSnapshot(null)
      setAssistantResetKey((count) => count + 1)
      queryClient.invalidateQueries({ queryKey: ['strategies'] })
      toast.success('已另存为新策略')
      navigate(`/strategies/${created.id}`)
    },
    onError: (err) => {
      toast.error(formatErrorMessage(err, '另存为新策略失败'))
    },
  })

  const clone = useMutation({
    mutationFn: () =>
      api<Strategy>(`/api/strategies/${id}/clone`, { method: 'POST' }),
    onSuccess: (cloned) => {
      queryClient.invalidateQueries({ queryKey: ['strategies'] })
      if (cloned?.id) navigate(`/strategies/${cloned.id}`)
    },
  })

  if (id && strategy.isLoading) return <Loading label="正在读取策略定义" />
  if (strategy.error) {
    return (
      <ErrorPanel
        title="暂时无法读取策略定义"
        error={strategy.error}
        onRetry={() => strategy.refetch()}
        retrying={strategy.isFetching}
        secondaryAction={{ label: '返回策略库', to: '/strategies' }}
      />
    )
  }
  const bracket = Boolean(
    definition.order.stop_loss && definition.order.take_profit,
  )
  const trailing = Boolean(definition.order.trailing_stop)
  const kind = tradeKind(definition)
  const positionUnit =
    definition.position.mode === 'fixed_notional'
      ? 'USD'
      : definition.position.mode === 'fixed_qty'
        ? kind === 'option'
          ? '张'
          : '股'
        : '%'
  const orderHint =
    kind === 'short'
      ? '做空策略：信号成立后卖出开空，离场时买入平空；只用整股。'
      : kind === 'option'
        ? '期权策略：按权利金预算买入整张合约，当日有效。'
        : '策略只做多；信号生成后在下一次执行阶段提交订单。'

  const handleBack = () => {
    navigate('/strategies')
  }

  const handleToggleClick = () => {
    if (activationPending || activationLockRef.current) return
    if (isEnabled) {
      activationLockRef.current = true
      toggleEnabled.mutate('disable')
      return
    }
    if (
      needsStrategyActivationDialog({
        isLive: tradingMode.isLive,
        isDirty,
      })
    ) {
      setActivationError('')
      setActivationOpen(true)
      return
    }
    activationLockRef.current = true
    toggleEnabled.mutate('enable')
  }

  const saveLockedConflict =
    Boolean(id && !readOnly) &&
    save.error instanceof ApiError &&
    save.error.status === 409

  return (
    <>
      <PageHeader
        eyebrow="RULE DEFINITION V1"
        title={id ? '策略规则编辑器' : '创建量化策略'}
        description="使用递归条件树组合价格、成交量和技术指标。所有条件在完成K线后计算。"
        actions={
          <>
            {id && strategy.data && (
              <>
                <Badge tone="info">v{strategy.data.version}</Badge>
                <Button
                  ref={historyTriggerRef}
                  type="button"
                  variant="ghost"
                  onClick={() => {
                    setHistoryTargetVersion(null)
                    setHistoryOpen(true)
                  }}
                >
                  <History size={14} />
                  版本历史
                </Button>
              </>
            )}
            <Button
              ref={jsonTriggerRef}
              type="button"
              variant="ghost"
              onClick={() => setJsonOpen((open) => !open)}
            >
              <Code2 size={14} />
              查看 JSON
            </Button>
            <Button type="button" variant="ghost" onClick={handleBack}>
              <ArrowLeft size={14} />
              返回策略库
            </Button>
            {id && (
              <Link to={`/backtests?strategy=${id}`}>
                <Button type="button" variant="ghost">
                  <BarChart3 size={14} />
                  去回测
                </Button>
              </Link>
            )}
            <Button
              type="button"
              variant="secondary"
              disabled={!brokerConfigured || draftRunning}
              title={
                brokerConfigured
                  ? '不保存直接回测当前编辑草稿'
                  : '请先在设置页配置券商连接后再运行草稿回测'
              }
              onClick={() => {
                setPreviewTab('backtest')
                setDraftRunOverride(null)
                setDraftRunNonce((n) => n + 1)
              }}
            >
              {draftRunning ? (
                <LoaderCircle className="spin" size={14} />
              ) : (
                <FlaskConical size={14} />
              )}
              {draftRunning ? '草稿回测中...' : '回测草稿'}
            </Button>
            {canToggle && (
              <Button
                type="button"
                variant={isEnabled ? 'danger' : 'secondary'}
                disabled={activationPending}
                onClick={handleToggleClick}
              >
                {activationPending ? (
                  <LoaderCircle className="spin" size={13} />
                ) : isEnabled ? (
                  <Square size={13} />
                ) : (
                  <Play size={13} />
                )}
                {activationPending
                  ? isEnabled
                    ? '正在停止...'
                    : '正在启用...'
                  : isEnabled
                    ? '停止策略'
                    : tradingMode.copy.strategyEnableButton}
              </Button>
            )}
            {canToggle && isEnabled && (
              <Link to={`/trading?strategy=${id}`}>
                <Button type="button" variant="ghost">
                  <Bot size={14} />
                  前往自动交易
                </Button>
              </Link>
            )}
            <Button
              type="button"
              variant="secondary"
              disabled={save.isPending || readOnly}
              onClick={() => save.mutate('backtest')}
            >
              <FlaskConical size={14} />
              保存并回测
            </Button>
            <Button
              type="button"
              disabled={save.isPending || readOnly}
              onClick={() => save.mutate('stay')}
            >
              {save.isPending ? (
                <LoaderCircle className="spin" size={14} />
              ) : (
                <Save size={14} />
              )}
              {save.isPending ? '正在保存...' : '保存新版本'}
            </Button>
            {isDirty && (
              <span className="unsaved-pill" role="status">
                <span className="unsaved-pill-dot" aria-hidden="true" />
                未保存更改
              </span>
            )}
          </>
        }
      />
      {hasRemoteUpdate && (
        <RemoteUpdateBanner
          onReload={reloadFromServer}
          onKeepDraft={keepLocalDraft}
          style={{ marginBottom: 16 }}
        />
      )}
      {readOnly && (
        <Callout
          variant="info"
          className="readonly-banner"
          style={{ marginBottom: 16 }}
        >
          <span>内置模板保持只读。点击右侧按钮可复制为自定义策略并编辑。</span>
          <Button
            type="button"
            variant="secondary"
            disabled={clone.isPending}
            onClick={() => clone.mutate()}
          >
            <Copy size={14} />
            {clone.isPending ? '正在复制...' : '复制并编辑'}
          </Button>
        </Callout>
      )}
      {clone.error && (
        <div style={{ marginBottom: 16 }}>
          <ErrorPanel error={clone.error} />
        </div>
      )}
      {save.error && (
        <div style={{ marginBottom: 16 }} className="stack">
          <ErrorPanel error={save.error} />
          {saveLockedConflict && (
            <Callout variant="warning" className="readonly-banner">
              <span>
                当前策略因持仓或开放订单已锁定，可将其另存为新策略继续迭代，无需平仓。
              </span>
              <Button
                type="button"
                variant="secondary"
                disabled={saveAsNew.isPending}
                onClick={() => saveAsNew.mutate()}
              >
                <Copy size={14} />
                {saveAsNew.isPending ? '正在另存...' : '另存为新策略'}
              </Button>
            </Callout>
          )}
        </div>
      )}
      {toggleEnabled.error && !activationOpen && (
        <div style={{ marginBottom: 16 }}>
          <ErrorPanel error={toggleEnabled.error} />
        </div>
      )}
      <StrategyAssistant
        key={`${id ?? `new:${linkedSymbol}`}:${assistantResetKey}`}
        current={
          id || isDirty || Boolean(linkedSymbol) ? effectiveDefinition : null
        }
        disabled={readOnly}
        backtestDisabled={!brokerConfigured || draftRunning}
        onDraft={(draft) => {
          setUndoSnapshot({ definition, symbolsText })
          setDefinition(draft)
          setSymbolsText(draft.symbols.join(', '))
        }}
        onDraftAndBacktest={(draft) => {
          setUndoSnapshot({ definition, symbolsText })
          setDefinition(draft)
          setSymbolsText(draft.symbols.join(', '))
          setPreviewTab('backtest')
          setDraftRunOverride(draft)
          setDraftRunNonce((n) => n + 1)
        }}
      />
      {undoSnapshot && (
        <Callout
          variant="info"
          className="readonly-banner"
          style={{ marginBottom: 16 }}
        >
          <span>
            已将 AI
            草稿应用到编辑器（尚未保存）。如需恢复修改前的设置，可一键撤销。
          </span>
          <Button
            type="button"
            variant="secondary"
            onClick={() => {
              setDefinition(undoSnapshot.definition)
              setSymbolsText(undoSnapshot.symbolsText)
              setUndoSnapshot(null)
            }}
          >
            <Undo2 size={14} />
            撤销应用
          </Button>
        </Callout>
      )}
      <div className="editor-workspace">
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
                    hint="支持中英文逗号或空格分隔，启用策略合计最多30个代码"
                  >
                    <input
                      aria-label="股票池"
                      value={symbolsText}
                      disabled={readOnly}
                      onChange={(e) =>
                        setSymbolsText(e.target.value.toUpperCase())
                      }
                    />
                    <div className="symbol-presets" aria-label="常用股票池组合">
                      <span>常用组合:</span>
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
                      ].map((preset) => {
                        const active =
                          parseSymbols(symbolsText).join(', ') ===
                          parseSymbols(preset.symbols).join(', ')
                        return (
                          <button
                            key={preset.label}
                            type="button"
                            disabled={readOnly}
                            className={active ? 'active' : undefined}
                            onClick={() => setSymbolsText(preset.symbols)}
                          >
                            +{preset.label}
                          </button>
                        )
                      })}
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
                    <div
                      className="readonly-field"
                      aria-label="交易时段：美股常规交易时段"
                    >
                      <span className="readonly-field-value">
                        <Clock
                          size={15}
                          className="readonly-field-icon"
                          aria-hidden="true"
                        />
                        <span>美股常规交易时段</span>
                      </span>
                      <Lock
                        size={14}
                        className="readonly-field-lock"
                        aria-hidden="true"
                      />
                    </div>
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
                  disabled={readOnly}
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
                  disabled={readOnly}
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
                      disabled={readOnly}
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
                    <div className="input-with-unit">
                      <input
                        type="number"
                        step="0.1"
                        disabled={readOnly}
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
                      <span className="input-unit" data-testid="position-unit">
                        {positionUnit}
                      </span>
                    </div>
                  </Field>
                  <Field label="订单类型">
                    <select
                      disabled={readOnly}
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
                      disabled={readOnly}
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
                <ToggleSwitch
                  label="允许追加仓位"
                  hint="适合定投；达到最大建仓次数或仓位上限后停止。超过仓位上限的单笔加仓会被整单拒绝，不会自动缩量。"
                  checked={definition.position.allow_pyramiding}
                  disabled={readOnly}
                  onChange={(checked) =>
                    setDefinition({
                      ...definition,
                      position: {
                        ...definition.position,
                        allow_pyramiding: checked,
                      },
                    })
                  }
                />
                {definition.position.allow_pyramiding && (
                  <Field
                    label="最大建仓次数（含首次建仓）"
                    hint={tradingMode.copy.editorPyramidingHint}
                  >
                    <input
                      type="number"
                      min="1"
                      max="20"
                      disabled={readOnly}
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
                {kind !== 'option' && parsedSymbols.length > 1 && (
                  <div className="form-grid">
                    <Field
                      label="多个标的同时触发时"
                      hint={tradingMode.copy.editorAllocationHint}
                    >
                      <select
                        disabled={readOnly}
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
                        <option value="score">
                          按近期涨幅排序（强者优先）
                        </option>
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
                          disabled={readOnly}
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
                  <ToggleSwitch
                    label="Bracket 止损止盈"
                    hint={
                      kind === 'short'
                        ? '开空成交后由券商管理：止损在开空价上方，止盈在下方。'
                        : '买单成交后由当前券商管理止损和止盈。'
                    }
                    checked={bracket}
                    disabled={readOnly}
                    onChange={(checked) =>
                      setDefinition({
                        ...definition,
                        order: {
                          ...definition.order,
                          stop_loss: checked
                            ? { mode: 'percent', value: 2, atr_period: 14 }
                            : null,
                          take_profit: checked
                            ? { mode: 'percent', value: 4, atr_period: 14 }
                            : null,
                          trailing_stop: null,
                        },
                      })
                    }
                  />
                  {bracket && (
                    <div className="form-grid">
                      <Guard
                        label="止损"
                        disabled={readOnly}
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
                        disabled={readOnly}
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
                    <ToggleSwitch
                      label="独立移动止损"
                      hint="Alpaca 支持移动止损；当前 IBKR 接入暂不支持，启用时会拦截。"
                      checked={trailing}
                      disabled={readOnly}
                      onChange={(checked) =>
                        setDefinition({
                          ...definition,
                          order: {
                            ...definition.order,
                            trailing_stop: checked
                              ? { mode: 'percent', value: 3 }
                              : null,
                            stop_loss: null,
                            take_profit: null,
                          },
                        })
                      }
                    />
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
                      disabled={readOnly}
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
                      disabled={readOnly}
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
                      disabled={readOnly}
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
        </div>
        <aside className="editor-preview-sidebar">
          <DraftBacktestPanel
            definition={effectiveDefinition}
            currentSnapshot={currentSnapshot}
            brokerConfigured={brokerConfigured}
            activeTab={previewTab}
            onTabChange={setPreviewTab}
            runNonce={draftRunNonce}
            pendingRunDefinition={draftRunOverride}
            onPendingRunConsumed={() => setDraftRunOverride(null)}
            onRunningChange={setDraftRunning}
          />
        </aside>
      </div>
      <Drawer
        open={jsonOpen}
        onClose={() => setJsonOpen(false)}
        side="right"
        ariaLabelledBy="json-drawer-title"
        initialFocusRef={jsonCloseRef}
        returnFocusRef={jsonTriggerRef}
        backdropClassName="json-drawer-backdrop"
        panelClassName="json-drawer-panel"
      >
        <div className="json-drawer-header">
          <div>
            <h2 id="json-drawer-title">规则 JSON 预览</h2>
            <p>保存后使用 RuleDefinition v1 解释执行</p>
          </div>
          <Button
            ref={jsonCloseRef}
            type="button"
            variant="ghost"
            className="icon-button"
            aria-label="关闭"
            title="关闭"
            onClick={() => setJsonOpen(false)}
          >
            <X size={16} />
          </Button>
        </div>
        <div className="json-drawer-body">
          <pre className="json-preview">
            {JSON.stringify(effectiveDefinition, null, 2)}
          </pre>
        </div>
      </Drawer>
      <StrategyActivationDialog
        open={activationOpen}
        onClose={() => {
          if (!activationPending) {
            setActivationOpen(false)
            setActivationError('')
          }
        }}
        strategyName={strategy.data?.name || definition.name}
        savedSymbols={strategy.data?.definition.symbols || parsedSymbols}
        draftSymbols={parsedSymbols}
        tradingMode={tradingMode}
        isDirty={isDirty}
        pending={activationPending}
        error={activationError}
        onConfirmPrimary={() => {
          if (activationPending || activationLockRef.current) return
          activationLockRef.current = true
          setActivationError('')
          if (isDirty) {
            saveAndEnable.mutate()
          } else {
            toggleEnabled.mutate('enable')
          }
        }}
        onConfirmSecondary={
          isDirty
            ? () => {
                if (activationPending || activationLockRef.current) return
                activationLockRef.current = true
                setActivationError('')
                toggleEnabled.mutate('enable')
              }
            : undefined
        }
      />
      {id && strategy.data && (
        <StrategyVersionHistoryDrawer
          open={historyOpen}
          onClose={() => {
            setHistoryOpen(false)
            setHistoryTargetVersion(null)
            if (searchParams.has('history') || searchParams.has('version')) {
              const next = new URLSearchParams(searchParams)
              next.delete('history')
              next.delete('version')
              setSearchParams(next, { replace: true })
            }
          }}
          strategyId={id}
          currentVersion={strategy.data.version}
          currentDefinition={strategy.data.definition}
          isTemplate={readOnly}
          isDirty={isDirty}
          initialVersion={historyTargetVersion}
          returnFocusRef={historyTriggerRef}
          onRestored={(restored, sourceVersion) => {
            applyServerStrategy(restored)
            markSynced(restored)
            setHistoryOpen(false)
            setHistoryTargetVersion(null)
            if (searchParams.has('history') || searchParams.has('version')) {
              const next = new URLSearchParams(searchParams)
              next.delete('history')
              next.delete('version')
              setSearchParams(next, { replace: true })
            }
            toast.success(
              `已恢复历史版本 v${sourceVersion}，当前为 v${restored.version}`,
            )
          }}
        />
      )}
      <UnsavedChangesDialog {...unsavedGuard.dialogProps} />
    </>
  )
}

function Guard({
  label,
  value,
  onChange,
  disabled = false,
}: {
  label: string
  value: NonNullable<RuleDefinition['order']['stop_loss']>
  onChange: (value: NonNullable<RuleDefinition['order']['stop_loss']>) => void
  disabled?: boolean
}) {
  return (
    <div className="form-grid">
      <Field label={`${label}模式`}>
        <select
          disabled={disabled}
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
        <div className="input-with-unit">
          <input
            type="number"
            step="0.1"
            disabled={disabled}
            value={value.value}
            onChange={(e) =>
              onChange({ ...value, value: Number(e.target.value) })
            }
          />
          <span className="input-unit">
            {value.mode === 'atr' ? 'ATR' : '%'}
          </span>
        </div>
      </Field>
    </div>
  )
}
