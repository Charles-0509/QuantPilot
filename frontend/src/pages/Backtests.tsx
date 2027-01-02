import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ArrowDown,
  ArrowLeftRight,
  Bot,
  CheckCircle2,
  ChevronDown,
  Clock3,
  Copy,
  FlaskConical,
  Play,
  Rocket,
  RotateCcw,
  Settings2,
  Square,
} from 'lucide-react'
import { api, formatTime, money, number } from '../api'
import { formatErrorMessage } from '../errors'
import type {
  BacktestDecision,
  BacktestRun,
  BacktestSummary,
  ConnectionStatus,
  Strategy,
} from '../types'
import BrokerSetupGate from '../components/BrokerSetupGate'
import EquityChart from '../components/EquityChart'
import BacktestPriceChart from '../components/BacktestPriceChart'
import TableToolbar from '../components/TableToolbar'
import {
  isOptionSymbol,
  type ChartFocus,
} from '../components/backtestChartUtils'
import {
  Badge,
  Button,
  Callout,
  Card,
  Empty,
  ErrorPanel,
  Field,
  Loading,
  PageHeader,
  SubTabPanel,
  SubTabs,
} from '../components/UI'
import { useUrlTab } from '../components/urlTab'
import ConfirmDialog from '../components/ConfirmDialog'
import StrategyActivationDialog from '../components/StrategyActivationDialog'
import { needsStrategyActivationDialog } from '../components/strategyActivationUtils'
import { useTradingMode } from '../components/shellContext'
import { parseSymbols } from '../symbols'
import { shanghaiDateOffset } from '../time'
import { downloadCsv } from '../utils/csv'
import {
  BACKTEST_ADVANCED_RULES,
  hasErrors,
  numberInputAttrs,
  validateBacktestAdvanced,
} from '../validation'
import {
  DecisionsTable,
  FeedComparisonCard,
  IntrabarScenarios,
  PaperComparisonPanel,
} from '../components/BacktestInsights'
import ResearchPanel from '../components/ResearchPanel'
import type { FeedComparison, ScenarioSummary } from '../types'

const SYMBOL_PRESETS = [
  'GOOGL',
  'AAPL',
  'MSFT',
  'NVDA',
  'AMZN',
  'META',
  'TSLA',
  'SPY',
  'QQQ',
  'IWM',
]
const BENCHMARKS = [
  ['SPY', '标普500'],
  ['QQQ', '纳斯达克100'],
  ['IWM', '罗素2000小盘股'],
  ['DIA', '道琼斯工业指数'],
  ['VTI', '美国全市场'],
  ['VOO', '标普500低费率'],
  ['RSP', '标普500等权重'],
  ['XLK', '美国科技板块'],
] as const
const TRADE_PAGE_SIZE = 50
const HISTORY_PAGE_SIZE = 10
const BACKTEST_TABS = ['run', 'research', 'history'] as const
type BacktestTab = (typeof BACKTEST_TABS)[number]
type ResultTab = 'overview' | 'metrics' | 'trades'

function parameterSymbols(parameters?: Record<string, unknown>) {
  const value = parameters?.symbols
  return Array.isArray(value) ? value.map(String) : []
}

function parameterBenchmark(parameters?: Record<string, unknown>) {
  return String(parameters?.benchmark || 'SPY').toUpperCase()
}

function normalizeSymbolList(items: string[]): string[] {
  return Array.from(
    new Set(items.map((item) => item.trim().toUpperCase()).filter(Boolean)),
  ).sort()
}

function symbolsDiffer(a: string[], b: string[]): boolean {
  const normA = normalizeSymbolList(a)
  const normB = normalizeSymbolList(b)
  if (normA.length === 0 || normB.length === 0) return false
  if (normA.length !== normB.length) return true
  return normA.some((item, index) => item !== normB[index])
}

export default function Backtests() {
  const [searchParams] = useSearchParams()
  const [activeTab, setActiveTab] = useUrlTab<BacktestTab>(BACKTEST_TABS, 'run')
  const [resultTab, setResultTab] = useState<ResultTab>('overview')
  const [advancedOpen, setAdvancedOpen] = useState(false)
  const linkedStrategy = searchParams.get('strategy') || ''
  const linkedSymbol = searchParams.get('symbol') || ''
  const queryClient = useQueryClient()
  const tradingMode = useTradingMode()
  const [enableConfirmOpen, setEnableConfirmOpen] = useState(false)
  const [enableConfirmError, setEnableConfirmError] = useState('')
  const connection = useQuery({
    queryKey: ['connection'],
    queryFn: () => api<ConnectionStatus>('/api/connection'),
    retry: false,
    refetchInterval: 15000,
  })
  const brokerUnconfigured =
    connection.data?.configured === false ||
    connection.data?.state === 'unconfigured'
  const strategies = useQuery({
    queryKey: ['strategies'],
    queryFn: () => api<Strategy[]>('/api/strategies'),
    staleTime: 30_000,
  })
  const history = useQuery({
    queryKey: ['backtests'],
    queryFn: () => api<BacktestSummary[]>('/api/backtests'),
    refetchInterval: (query) =>
      query.state.data?.some((item) =>
        ['queued', 'running'].includes(item.status),
      )
        ? 1500
        : false,
  })
  const available = useMemo(() => strategies.data || [], [strategies.data])
  const [strategyId, setStrategyId] = useState(linkedStrategy)
  const [symbolInput, setSymbolInput] = useState(linkedSymbol.toUpperCase())
  const [symbolOverrideActive, setSymbolOverrideActive] = useState(
    Boolean(linkedSymbol),
  )
  const [benchmark, setBenchmark] = useState('SPY')
  const [dataFeed, setDataFeed] = useState<'sip' | 'iex'>('sip')
  const [compareFeed, setCompareFeed] = useState(false)
  const [start, setStart] = useState(shanghaiDateOffset(-365))
  const [end, setEnd] = useState(shanghaiDateOffset(-1))
  const [capital, setCapital] = useState(100000)
  const [slippage, setSlippage] = useState(5)
  const [commission, setCommission] = useState(0)
  const [activeRunId, setActiveRunId] = useState('')
  const [compareIds, setCompareIds] = useState<string[]>([])
  const [tradePage, setTradePage] = useState(0)
  const [tradeSearch, setTradeSearch] = useState('')
  const [tradeOutcomeFilter, setTradeOutcomeFilter] = useState<
    'all' | 'win' | 'loss'
  >('all')
  const [tradeSideFilter, setTradeSideFilter] = useState<
    'all' | 'long' | 'short'
  >('all')
  const [tradeSortBy, setTradeSortBy] = useState<
    'entry_time' | 'exit_time' | 'pnl' | 'qty' | 'entry_price' | 'exit_price'
  >('entry_time')
  const [tradeSortDir, setTradeSortDir] = useState<'asc' | 'desc'>('desc')
  const [clonedNotice, setClonedNotice] = useState<{
    id: string
    name: string
  } | null>(null)
  const [syncedNotice, setSyncedNotice] = useState<string | null>(null)
  const [handoffConfirm, setHandoffConfirm] = useState<
    'sync_symbols' | 'enable_with_override' | null
  >(null)
  const [handoffDialogError, setHandoffDialogError] = useState('')
  const [activeChartSymbol, setActiveChartSymbol] = useState('')
  const [selectedFocus, setSelectedFocus] = useState<ChartFocus | null>(null)
  const [showSignalMarkers, setShowSignalMarkers] = useState(false)
  const priceChartSectionRef = useRef<HTMLDivElement | null>(null)

  const [prevLinked, setPrevLinked] = useState(
    `${linkedStrategy}:${linkedSymbol}`,
  )
  const currentLinked = `${linkedStrategy}:${linkedSymbol}`
  if (currentLinked !== prevLinked) {
    setPrevLinked(currentLinked)
    setSymbolOverrideActive(Boolean(linkedSymbol))
    if (linkedStrategy) setStrategyId(linkedStrategy)
  }

  if (!strategyId && available[0]) {
    setStrategyId(available[0].id)
  }

  const selectedStrategy = available.find(
    (strategy) => strategy.id === strategyId,
  )
  const symbolSyncKey = `${selectedStrategy?.id ?? ''}:${linkedStrategy}:${linkedSymbol}:${symbolOverrideActive}`
  const [prevSymbolSyncKey, setPrevSymbolSyncKey] = useState('')
  if (symbolSyncKey !== prevSymbolSyncKey) {
    setPrevSymbolSyncKey(symbolSyncKey)
    if (selectedStrategy) {
      if (
        symbolOverrideActive &&
        linkedSymbol &&
        (!linkedStrategy || selectedStrategy.id === linkedStrategy)
      ) {
        setSymbolInput(linkedSymbol.toUpperCase())
      } else {
        setSymbolInput(selectedStrategy.definition.symbols.join(', '))
      }
    }
  }

  if (!activeRunId && history.data?.[0]) {
    setActiveRunId(history.data[0].id)
  }

  const detail = useQuery({
    queryKey: ['backtest', activeRunId],
    queryFn: () => api<BacktestRun>(`/api/backtests/${activeRunId}`),
    enabled: Boolean(activeRunId),
    refetchInterval: (query) =>
      ['queued', 'running'].includes(query.state.data?.status || '')
        ? 1000
        : false,
  })

  const symbols = useMemo(() => parseSymbols(symbolInput), [symbolInput])
  const symbolError =
    symbols.length === 0
      ? '至少填写一个回测标的'
      : symbols.length > 10
        ? '单次回测最多支持10个标的'
        : symbols.some((symbol) => !/^[A-Z][A-Z0-9.-]{0,14}$/.test(symbol))
          ? '股票代码格式不正确'
          : ''

  const run = useMutation({
    mutationFn: () =>
      api<BacktestSummary>('/api/backtests', {
        method: 'POST',
        body: JSON.stringify({
          strategy_id: strategyId,
          symbols,
          start: new Date(`${start}T00:00:00Z`).toISOString(),
          end: new Date(`${end}T23:59:59Z`).toISOString(),
          initial_cash: capital,
          slippage_bps: slippage,
          commission,
          benchmark,
          data_feed: dataFeed,
          compare_feed: compareFeed,
        }),
      }),
    onSuccess: (created) => {
      setActiveRunId(created.id)
      setTradePage(0)
      queryClient.setQueryData<BacktestRun>(['backtest', created.id], {
        ...created,
        equity_curve: [],
        benchmark_curve: [],
        trades: [],
      })
      queryClient.invalidateQueries({ queryKey: ['backtests'] })
    },
  })

  const toggleStrategy = useMutation({
    mutationFn: ({
      id,
      action,
    }: {
      id: string
      action: 'enable' | 'disable'
    }) => api<Strategy>(`/api/strategies/${id}/${action}`, { method: 'POST' }),
    onSuccess: (_updated, variables) => {
      queryClient.invalidateQueries({ queryKey: ['strategies'] })
      queryClient.invalidateQueries({ queryKey: ['strategy', variables.id] })
    },
  })

  const cloneTemplate = useMutation({
    mutationFn: (id: string) =>
      api<Strategy>(`/api/strategies/${id}/clone`, { method: 'POST' }),
    onSuccess: (created) => {
      queryClient.invalidateQueries({ queryKey: ['strategies'] })
      setClonedNotice({ id: created.id, name: created.name })
    },
  })

  const syncOverrideSymbols = useMutation({
    mutationFn: async ({
      strategy,
      nextSymbols,
      enableAfter,
    }: {
      strategy: Strategy
      nextSymbols: string[]
      enableAfter: boolean
    }) => {
      const updated = await api<Strategy>(`/api/strategies/${strategy.id}`, {
        method: 'PUT',
        body: JSON.stringify({
          definition: {
            ...strategy.definition,
            symbols: nextSymbols,
          },
        }),
      })
      if (enableAfter) {
        await api<Strategy>(`/api/strategies/${strategy.id}/enable`, {
          method: 'POST',
        })
      }
      return { updated, enableAfter, nextSymbols }
    },
    onSuccess: ({ updated, enableAfter, nextSymbols }) => {
      queryClient.invalidateQueries({ queryKey: ['strategies'] })
      queryClient.invalidateQueries({ queryKey: ['strategy', updated.id] })
      setSyncedNotice(
        enableAfter
          ? `已将股票池同步为 ${nextSymbols.join('、')} 并启用${tradingMode.copy.tradingLabel}。`
          : `已将策略「${updated.name}」的股票池同步为 ${nextSymbols.join('、')}。`,
      )
    },
  })

  const result = detail.data
  const resultStatusKey = `${result?.id ?? ''}:${result?.status ?? ''}`
  const [prevResultStatusKey, setPrevResultStatusKey] =
    useState(resultStatusKey)
  if (resultStatusKey !== prevResultStatusKey) {
    setPrevResultStatusKey(resultStatusKey)
    setTradePage(0)
    setSelectedFocus(null)
    setClonedNotice(null)
    setSyncedNotice(null)
  }
  const resultId = result?.id
  const resultStatus = result?.status
  useEffect(() => {
    if (
      resultId &&
      resultStatus &&
      ['completed', 'failed'].includes(resultStatus)
    ) {
      queryClient.invalidateQueries({ queryKey: ['backtests'] })
    }
  }, [queryClient, resultId, resultStatus])

  const metrics = result?.metrics || {}
  const scalarMetrics = Object.entries(metrics).filter(
    ([, value]) => value == null || typeof value === 'number',
  )
  const scenarios = (metrics as Record<string, unknown>).intrabar_scenarios as
    { conservative: ScenarioSummary; optimistic: ScenarioSummary } | undefined
  const feedComparison = (metrics as Record<string, unknown>)
    .feed_comparison as FeedComparison | undefined
  const running = Boolean(
    result && ['queued', 'running'].includes(result.status),
  )
  const trades = useMemo(() => result?.trades || [], [result?.trades])
  const filteredTrades = useMemo(() => {
    const q = tradeSearch.trim().toLowerCase()
    const list = trades.filter((trade) => {
      const pnl = Number(trade.pnl ?? 0)
      if (tradeOutcomeFilter === 'win' && pnl <= 0) return false
      if (tradeOutcomeFilter === 'loss' && pnl >= 0) return false
      const side = String(trade.side || 'long').toLowerCase()
      if (tradeSideFilter === 'long' && side === 'short') return false
      if (tradeSideFilter === 'short' && side !== 'short') return false
      if (q) {
        const hay = `${trade.symbol ?? ''} ${trade.reason ?? ''}`.toLowerCase()
        if (!hay.includes(q)) return false
      }
      return true
    })
    const factor = tradeSortDir === 'asc' ? 1 : -1
    return [...list].sort((a, b) => {
      if (tradeSortBy === 'entry_time' || tradeSortBy === 'exit_time') {
        return (
          String(a[tradeSortBy] || '').localeCompare(
            String(b[tradeSortBy] || ''),
          ) * factor
        )
      }
      return (
        (Number(a[tradeSortBy] ?? 0) - Number(b[tradeSortBy] ?? 0)) * factor
      )
    })
  }, [
    tradeOutcomeFilter,
    tradeSearch,
    tradeSideFilter,
    tradeSortBy,
    tradeSortDir,
    trades,
  ])
  const tradePageCount = Math.max(
    1,
    Math.ceil(filteredTrades.length / TRADE_PAGE_SIZE),
  )
  const safeTradePage = Math.min(tradePage, tradePageCount - 1)
  const visibleTrades = filteredTrades.slice(
    safeTradePage * TRADE_PAGE_SIZE,
    (safeTradePage + 1) * TRADE_PAGE_SIZE,
  )
  const exportBacktestTradesCsv = () => {
    downloadCsv(
      `backtest-trades-${result?.id || 'run'}.csv`,
      [
        '代码',
        '方向',
        '入场时间',
        '离场时间',
        '数量',
        '开仓价',
        '平仓价',
        '盈亏',
        '原因',
      ],
      filteredTrades.map((trade) => [
        trade.symbol ?? '',
        trade.side === 'short' ? '做空' : '做多',
        formatTime(String(trade.entry_time || '')),
        formatTime(String(trade.exit_time || '')),
        trade.qty ?? '',
        trade.entry_price ?? '',
        trade.exit_price ?? '',
        trade.pnl ?? '',
        trade.reason ?? '',
      ]),
    )
  }
  const resultBenchmark = parameterBenchmark(result?.parameters)
  const resultStrategy = result
    ? available.find((strategy) => strategy.id === result.strategy_id)
    : undefined
  const resultSymbols = useMemo(() => {
    const savedResultSymbols = parameterSymbols(result?.parameters)
    return savedResultSymbols.length
      ? savedResultSymbols
      : resultStrategy?.definition.symbols || []
  }, [result?.parameters, resultStrategy])
  const hasSymbolOverride = Boolean(
    resultStrategy &&
    !resultStrategy.is_template &&
    symbolsDiffer(resultSymbols, resultStrategy.definition.symbols),
  )
  const toggleCompareId = (id: string) => {
    setCompareIds((prev) => {
      if (prev.includes(id)) return prev.filter((item) => item !== id)
      if (prev.length >= 2) return [prev[1], id]
      return [...prev, id]
    })
  }
  const savedDefinition = (result?.parameters?.strategy_definition ||
    undefined) as Record<string, unknown> | undefined
  const isOptionRun =
    savedDefinition?.instrument === 'option' ||
    resultStrategy?.definition.instrument === 'option'
  const resultTimeframe = String(
    savedDefinition?.timeframe ||
      resultStrategy?.definition.timeframe ||
      '1Day',
  )
  const hasSnapshot = Boolean(result?.parameters?.dataset_sha256)
  const chartSymbols = useMemo(() => {
    const ordered: string[] = []
    const push = (sym: string) => {
      const normalized = sym.trim().toUpperCase()
      if (
        !normalized ||
        isOptionSymbol(normalized) ||
        ordered.includes(normalized)
      )
        return
      ordered.push(normalized)
    }
    resultSymbols.forEach(push)
    trades.forEach((trade) => push(String(trade.symbol || '')))
    ;(result?.decisions || []).forEach((decision) => push(decision.symbol))
    return ordered
  }, [resultSymbols, trades, result?.decisions])

  const effectiveChartSymbol =
    activeChartSymbol && chartSymbols.includes(activeChartSymbol)
      ? activeChartSymbol
      : chartSymbols[0] || ''

  const focusTrade = (
    trade: Record<string, string | number>,
    rowKey: string,
  ) => {
    const sym = String(trade.symbol || '')
      .trim()
      .toUpperCase()
    if (!sym || isOptionSymbol(sym)) return
    setActiveChartSymbol(sym)
    setSelectedFocus({
      kind: 'trade',
      id: rowKey,
      symbol: sym,
      entryTime: String(trade.entry_time || ''),
      exitTime: String(trade.exit_time || ''),
      entryPrice: Number(trade.entry_price),
      exitPrice: Number(trade.exit_price),
      side: trade.side ? String(trade.side) : undefined,
      pnl: trade.pnl != null ? Number(trade.pnl) : undefined,
      reason: trade.reason ? String(trade.reason) : undefined,
    })
    priceChartSectionRef.current?.scrollIntoView({
      behavior: 'smooth',
      block: 'nearest',
    })
  }

  const focusDecision = (decision: BacktestDecision, rowKey: string) => {
    const sym = decision.symbol.trim().toUpperCase()
    if (!sym || isOptionSymbol(sym)) return
    setActiveChartSymbol(sym)
    if (decision.status !== 'filled') {
      setShowSignalMarkers(true)
    }
    setSelectedFocus({
      kind: 'decision',
      id: rowKey,
      symbol: sym,
      signalTime: decision.signal_time,
      fillTime: decision.fill_time,
      signalPrice: decision.signal_price,
      fillPrice: decision.fill_price,
      action: decision.action,
      status: decision.status,
      reason: decision.reason,
    })
    priceChartSectionRef.current?.scrollIntoView({
      behavior: 'smooth',
      block: 'nearest',
    })
  }

  const strategyNames = useMemo(
    () => new Map(available.map((item) => [item.id, item.name])),
    [available],
  )

  const advancedErrors = useMemo(
    () =>
      validateBacktestAdvanced({
        initial_cash: capital,
        slippage_bps: slippage,
        commission,
      }),
    [capital, slippage, commission],
  )
  const hasAdvancedErrors = hasErrors(advancedErrors)

  const [prevHasAdvancedErrors, setPrevHasAdvancedErrors] =
    useState(hasAdvancedErrors)
  if (hasAdvancedErrors !== prevHasAdvancedErrors) {
    setPrevHasAdvancedErrors(hasAdvancedErrors)
    if (hasAdvancedErrors) {
      setAdvancedOpen(true)
    }
  }

  if (strategies.isLoading) return <Loading label="正在载入策略" />
  if (strategies.error) {
    return (
      <ErrorPanel
        title="暂时无法加载策略列表"
        error={strategies.error}
        onRetry={() => strategies.refetch()}
        retrying={strategies.isFetching}
        secondaryAction={{ label: '返回总览', to: '/' }}
      />
    )
  }

  const submit = () => {
    if (hasAdvancedErrors) {
      setAdvancedOpen(true)
      return
    }
    if (
      brokerUnconfigured ||
      !selectedStrategy ||
      symbolError ||
      !start ||
      !end ||
      start >= end
    )
      return
    run.mutate()
  }

  return (
    <>
      <PageHeader
        eyebrow="BACKTEST LAB / ASYNC ENGINE"
        title="回测实验室"
        description="把同一套策略规则临时应用到不同股票或ETF；任务在后台计算，离开页面也不会阻塞交易控制台。"
        actions={
          <>
            <Badge tone="info">曲线智能降采样</Badge>
            <Badge tone="neutral">默认滑点 5 bps</Badge>
          </>
        }
      />

      {brokerUnconfigured && (
        <BrokerSetupGate
          variant="card"
          badge="需要券商连接"
          title="连接券商模拟账户，解锁历史行情与回测计算"
          description="当前可自由浏览策略模板与配置参数；完成 Alpaca Paper 或 IBKR 模拟连接后，即可拉取历史 K 线并运行回测。"
          actionLabel="配置券商连接 →"
          secondaryAction={{ label: '先浏览策略库', to: '/strategies' }}
        />
      )}

      <SubTabs
        idPrefix="backtests-tabs"
        ariaLabel="回测实验室分区"
        value={activeTab}
        onChange={setActiveTab}
        tabs={[
          { id: 'run', label: '单次回测' },
          { id: 'research', label: '样本外研究' },
          {
            id: 'history',
            label: '历史记录',
            badge: history.data?.length ? (
              <Badge tone="neutral">{history.data.length}</Badge>
            ) : undefined,
          },
        ]}
      />

      {activeTab === 'run' && (
        <SubTabPanel idPrefix="backtests-tabs" tabId="run">
          <Card style={{ marginBottom: 16 }}>
            <div className="form-section">
              <div className="form-section-title">
                <div>
                  <h3>配置回测任务</h3>
                  <p>
                    历史行情来自 Alpaca，默认用 SIP
                    全市场数据；覆盖标的只影响本次回测，不会修改原策略。
                  </p>
                </div>
                <FlaskConical size={19} color="#3df6de" />
              </div>
              <div className="backtest-core-grid">
                <Field label="选择策略">
                  <select
                    aria-label="选择策略"
                    value={strategyId}
                    onChange={(event) => {
                      setSymbolOverrideActive(false)
                      setStrategyId(event.target.value)
                    }}
                  >
                    {available.map((strategy) => (
                      <option value={strategy.id} key={strategy.id}>
                        {strategy.name}
                        {strategy.is_template ? '（模板）' : ''}
                      </option>
                    ))}
                  </select>
                </Field>
                <Field label="回测标的">
                  <input
                    aria-label="回测标的"
                    value={symbolInput}
                    onChange={(event) =>
                      setSymbolInput(event.target.value.toUpperCase())
                    }
                    placeholder="例如 GOOGL 或 AAPL, MSFT"
                  />
                </Field>
                <Field label="对比基准">
                  <select
                    aria-label="对比基准"
                    value={benchmark}
                    onChange={(event) => setBenchmark(event.target.value)}
                  >
                    {BENCHMARKS.map(([symbol, label]) => (
                      <option key={symbol} value={symbol}>
                        {symbol} · {label}
                      </option>
                    ))}
                  </select>
                </Field>
                <Field label="开始日期">
                  <input
                    aria-label="开始日期"
                    type="date"
                    value={start}
                    onChange={(event) => setStart(event.target.value)}
                  />
                </Field>
                <Field label="结束日期">
                  <input
                    aria-label="结束日期"
                    type="date"
                    value={end}
                    onChange={(event) => setEnd(event.target.value)}
                  />
                </Field>
                <div className="backtest-submit">
                  <Button
                    disabled={
                      brokerUnconfigured ||
                      !selectedStrategy ||
                      Boolean(symbolError) ||
                      !start ||
                      !end ||
                      start >= end ||
                      (hasAdvancedErrors && advancedOpen) ||
                      run.isPending
                    }
                    title={
                      brokerUnconfigured
                        ? '请先在设置页配置券商连接后再运行回测'
                        : undefined
                    }
                    onClick={submit}
                  >
                    {run.isPending ? (
                      <RotateCcw className="spin" size={15} />
                    ) : (
                      <Play size={15} />
                    )}
                    {run.isPending ? '正在提交' : '运行回测'}
                  </Button>
                </div>
              </div>
              {brokerUnconfigured && (
                <p className="field-hint" style={{ marginTop: 8 }}>
                  请先完成券商连接配置以获取历史行情并启用「运行回测」。
                </p>
              )}

              <div className="backtest-toolbar">
                <div className="symbol-presets" aria-label="常用回测标的">
                  <span>快速选择</span>
                  {SYMBOL_PRESETS.map((symbol) => (
                    <button
                      type="button"
                      key={symbol}
                      className={
                        symbols.length === 1 && symbols[0] === symbol
                          ? 'active'
                          : ''
                      }
                      onClick={() => setSymbolInput(symbol)}
                    >
                      {symbol}
                    </button>
                  ))}
                  {selectedStrategy && (
                    <button
                      type="button"
                      onClick={() =>
                        setSymbolInput(
                          selectedStrategy.definition.symbols.join(', '),
                        )
                      }
                    >
                      恢复策略股票池
                    </button>
                  )}
                </div>
                <button
                  type="button"
                  className={`advanced-toggle${hasAdvancedErrors ? ' has-error' : ''}`}
                  aria-expanded={advancedOpen}
                  onClick={() => setAdvancedOpen((open) => !open)}
                >
                  <span>
                    高级参数 · {dataFeed.toUpperCase()} / $
                    {capital.toLocaleString()} / {slippage} bps
                  </span>
                  {hasAdvancedErrors && (
                    <span className="advanced-toggle-error">参数有误</span>
                  )}
                  <ChevronDown size={14} />
                </button>
              </div>

              {advancedOpen && (
                <div className="advanced-drawer">
                  <Field
                    label="行情数据"
                    hint="SIP 成交量覆盖全市场；盘中实盘信号用 IEX。"
                  >
                    <select
                      aria-label="行情数据"
                      value={dataFeed}
                      onChange={(event) =>
                        setDataFeed(event.target.value as 'sip' | 'iex')
                      }
                    >
                      <option value="sip">SIP 全市场（推荐）</option>
                      <option value="iex">IEX（与盘中实盘同源）</option>
                    </select>
                  </Field>
                  <Field
                    label="行情对照"
                    hint="同时用另一种行情回测并列出信号差异。"
                  >
                    <label
                      style={{
                        display: 'flex',
                        gap: 8,
                        alignItems: 'center',
                        minHeight: 40,
                      }}
                    >
                      <input
                        type="checkbox"
                        aria-label="对照另一种行情"
                        checked={compareFeed}
                        onChange={(event) =>
                          setCompareFeed(event.target.checked)
                        }
                        style={{ width: 16, minHeight: 16 }}
                      />
                      <span>
                        同时用 {dataFeed === 'sip' ? 'IEX' : 'SIP'} 对照
                      </span>
                    </label>
                  </Field>
                  <Field label="初始资金" error={advancedErrors.initial_cash}>
                    <input
                      aria-label="初始资金"
                      aria-invalid={Boolean(advancedErrors.initial_cash)}
                      type="number"
                      {...numberInputAttrs(
                        BACKTEST_ADVANCED_RULES.initial_cash,
                      )}
                      value={capital}
                      onChange={(event) =>
                        setCapital(Number(event.target.value))
                      }
                    />
                  </Field>
                  <Field
                    label="滑点（基点）"
                    error={advancedErrors.slippage_bps}
                  >
                    <input
                      aria-label="滑点（基点）"
                      aria-invalid={Boolean(advancedErrors.slippage_bps)}
                      type="number"
                      {...numberInputAttrs(
                        BACKTEST_ADVANCED_RULES.slippage_bps,
                      )}
                      value={slippage}
                      onChange={(event) =>
                        setSlippage(Number(event.target.value))
                      }
                    />
                  </Field>
                  <Field
                    label="每笔佣金（美元）"
                    error={advancedErrors.commission}
                  >
                    <input
                      aria-label="每笔佣金（美元）"
                      aria-invalid={Boolean(advancedErrors.commission)}
                      type="number"
                      {...numberInputAttrs(BACKTEST_ADVANCED_RULES.commission)}
                      value={commission}
                      onChange={(event) =>
                        setCommission(Number(event.target.value))
                      }
                    />
                  </Field>
                </div>
              )}

              {symbolError && (
                <div className="form-error" role="alert">
                  {symbolError}
                </div>
              )}
              {start >= end && (
                <div className="form-error" role="alert">
                  结束日期必须晚于开始日期
                </div>
              )}
              {run.error && <ErrorPanel error={run.error} />}
            </div>
          </Card>

          {running && (
            <Card className="backtest-progress" style={{ marginBottom: 16 }}>
              <div className="reactor">
                <RotateCcw className="spin" size={24} />
              </div>
              <div>
                <p className="eyebrow">BACKGROUND COMPUTE</p>
                <h2>
                  {result?.status === 'queued'
                    ? '回测已进入队列'
                    : '正在计算历史交易'}
                </h2>
                <p>
                  {resultSymbols.join('、')} · 对比 {resultBenchmark}
                  。页面仍可正常操作，结果完成后会自动刷新。
                </p>
              </div>
            </Card>
          )}

          {detail.error ? (
            <ErrorPanel
              title="暂时无法加载回测详情"
              error={detail.error}
              onRetry={() => detail.refetch()}
              retrying={detail.isFetching}
            />
          ) : result && !running ? (
            <div className="stack">
              {result.error && <ErrorPanel error={result.error} />}
              {result.status === 'completed' && (
                <>
                  <Card
                    className="backtest-handoff"
                    aria-label="回测结果下一步操作"
                  >
                    <div className="backtest-handoff-inner">
                      <div className="backtest-handoff-title">
                        <div className="backtest-handoff-icon">
                          <Rocket size={17} />
                        </div>
                        <div className="backtest-handoff-heading">
                          <h2>
                            下一步操作 ·{' '}
                            {resultStrategy?.name ||
                              strategyNames.get(result.strategy_id) ||
                              '历史策略'}
                          </h2>
                          {resultStrategy && (
                            <Badge
                              tone={
                                resultStrategy.is_template
                                  ? 'info'
                                  : resultStrategy.enabled
                                    ? 'success'
                                    : 'neutral'
                              }
                            >
                              {resultStrategy.is_template
                                ? '内置模板'
                                : resultStrategy.enabled
                                  ? '已启用'
                                  : '未启用'}
                            </Badge>
                          )}
                        </div>
                      </div>
                      <div className="backtest-handoff-actions">
                        <Link to={`/strategies/${result.strategy_id}`}>
                          <Button variant="ghost">
                            <Settings2 size={14} />
                            编辑策略
                          </Button>
                        </Link>
                        {resultStrategy?.is_template && (
                          <Button
                            variant="primary"
                            disabled={cloneTemplate.isPending}
                            onClick={() =>
                              cloneTemplate.mutate(resultStrategy.id)
                            }
                          >
                            <Copy size={14} />
                            {cloneTemplate.isPending
                              ? '正在复制模板...'
                              : '复制模板'}
                          </Button>
                        )}
                        {resultStrategy && !resultStrategy.is_template && (
                          <Button
                            variant={
                              resultStrategy.enabled ? 'danger' : 'primary'
                            }
                            disabled={
                              toggleStrategy.isPending ||
                              syncOverrideSymbols.isPending
                            }
                            onClick={() => {
                              if (
                                !resultStrategy.enabled &&
                                needsStrategyActivationDialog({
                                  isLive: tradingMode.isLive,
                                  hasSymbolOverride,
                                })
                              ) {
                                setEnableConfirmError('')
                                setEnableConfirmOpen(true)
                                return
                              }
                              toggleStrategy.mutate({
                                id: resultStrategy.id,
                                action: resultStrategy.enabled
                                  ? 'disable'
                                  : 'enable',
                              })
                            }}
                          >
                            {resultStrategy.enabled ? (
                              <Square size={13} />
                            ) : (
                              <Play size={13} />
                            )}
                            {resultStrategy.enabled
                              ? tradingMode.copy.disableTradingButton
                              : tradingMode.copy.enableTradingButton}
                          </Button>
                        )}
                        <Button
                          variant="ghost"
                          onClick={() => {
                            if (!compareIds.includes(result.id)) {
                              toggleCompareId(result.id)
                            }
                            setActiveTab('history')
                          }}
                        >
                          <ArrowLeftRight size={14} />
                          {compareIds.includes(result.id)
                            ? '已在对比列表'
                            : '加入并排对比'}
                        </Button>
                        <Link to={`/trading?strategy=${result.strategy_id}`}>
                          <Button variant="ghost">
                            <Bot size={14} />
                            前往自动交易
                          </Button>
                        </Link>
                        <a
                          className="button button-ghost handoff-oos-link"
                          href="#oos-section"
                          onClick={(event) => {
                            event.preventDefault()
                            setActiveTab('research')
                          }}
                        >
                          跳到样本外检验
                          <ArrowDown size={14} />
                        </a>
                      </div>
                    </div>
                    {hasSymbolOverride && resultStrategy && (
                      <Callout variant="warning" style={{ marginTop: 12 }}>
                        <div className="handoff-override-row">
                          <span>
                            <strong>覆盖标的与策略股票池不一致：</strong>
                            本次回测标的为{' '}
                            <strong>{resultSymbols.join('、')}</strong>
                            ，而策略当前保存的股票池为{' '}
                            <strong>
                              {resultStrategy.definition.symbols.join('、')}
                            </strong>
                            。启用前请确认是否同步覆盖标的。
                          </span>
                          <Button
                            variant="secondary"
                            disabled={syncOverrideSymbols.isPending}
                            onClick={() => {
                              setHandoffDialogError('')
                              setHandoffConfirm('sync_symbols')
                            }}
                          >
                            同步覆盖标的到策略
                          </Button>
                        </div>
                      </Callout>
                    )}
                    {clonedNotice && (
                      <Callout variant="success" style={{ marginTop: 12 }}>
                        已复制模板为自定义策略「{clonedNotice.name}」。{' '}
                        <Link
                          className="strategy-inline-link"
                          to={`/strategies/${clonedNotice.id}`}
                        >
                          前往编辑并启用 →
                        </Link>
                      </Callout>
                    )}
                    {syncedNotice && (
                      <Callout variant="success" style={{ marginTop: 12 }}>
                        {syncedNotice}
                      </Callout>
                    )}
                    {((toggleStrategy.error && !enableConfirmOpen) ||
                      cloneTemplate.error ||
                      syncOverrideSymbols.error) && (
                      <div style={{ marginTop: 12 }}>
                        <ErrorPanel
                          error={
                            toggleStrategy.error ||
                            cloneTemplate.error ||
                            syncOverrideSymbols.error
                          }
                        />
                      </div>
                    )}
                  </Card>
                  {resultStrategy && !resultStrategy.is_template && (
                    <StrategyActivationDialog
                      open={enableConfirmOpen}
                      onClose={() => {
                        if (
                          !toggleStrategy.isPending &&
                          !syncOverrideSymbols.isPending
                        ) {
                          setEnableConfirmOpen(false)
                          setEnableConfirmError('')
                        }
                      }}
                      strategyName={resultStrategy.name}
                      savedSymbols={resultStrategy.definition.symbols}
                      overrideSymbols={hasSymbolOverride ? resultSymbols : null}
                      tradingMode={tradingMode}
                      pending={
                        toggleStrategy.isPending ||
                        syncOverrideSymbols.isPending
                      }
                      error={enableConfirmError}
                      onConfirmPrimary={() => {
                        setEnableConfirmError('')
                        if (hasSymbolOverride) {
                          syncOverrideSymbols.mutate(
                            {
                              strategy: resultStrategy,
                              nextSymbols: resultSymbols,
                              enableAfter: true,
                            },
                            {
                              onSuccess: () => setEnableConfirmOpen(false),
                              onError: (err) =>
                                setEnableConfirmError(
                                  formatErrorMessage(
                                    err,
                                    '同步覆盖标的并启用策略失败，请稍后重试',
                                  ),
                                ),
                            },
                          )
                          return
                        }
                        toggleStrategy.mutate(
                          { id: resultStrategy.id, action: 'enable' },
                          {
                            onSuccess: () => setEnableConfirmOpen(false),
                            onError: (err) =>
                              setEnableConfirmError(
                                formatErrorMessage(
                                  err,
                                  '启用策略失败，请稍后重试',
                                ),
                              ),
                          },
                        )
                      }}
                      onConfirmSecondary={
                        hasSymbolOverride
                          ? () => {
                              setEnableConfirmError('')
                              toggleStrategy.mutate(
                                { id: resultStrategy.id, action: 'enable' },
                                {
                                  onSuccess: () => setEnableConfirmOpen(false),
                                  onError: (err) =>
                                    setEnableConfirmError(
                                      formatErrorMessage(
                                        err,
                                        '启用策略失败，请稍后重试',
                                      ),
                                    ),
                                },
                              )
                            }
                          : undefined
                      }
                    />
                  )}
                  <Card>
                    <SubTabs
                      idPrefix="backtest-result-tabs"
                      variant="inner"
                      ariaLabel="回测结果分区"
                      value={resultTab}
                      onChange={setResultTab}
                      tabs={[
                        { id: 'overview', label: '概览与净值' },
                        { id: 'metrics', label: '绩效与情景' },
                        {
                          id: 'trades',
                          label: '交易与决策',
                          badge: <Badge tone="neutral">{trades.length}</Badge>,
                        },
                      ]}
                      right={
                        <>
                          <span className="status-dot" />
                          <span>
                            已完成 · {resultSymbols.join('、')} ·{' '}
                            {formatTime(result.created_at)}
                          </span>
                        </>
                      }
                    />
                    <SubTabPanel
                      idPrefix="backtest-result-tabs"
                      tabId={resultTab}
                      className="backtest-result-body"
                    >
                      {resultTab === 'overview' && (
                        <>
                          <div className="backtest-summary-strip">
                            <Metric
                              label="总收益"
                              value={`${number(metrics.total_return_pct)}%`}
                              positive={Number(metrics.total_return_pct) >= 0}
                            />
                            <Metric
                              label="最大回撤"
                              value={`${number(metrics.max_drawdown_pct)}%`}
                              negative
                            />
                            <Metric
                              label="Sharpe"
                              value={
                                metrics.sharpe == null
                                  ? '—'
                                  : number(metrics.sharpe, 3)
                              }
                            />
                            <Metric
                              label="胜率"
                              value={`${number(metrics.win_rate_pct)}%`}
                              positive={Number(metrics.win_rate_pct) >= 50}
                            />
                          </div>
                          <div>
                            <div
                              className="form-section-title"
                              style={{ marginBottom: 12 }}
                            >
                              <div>
                                <h3>策略净值与 {resultBenchmark} 基准</h3>
                                <p>
                                  {resultSymbols.join('、')} · 运行时间：
                                  {formatTime(result.created_at)}
                                </p>
                              </div>
                              <Badge tone="success">已完成</Badge>
                            </div>
                            <EquityChart
                              equity={result.equity_curve}
                              benchmark={result.benchmark_curve}
                              benchmarkLabel={resultBenchmark}
                            />
                          </div>
                          <Callout
                            variant={
                              !result.parameters.dataset_sha256 ||
                              (Array.isArray(result.parameters.warnings) &&
                                result.parameters.warnings.length > 0)
                                ? 'warning'
                                : 'info'
                            }
                          >
                            {result.parameters.dataset_sha256 ? (
                              <>
                                实验已冻结规则、风控与行情快照。策略版本：
                                {result.parameters.strategy_version != null &&
                                result.strategy_id ? (
                                  <Link
                                    className="symbol-link"
                                    to={`/strategies/${result.strategy_id}?history=1&version=${String(result.parameters.strategy_version)}`}
                                  >
                                    v
                                    {String(result.parameters.strategy_version)}
                                  </Link>
                                ) : (
                                  '未知'
                                )}{' '}
                                · 行情：
                                {result.parameters.data_feed === 'sip'
                                  ? 'SIP 全市场'
                                  : result.parameters.data_feed === 'iex'
                                    ? 'IEX'
                                    : String(
                                        result.parameters.data_feed ?? '未知',
                                      )}{' '}
                                ·{' '}
                                <a
                                  href={`/api/backtests/${result.id}/artifact`}
                                >
                                  下载实验快照
                                </a>
                              </>
                            ) : (
                              '此历史结果未保存完整实验快照，请重新回测后用于比较。'
                            )}
                            {Array.isArray(result.parameters.warnings) &&
                              result.parameters.warnings.map(
                                (warning, index) => (
                                  <p key={index}>{String(warning)}</p>
                                ),
                              )}
                            <br />
                            费用与滑点计入结果；“—”表示样本不足或指标无法计算。期末未平仓按最后收盘价模拟平仓。
                          </Callout>
                        </>
                      )}

                      {resultTab === 'metrics' && (
                        <div className="stack">
                          <div>
                            <div
                              className="form-section-title"
                              style={{ marginBottom: 12 }}
                            >
                              <div>
                                <h3>完整绩效指标</h3>
                                <p>指标仅代表历史模拟，不保证未来表现</p>
                              </div>
                            </div>
                            <div className="metric-grid" style={{ padding: 0 }}>
                              {scalarMetrics.map(([key, value]) => (
                                <div className="metric-item" key={key}>
                                  <span>{metricName(key)}</span>
                                  <strong
                                    title={
                                      value == null
                                        ? '样本不足或分母为零，无法计算'
                                        : undefined
                                    }
                                  >
                                    {value == null ? '—' : number(value, 3)}
                                  </strong>
                                </div>
                              ))}
                            </div>
                          </div>
                          <IntrabarScenarios
                            scenarios={scenarios}
                            ambiguous={Number(metrics.intrabar_ambiguous || 0)}
                            resolved={Number(metrics.intrabar_resolved || 0)}
                          />
                          <FeedComparisonCard report={feedComparison} />
                        </div>
                      )}

                      {resultTab === 'trades' && (
                        <div className="stack">
                          <div
                            ref={priceChartSectionRef}
                            className="backtest-chart-anchor"
                          >
                            <BacktestPriceChart
                              runId={result.id}
                              symbols={chartSymbols}
                              activeSymbol={effectiveChartSymbol}
                              onSelectSymbol={(sym) =>
                                setActiveChartSymbol(sym)
                              }
                              hasSnapshot={hasSnapshot}
                              isOptionRun={isOptionRun}
                              timeframe={resultTimeframe}
                              trades={trades}
                              decisions={result.decisions}
                              selectedFocus={selectedFocus}
                              onClearFocus={() => setSelectedFocus(null)}
                              showSignalMarkers={showSignalMarkers}
                              onToggleSignalMarkers={() =>
                                setShowSignalMarkers((prev) => !prev)
                              }
                            />
                          </div>
                          <div>
                            <div
                              className="form-section-title"
                              style={{ marginBottom: 12 }}
                            >
                              <div>
                                <h3>交易明细</h3>
                                <p>
                                  每页最多显示50笔，避免大量交易拖慢浏览器
                                  {!isOptionRun
                                    ? ' · 点击任意行同步定位上方 K 线图表'
                                    : ''}
                                </p>
                              </div>
                              <Badge>{trades.length} 笔</Badge>
                            </div>
                            {trades.length ? (
                              <>
                                <TableToolbar
                                  searchValue={tradeSearch}
                                  onSearchChange={(value) => {
                                    setTradeSearch(value)
                                    setTradePage(0)
                                  }}
                                  searchPlaceholder="搜索代码或原因"
                                  searchAriaLabel="搜索回测交易"
                                  filters={[
                                    {
                                      id: 'bt-outcome',
                                      label: '按盈亏筛选',
                                      value: tradeOutcomeFilter,
                                      onChange: (value) => {
                                        setTradeOutcomeFilter(
                                          value as 'all' | 'win' | 'loss',
                                        )
                                        setTradePage(0)
                                      },
                                      options: [
                                        { value: 'all', label: '全部交易' },
                                        { value: 'win', label: '仅盈利' },
                                        { value: 'loss', label: '仅亏损' },
                                      ],
                                    },
                                    {
                                      id: 'bt-side',
                                      label: '按方向筛选',
                                      value: tradeSideFilter,
                                      onChange: (value) => {
                                        setTradeSideFilter(
                                          value as 'all' | 'long' | 'short',
                                        )
                                        setTradePage(0)
                                      },
                                      options: [
                                        { value: 'all', label: '全部方向' },
                                        { value: 'long', label: '做多' },
                                        { value: 'short', label: '做空' },
                                      ],
                                    },
                                  ]}
                                  sort={{
                                    label: '回测交易排序',
                                    value: tradeSortBy,
                                    direction: tradeSortDir,
                                    onChange: (value) => {
                                      setTradeSortBy(
                                        value as
                                          | 'entry_time'
                                          | 'exit_time'
                                          | 'pnl'
                                          | 'qty'
                                          | 'entry_price'
                                          | 'exit_price',
                                      )
                                      setTradePage(0)
                                    },
                                    onToggleDirection: () => {
                                      setTradeSortDir((dir) =>
                                        dir === 'asc' ? 'desc' : 'asc',
                                      )
                                      setTradePage(0)
                                    },
                                    options: [
                                      {
                                        value: 'entry_time',
                                        label: '按入场时间',
                                      },
                                      {
                                        value: 'exit_time',
                                        label: '按离场时间',
                                      },
                                      { value: 'pnl', label: '按盈亏' },
                                      { value: 'qty', label: '按数量' },
                                      {
                                        value: 'entry_price',
                                        label: '按开仓价',
                                      },
                                      {
                                        value: 'exit_price',
                                        label: '按平仓价',
                                      },
                                    ],
                                  }}
                                  onExportCsv={exportBacktestTradesCsv}
                                  exportDisabled={filteredTrades.length === 0}
                                  summary={`显示 ${filteredTrades.length} / ${trades.length} 笔`}
                                />
                                {visibleTrades.length ? (
                                  <div className="table-scroll">
                                    <table className="data-table">
                                      <thead>
                                        <tr>
                                          <th>代码</th>
                                          <th>入场</th>
                                          <th>离场</th>
                                          <th>数量</th>
                                          <th>开仓价</th>
                                          <th>平仓价</th>
                                          <th>盈亏</th>
                                          <th>原因</th>
                                        </tr>
                                      </thead>
                                      <tbody>
                                        {visibleTrades.map((trade, index) => {
                                          const globalIndex =
                                            safeTradePage * TRADE_PAGE_SIZE +
                                            index
                                          const rowKey = `${trade.symbol}-${trade.entry_time}-${trade.exit_time}-${globalIndex}`
                                          const isSelected =
                                            selectedFocus?.kind === 'trade' &&
                                            selectedFocus.id === rowKey
                                          const clickable =
                                            !isOptionRun &&
                                            trade.instrument !== 'option' &&
                                            !isOptionSymbol(
                                              String(trade.symbol || ''),
                                            )
                                          const symbolStr = String(
                                            trade.symbol || '',
                                          )
                                          return (
                                            <tr
                                              key={rowKey}
                                              className={
                                                clickable
                                                  ? `clickable-row${isSelected ? ' selected-row' : ''}`
                                                  : undefined
                                              }
                                              tabIndex={
                                                clickable ? 0 : undefined
                                              }
                                              aria-selected={
                                                clickable
                                                  ? isSelected
                                                  : undefined
                                              }
                                              onClick={
                                                clickable
                                                  ? () =>
                                                      focusTrade(trade, rowKey)
                                                  : undefined
                                              }
                                              onKeyDown={
                                                clickable
                                                  ? (event) => {
                                                      if (
                                                        event.key === 'Enter' ||
                                                        event.key === ' '
                                                      ) {
                                                        event.preventDefault()
                                                        focusTrade(
                                                          trade,
                                                          rowKey,
                                                        )
                                                      }
                                                    }
                                                  : undefined
                                              }
                                            >
                                              <td className="symbol-cell">
                                                {symbolStr ? (
                                                  <Link
                                                    className="symbol-link"
                                                    to={`/market?symbol=${encodeURIComponent(
                                                      trade.instrument ===
                                                        'option' &&
                                                        trade.underlying
                                                        ? String(
                                                            trade.underlying,
                                                          )
                                                        : symbolStr,
                                                    )}`}
                                                    onClick={(event) =>
                                                      event.stopPropagation()
                                                    }
                                                  >
                                                    {symbolStr}
                                                  </Link>
                                                ) : (
                                                  '—'
                                                )}
                                                {trade.side === 'short' && (
                                                  <div className="field-hint">
                                                    做空
                                                  </div>
                                                )}
                                                {trade.instrument ===
                                                  'option' && (
                                                  <div className="field-hint">
                                                    期权 · 标的{' '}
                                                    {String(trade.underlying)}
                                                  </div>
                                                )}
                                              </td>
                                              <td>
                                                {formatTime(
                                                  String(trade.entry_time),
                                                )}
                                              </td>
                                              <td>
                                                {formatTime(
                                                  String(trade.exit_time),
                                                )}
                                              </td>
                                              <td>{number(trade.qty, 4)}</td>
                                              <td>
                                                {money(trade.entry_price)}
                                              </td>
                                              <td>{money(trade.exit_price)}</td>
                                              <td
                                                className={
                                                  Number(trade.pnl) >= 0
                                                    ? 'positive'
                                                    : 'negative'
                                                }
                                              >
                                                {money(trade.pnl)}
                                              </td>
                                              <td>
                                                {trade.reason}
                                                {trade.intrabar ===
                                                  'ambiguous' && (
                                                  <div className="field-hint">
                                                    K线内顺序不明，按保守顺序
                                                  </div>
                                                )}
                                                {trade.intrabar ===
                                                  'resolved' && (
                                                  <div className="field-hint">
                                                    已用 1 分钟线确认
                                                  </div>
                                                )}
                                              </td>
                                            </tr>
                                          )
                                        })}
                                      </tbody>
                                    </table>
                                  </div>
                                ) : (
                                  <Empty
                                    title="没有符合筛选条件的交易"
                                    detail="请调整代码搜索、盈亏或方向筛选条件。"
                                  />
                                )}
                                {tradePageCount > 1 && (
                                  <div className="table-pagination">
                                    <Button
                                      variant="ghost"
                                      disabled={safeTradePage === 0}
                                      onClick={() =>
                                        setTradePage((page) =>
                                          Math.max(0, page - 1),
                                        )
                                      }
                                    >
                                      上一页
                                    </Button>
                                    <span>
                                      第 {safeTradePage + 1} / {tradePageCount}{' '}
                                      页
                                    </span>
                                    <Button
                                      variant="ghost"
                                      disabled={
                                        safeTradePage + 1 >= tradePageCount
                                      }
                                      onClick={() =>
                                        setTradePage((page) =>
                                          Math.min(
                                            tradePageCount - 1,
                                            page + 1,
                                          ),
                                        )
                                      }
                                    >
                                      下一页
                                    </Button>
                                  </div>
                                )}
                              </>
                            ) : (
                              <Empty title="该区间没有产生交易" />
                            )}
                          </div>
                          {result.decisions?.length ? (
                            <DecisionsTable
                              key={result.id}
                              decisions={result.decisions}
                              selectedDecisionKey={
                                selectedFocus?.kind === 'decision'
                                  ? selectedFocus.id
                                  : null
                              }
                              onSelectDecision={
                                !isOptionRun ? focusDecision : undefined
                              }
                            />
                          ) : null}
                          {result.decisions?.length ? (
                            <PaperComparisonPanel
                              key={result.id}
                              runId={result.id}
                              strategyId={result.strategy_id}
                              backtestVersion={
                                typeof result.parameters.strategy_version ===
                                'number'
                                  ? result.parameters.strategy_version
                                  : undefined
                              }
                            />
                          ) : null}
                        </div>
                      )}
                    </SubTabPanel>
                  </Card>
                </>
              )}
            </div>
          ) : (
            !running &&
            !detail.isLoading && (
              <Card>
                <Empty
                  title="还没有回测结果"
                  detail="选择策略、回测标的与日期区间，然后运行第一次回测。"
                />
              </Card>
            )
          )}
        </SubTabPanel>
      )}

      {activeTab === 'research' && (
        <SubTabPanel idPrefix="backtests-tabs" tabId="research">
          <ResearchPanel
            strategies={available}
            selectedStrategyId={strategyId}
            onSelectStrategy={(nextId) => {
              setSymbolOverrideActive(false)
              setStrategyId(nextId)
            }}
          />
        </SubTabPanel>
      )}

      {activeTab === 'history' && (
        <SubTabPanel idPrefix="backtests-tabs" tabId="history">
          {' '}
          <BacktestHistory
            items={history.data || []}
            activeId={activeRunId}
            compareIds={compareIds}
            onToggleCompare={toggleCompareId}
            onClearCompare={() => setCompareIds([])}
            strategies={available}
            strategyNames={strategyNames}
            error={history.error}
            retrying={history.isFetching}
            onRetry={() => history.refetch()}
            onCloneTemplate={(id) => cloneTemplate.mutate(id)}
            cloningTemplate={cloneTemplate.isPending}
            clonedNotice={clonedNotice}
            onOpenResearch={() => setActiveTab('research')}
            onSelect={(id) => {
              setActiveRunId(id)
              setTradePage(0)
              setResultTab('overview')
              setActiveTab('run')
            }}
          />
        </SubTabPanel>
      )}

      <ConfirmDialog
        open={Boolean(handoffConfirm && resultStrategy)}
        onClose={() => {
          if (!syncOverrideSymbols.isPending && !toggleStrategy.isPending) {
            setHandoffConfirm(null)
            setHandoffDialogError('')
          }
        }}
        onConfirm={() => {
          if (!resultStrategy || !handoffConfirm) return
          setHandoffDialogError('')
          syncOverrideSymbols.mutate(
            {
              strategy: resultStrategy,
              nextSymbols: resultSymbols,
              enableAfter: handoffConfirm === 'enable_with_override',
            },
            {
              onSuccess: () => setHandoffConfirm(null),
              onError: (err) =>
                setHandoffDialogError(
                  (err as Error).message || '同步覆盖标的失败，请稍后重试',
                ),
            },
          )
        }}
        tier="standard"
        tone="warning"
        title={
          handoffConfirm === 'enable_with_override'
            ? `确认覆盖标的并启用${tradingMode.copy.tradingLabel}`
            : '确认将覆盖标的同步到策略'
        }
        description={
          handoffConfirm === 'enable_with_override'
            ? `本次回测使用的是覆盖标的（${resultSymbols.join('、')}），而策略「${resultStrategy?.name || ''}」当前保存的股票池为（${resultStrategy?.definition.symbols.join('、') || ''}）。确认后将先同步股票池再启用${tradingMode.copy.tradingLabel}。`
            : `确认将策略「${resultStrategy?.name || ''}」的股票池从（${resultStrategy?.definition.symbols.join('、') || ''}）更新为本次回测的覆盖标的（${resultSymbols.join('、')}）？`
        }
        scopeItems={
          resultStrategy
            ? [
                {
                  label: '当前策略股票池',
                  value: resultStrategy.definition.symbols.join('、'),
                },
                {
                  label: '回测覆盖标的',
                  value: resultSymbols.join('、'),
                },
              ]
            : undefined
        }
        details={
          handoffConfirm === 'enable_with_override' && resultStrategy ? (
            <div style={{ marginTop: 12 }}>
              <Button
                variant="ghost"
                disabled={
                  toggleStrategy.isPending || syncOverrideSymbols.isPending
                }
                onClick={() => {
                  setHandoffDialogError('')
                  toggleStrategy.mutate(
                    { id: resultStrategy.id, action: 'enable' },
                    {
                      onSuccess: () => setHandoffConfirm(null),
                      onError: (err) =>
                        setHandoffDialogError(
                          (err as Error).message || '启用策略失败，请稍后重试',
                        ),
                    },
                  )
                }}
              >
                保留原股票池（{resultStrategy.definition.symbols.join('、')}
                ）直接启用
              </Button>
            </div>
          ) : undefined
        }
        confirmLabel={
          handoffConfirm === 'enable_with_override'
            ? '同步覆盖标的并启用'
            : '确认同步股票池'
        }
        pendingLabel="正在更新..."
        pending={syncOverrideSymbols.isPending || toggleStrategy.isPending}
        error={handoffDialogError}
      />
    </>
  )
}

function BacktestHistory({
  items,
  activeId,
  compareIds,
  onToggleCompare,
  onClearCompare,
  strategies,
  strategyNames,
  error,
  retrying,
  onRetry,
  onCloneTemplate,
  cloningTemplate,
  clonedNotice,
  onOpenResearch,
  onSelect,
}: {
  items: BacktestSummary[]
  activeId: string
  compareIds: string[]
  onToggleCompare: (id: string) => void
  onClearCompare: () => void
  strategies: Strategy[]
  strategyNames: Map<string, string>
  error?: unknown
  retrying?: boolean
  onRetry?: () => void
  onCloneTemplate: (id: string) => void
  cloningTemplate: boolean
  clonedNotice: { id: string; name: string } | null
  onOpenResearch: () => void
  onSelect: (id: string) => void
}) {
  const [search, setSearch] = useState('')
  const [statusFilter, setStatusFilter] = useState('all')
  const [sortBy, setSortBy] = useState<
    'created_at' | 'total_return_pct' | 'sharpe' | 'max_drawdown_pct'
  >('created_at')
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>('desc')
  const [page, setPage] = useState(0)

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    const list = items.filter((item) => {
      if (statusFilter === 'active') {
        if (!['queued', 'running'].includes(item.status)) return false
      } else if (statusFilter !== 'all' && item.status !== statusFilter) {
        return false
      }
      if (q) {
        const name = strategyNames.get(item.strategy_id) || '历史策略'
        const syms = parameterSymbols(item.parameters).join(' ')
        const bm = parameterBenchmark(item.parameters)
        if (!`${name} ${syms} ${bm}`.toLowerCase().includes(q)) return false
      }
      return true
    })
    const factor = sortDir === 'asc' ? 1 : -1
    return [...list].sort((a, b) => {
      if (sortBy === 'created_at') {
        return (a.created_at || '').localeCompare(b.created_at || '') * factor
      }
      const valA = Number(a.metrics?.[sortBy] ?? Number.NEGATIVE_INFINITY)
      const valB = Number(b.metrics?.[sortBy] ?? Number.NEGATIVE_INFINITY)
      return (valA - valB) * factor
    })
  }, [items, search, sortBy, sortDir, statusFilter, strategyNames])

  const pageCount = Math.max(1, Math.ceil(filtered.length / HISTORY_PAGE_SIZE))
  const safePage = Math.min(page, pageCount - 1)
  const visibleItems = filtered.slice(
    safePage * HISTORY_PAGE_SIZE,
    (safePage + 1) * HISTORY_PAGE_SIZE,
  )

  const exportHistoryCsv = () => {
    downloadCsv(
      'backtest-history.csv',
      [
        '策略名称',
        '标的',
        '基准',
        '状态',
        '总收益%',
        '最大回撤%',
        'Sharpe',
        '胜率%',
        '创建时间',
      ],
      filtered.map((item) => [
        strategyNames.get(item.strategy_id) || '历史策略',
        parameterSymbols(item.parameters).join(' ') || '原策略股票池',
        parameterBenchmark(item.parameters),
        statusName(item.status),
        item.metrics?.total_return_pct ?? '',
        item.metrics?.max_drawdown_pct ?? '',
        item.metrics?.sharpe ?? '',
        item.metrics?.win_rate_pct ?? '',
        formatTime(item.created_at),
      ]),
    )
  }

  const compareRunA = useQuery({
    queryKey: ['backtest', compareIds[0] || ''],
    queryFn: () => api<BacktestRun>(`/api/backtests/${compareIds[0]}`),
    enabled: Boolean(compareIds[0] && compareIds.length === 2),
  })
  const compareRunB = useQuery({
    queryKey: ['backtest', compareIds[1] || ''],
    queryFn: () => api<BacktestRun>(`/api/backtests/${compareIds[1]}`),
    enabled: Boolean(compareIds[1] && compareIds.length === 2),
  })

  const summaryById = useMemo(
    () => new Map(items.map((item) => [item.id, item])),
    [items],
  )
  const strategyById = useMemo(
    () => new Map(strategies.map((item) => [item.id, item])),
    [strategies],
  )
  const itemA = compareIds[0] ? summaryById.get(compareIds[0]) : undefined
  const itemB = compareIds[1] ? summaryById.get(compareIds[1]) : undefined
  const fullA = compareRunA.data
  const fullB = compareRunB.data
  const templateToClone = [itemA, itemB]
    .map((item) => (item ? strategyById.get(item.strategy_id) : undefined))
    .find((item) => item?.is_template)

  const retA = itemA?.metrics?.total_return_pct
  const retB = itemB?.metrics?.total_return_pct
  const returnDelta =
    retA != null && retB != null ? Number(retA) - Number(retB) : null

  return (
    <div className="backtest-history-workspace">
      <Card className="backtest-history-main">
        <div className="card-header">
          <div>
            <h2>最近回测</h2>
            <p>
              支持跨全部历史记录检索与筛选；勾选 2
              项已完成回测即可在右侧并排对比
            </p>
          </div>
          <span className="field-hint">勾选 2 项即可在右侧并排对比</span>
        </div>
        {error ? (
          <div style={{ padding: 16 }}>
            <ErrorPanel
              title="暂时无法加载回测历史"
              error={error}
              onRetry={onRetry}
              retrying={retrying}
            />
          </div>
        ) : items.length ? (
          <>
            <div style={{ padding: '14px 22px 0' }}>
              <TableToolbar
                searchValue={search}
                onSearchChange={(value) => {
                  setSearch(value)
                  setPage(0)
                }}
                searchPlaceholder="搜索策略或标的"
                searchAriaLabel="搜索回测历史"
                filters={[
                  {
                    id: 'history-status',
                    label: '按回测状态筛选',
                    value: statusFilter,
                    onChange: (value) => {
                      setStatusFilter(value)
                      setPage(0)
                    },
                    options: [
                      { value: 'all', label: '全部状态' },
                      { value: 'completed', label: '已完成' },
                      { value: 'active', label: '运行/排队中' },
                      { value: 'failed', label: '失败' },
                    ],
                  },
                ]}
                sort={{
                  label: '回测历史排序',
                  value: sortBy,
                  direction: sortDir,
                  onChange: (value) => {
                    setSortBy(
                      value as
                        | 'created_at'
                        | 'total_return_pct'
                        | 'sharpe'
                        | 'max_drawdown_pct',
                    )
                    setPage(0)
                  },
                  onToggleDirection: () => {
                    setSortDir((dir) => (dir === 'asc' ? 'desc' : 'asc'))
                    setPage(0)
                  },
                  options: [
                    { value: 'created_at', label: '按时间排序' },
                    { value: 'total_return_pct', label: '按总收益排序' },
                    { value: 'sharpe', label: '按 Sharpe 排序' },
                    { value: 'max_drawdown_pct', label: '按最大回撤排序' },
                  ],
                }}
                onExportCsv={exportHistoryCsv}
                exportDisabled={filtered.length === 0}
              />
            </div>
            {visibleItems.length ? (
              <>
                <div className="table-scroll">
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th style={{ width: 40 }}>对比</th>
                        <th>策略名称</th>
                        <th>标的</th>
                        <th>基准</th>
                        <th>状态</th>
                        <th>完成时间</th>
                        <th style={{ textAlign: 'right' }}>总收益</th>
                      </tr>
                    </thead>
                    <tbody>
                      {visibleItems.map((item) => {
                        const syms = parameterSymbols(item.parameters)
                        const bm = parameterBenchmark(item.parameters)
                        const active = item.id === activeId
                        const checked = compareIds.includes(item.id)
                        const canCompare = item.status === 'completed'
                        const name =
                          strategyNames.get(item.strategy_id) || '历史策略'
                        return (
                          <tr
                            key={item.id}
                            className={
                              checked
                                ? 'selected-row'
                                : active
                                  ? 'active-history-row'
                                  : undefined
                            }
                          >
                            <td>
                              <input
                                type="checkbox"
                                aria-label={`选择 ${name} 参与对比`}
                                checked={checked}
                                disabled={!canCompare}
                                title={
                                  canCompare
                                    ? '勾选参与并排对比'
                                    : '仅已完成的回测可参与对比'
                                }
                                onChange={() => onToggleCompare(item.id)}
                              />
                            </td>
                            <td>
                              <button
                                type="button"
                                className="history-name-btn"
                                onClick={() => onSelect(item.id)}
                              >
                                {name}
                              </button>
                            </td>
                            <td>
                              {syms.length ? (
                                <div className="history-symbol-list">
                                  {syms.map((sym) => (
                                    <Link
                                      key={sym}
                                      className="history-symbol-pill"
                                      to={`/market?symbol=${encodeURIComponent(sym)}`}
                                    >
                                      {sym}
                                    </Link>
                                  ))}
                                </div>
                              ) : (
                                <span className="field-hint">原策略股票池</span>
                              )}
                            </td>
                            <td>{bm}</td>
                            <td>
                              <span
                                className={`history-status-inline ${item.status}`}
                              >
                                {['queued', 'running'].includes(item.status) ? (
                                  <RotateCcw className="spin" size={13} />
                                ) : item.status === 'completed' ? (
                                  <CheckCircle2 size={13} />
                                ) : (
                                  <Clock3 size={13} />
                                )}
                                {statusName(item.status)}
                              </span>
                            </td>
                            <td>
                              {formatTime(item.completed_at || item.created_at)}
                            </td>
                            <td
                              style={{ textAlign: 'right' }}
                              className={
                                item.status === 'completed'
                                  ? Number(item.metrics?.total_return_pct) >= 0
                                    ? 'positive'
                                    : 'negative'
                                  : ''
                              }
                            >
                              {item.status === 'completed'
                                ? `${Number(item.metrics?.total_return_pct) >= 0 ? '+' : ''}${number(item.metrics.total_return_pct)}%`
                                : statusName(item.status)}
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
                <div className="table-pagination history-footer-pagination">
                  <span>
                    第 {safePage + 1} / {pageCount} 页 · 共 {filtered.length} 条
                  </span>
                  <div className="history-pagination-actions">
                    <Button
                      variant="ghost"
                      disabled={safePage === 0}
                      onClick={() => setPage((p) => Math.max(0, p - 1))}
                    >
                      上一页
                    </Button>
                    <Button
                      variant="ghost"
                      disabled={safePage + 1 >= pageCount}
                      onClick={() =>
                        setPage((p) => Math.min(pageCount - 1, p + 1))
                      }
                    >
                      下一页
                    </Button>
                  </div>
                </div>
              </>
            ) : (
              <Empty
                title="没有符合筛选条件的回测"
                detail="请调整策略/标的搜索或状态筛选。"
              />
            )}
          </>
        ) : (
          <Empty
            title="还没有历史回测记录"
            detail="在单次回测标签页运行回测后，任务摘要会保留在这里。"
          />
        )}
      </Card>

      <Card className="backtest-compare-panel" aria-label="并排对比面板">
        <div className="card-header">
          <div className="compare-panel-title">
            <ArrowLeftRight size={17} color="#3df6de" />
            <h2>并排对比 ({compareIds.length} 项)</h2>
          </div>
          {compareIds.length > 0 && (
            <Button
              variant="ghost"
              style={{ minHeight: 30, padding: '4px 10px', fontSize: 11 }}
              onClick={onClearCompare}
            >
              清空
            </Button>
          )}
        </div>
        {itemA && itemB ? (
          <div className="card-pad stack">
            <div className="table-scroll" style={{ padding: 0 }}>
              <table className="data-table compare-table">
                <thead>
                  <tr>
                    <th>指标</th>
                    <th style={{ textAlign: 'right' }}>
                      A · {strategyNames.get(itemA.strategy_id) || '历史策略'}
                    </th>
                    <th style={{ textAlign: 'right' }}>
                      B · {strategyNames.get(itemB.strategy_id) || '历史策略'}
                    </th>
                  </tr>
                </thead>
                <tbody>
                  <tr>
                    <td>总收益</td>
                    <td
                      style={{ textAlign: 'right' }}
                      className={
                        Number(itemA.metrics?.total_return_pct) >= 0
                          ? 'positive'
                          : 'negative'
                      }
                    >
                      {number(itemA.metrics?.total_return_pct)}%
                    </td>
                    <td
                      style={{ textAlign: 'right' }}
                      className={
                        Number(itemB.metrics?.total_return_pct) >= 0
                          ? 'positive'
                          : 'negative'
                      }
                    >
                      {number(itemB.metrics?.total_return_pct)}%
                    </td>
                  </tr>
                  <tr>
                    <td>最大回撤</td>
                    <td style={{ textAlign: 'right' }} className="negative">
                      {number(itemA.metrics?.max_drawdown_pct)}%
                    </td>
                    <td style={{ textAlign: 'right' }} className="negative">
                      {number(itemB.metrics?.max_drawdown_pct)}%
                    </td>
                  </tr>
                  <tr>
                    <td>Sharpe</td>
                    <td style={{ textAlign: 'right' }}>
                      {itemA.metrics?.sharpe == null
                        ? '—'
                        : number(itemA.metrics.sharpe, 2)}
                    </td>
                    <td style={{ textAlign: 'right' }}>
                      {itemB.metrics?.sharpe == null
                        ? '—'
                        : number(itemB.metrics.sharpe, 2)}
                    </td>
                  </tr>
                  <tr>
                    <td>胜率</td>
                    <td style={{ textAlign: 'right' }}>
                      {itemA.metrics?.win_rate_pct == null
                        ? '—'
                        : `${number(itemA.metrics.win_rate_pct, 1)}%`}
                    </td>
                    <td style={{ textAlign: 'right' }}>
                      {itemB.metrics?.win_rate_pct == null
                        ? '—'
                        : `${number(itemB.metrics.win_rate_pct, 1)}%`}
                    </td>
                  </tr>
                  <tr>
                    <td>交易次数</td>
                    <td style={{ textAlign: 'right' }}>
                      {itemA.metrics?.trade_count ?? '—'}
                    </td>
                    <td style={{ textAlign: 'right' }}>
                      {itemB.metrics?.trade_count ?? '—'}
                    </td>
                  </tr>
                  <tr>
                    <td>标的差异</td>
                    <td style={{ textAlign: 'right' }}>
                      {parameterSymbols(itemA.parameters).join('、') ||
                        '原股票池'}
                    </td>
                    <td style={{ textAlign: 'right' }}>
                      {parameterSymbols(itemB.parameters).join('、') ||
                        '原股票池'}
                    </td>
                  </tr>
                  <tr>
                    <td>对比基准</td>
                    <td style={{ textAlign: 'right' }}>
                      {parameterBenchmark(itemA.parameters)}
                    </td>
                    <td style={{ textAlign: 'right' }}>
                      {parameterBenchmark(itemB.parameters)}
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>

            {returnDelta != null && (
              <div className="compare-delta-box">
                <span>收益差 (A - B)</span>
                <strong className={returnDelta >= 0 ? 'positive' : 'negative'}>
                  {returnDelta >= 0 ? '+' : ''}
                  {number(returnDelta, 2)}%
                </strong>
              </div>
            )}

            {compareRunA.isLoading || compareRunB.isLoading ? (
              <Loading label="正在加载净值曲线对比" />
            ) : fullA?.equity_curve?.length || fullB?.equity_curve?.length ? (
              <div>
                <p className="field-hint" style={{ marginBottom: 8 }}>
                  净值曲线叠加（青色：A · 琥珀色：B）
                </p>
                <EquityChart
                  equity={fullA?.equity_curve || []}
                  primaryLabel={`A · ${strategyNames.get(itemA.strategy_id) || '策略 A'}`}
                  compareEquity={fullB?.equity_curve || []}
                  compareLabel={`B · ${strategyNames.get(itemB.strategy_id) || '策略 B'}`}
                  height={210}
                />
              </div>
            ) : null}

            {clonedNotice && (
              <Callout variant="success">
                已复制模板为「{clonedNotice.name}」。{' '}
                <Link
                  className="strategy-inline-link"
                  to={`/strategies/${clonedNotice.id}`}
                >
                  打开编辑器 →
                </Link>
              </Callout>
            )}

            <div className="compare-panel-actions">
              {templateToClone ? (
                <Button
                  variant="primary"
                  disabled={cloningTemplate}
                  onClick={() => onCloneTemplate(templateToClone.id)}
                >
                  <Copy size={14} />
                  {cloningTemplate ? '正在复制...' : '复制模板'}
                </Button>
              ) : (
                <Button variant="primary" onClick={() => onSelect(itemA.id)}>
                  查看 A 完整详情
                </Button>
              )}
              <Button variant="ghost" onClick={onOpenResearch}>
                样本外研究
              </Button>
            </div>
          </div>
        ) : (
          <Empty
            title={
              compareIds.length === 1
                ? '已选择 1 项，请再勾选 1 项已完成回测'
                : '选择 2 项已完成回测进行并排对比'
            }
            detail="勾选左侧列表中的任意两项已完成回测，可同屏对比总收益、最大回撤、Sharpe、标的差异与净值曲线。"
          />
        )}
      </Card>
    </div>
  )
}

function Metric({
  label,
  value,
  positive,
  negative,
}: {
  label: string
  value: string
  positive?: boolean
  negative?: boolean
}) {
  const toneClass = negative
    ? 'negative'
    : positive === undefined
      ? ''
      : positive
        ? 'positive'
        : 'negative'
  return (
    <div className="backtest-summary-pill">
      <span>{label}</span>
      <strong className={toneClass}>{value}</strong>
    </div>
  )
}

function statusName(value: string) {
  return (
    (
      {
        queued: '排队中',
        running: '计算中',
        failed: '失败',
        completed: '已完成',
      } as Record<string, string>
    )[value] || value
  )
}

function metricName(value: string) {
  return (
    (
      {
        initial_cash: '初始资金',
        final_equity: '最终净值',
        total_return_pct: '总收益 %',
        cagr_pct: '年化收益 %',
        annual_volatility_pct: '年化波动 %',
        sharpe: 'Sharpe',
        sortino: 'Sortino',
        max_drawdown_pct: '最大回撤 %（盯市净值）',
        intrabar_ambiguous: 'K线内顺序不明',
        intrabar_resolved: '已用分钟线确认',
        win_rate_pct: '胜率 %',
        payoff_ratio: '盈亏比',
        profit_factor: 'Profit Factor',
        trade_count: '交易次数',
        average_bars_held: '平均持有K线',
        exposure_pct: '资金利用率 %',
      } as Record<string, string>
    )[value] || value
  )
}
