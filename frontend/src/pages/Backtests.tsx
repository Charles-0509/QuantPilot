import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ArrowDown,
  Bot,
  CheckCircle2,
  ChevronDown,
  Clock3,
  FlaskConical,
  History,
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
import { useTradingMode } from '../components/shellContext'
import { parseSymbols } from '../symbols'
import { shanghaiDateOffset } from '../time'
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
  const [tradePage, setTradePage] = useState(0)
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

  const result = detail.data
  const resultStatusKey = `${result?.id ?? ''}:${result?.status ?? ''}`
  const [prevResultStatusKey, setPrevResultStatusKey] =
    useState(resultStatusKey)
  if (resultStatusKey !== prevResultStatusKey) {
    setPrevResultStatusKey(resultStatusKey)
    setTradePage(0)
    setSelectedFocus(null)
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
  const tradePageCount = Math.max(1, Math.ceil(trades.length / TRADE_PAGE_SIZE))
  const visibleTrades = trades.slice(
    tradePage * TRADE_PAGE_SIZE,
    (tradePage + 1) * TRADE_PAGE_SIZE,
  )
  const resultBenchmark = parameterBenchmark(result?.parameters)
  const resultStrategy = result
    ? available.find((strategy) => strategy.id === result.strategy_id)
    : undefined
  const strategySymbols = resultStrategy?.definition.symbols
  const resultSymbols = useMemo(() => {
    const savedResultSymbols = parameterSymbols(result?.parameters)
    return savedResultSymbols.length
      ? savedResultSymbols
      : strategySymbols || []
  }, [result?.parameters, strategySymbols])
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
    if (brokerUnconfigured || !selectedStrategy || symbolError || !start || !end || start >= end)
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
                        {resultStrategy && !resultStrategy.is_template && (
                          <Button
                            variant={
                              resultStrategy.enabled ? 'danger' : 'primary'
                            }
                            disabled={toggleStrategy.isPending}
                            onClick={() => {
                              if (
                                !resultStrategy.enabled &&
                                tradingMode.isLive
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
                    {toggleStrategy.error && !enableConfirmOpen && (
                      <div style={{ marginTop: 12 }}>
                        <ErrorPanel error={toggleStrategy.error} />
                      </div>
                    )}
                  </Card>
                  {resultStrategy && !resultStrategy.is_template && (
                    <ConfirmDialog
                      open={enableConfirmOpen}
                      onClose={() => {
                        if (!toggleStrategy.isPending) {
                          setEnableConfirmOpen(false)
                          setEnableConfirmError('')
                        }
                      }}
                      onConfirm={() => {
                        setEnableConfirmError('')
                        toggleStrategy.mutate(
                          { id: resultStrategy.id, action: 'enable' },
                          {
                            onSuccess: () => setEnableConfirmOpen(false),
                            onError: (err) =>
                              setEnableConfirmError(
                                formatErrorMessage(
                                  err,
                                  '启用实盘策略失败，请稍后重试',
                                ),
                              ),
                          },
                        )
                      }}
                      tier="standard"
                      tone="danger"
                      title="确认启用实盘策略"
                      badge={{ label: tradingMode.accountName, tone: 'danger' }}
                      description={`启用策略“${resultStrategy.name}”后，当交易引擎运行且触发信号时，系统将向 ${tradingMode.accountName} 提交真实资金委托。`}
                      scopeItems={[
                        {
                          label: '目标账户',
                          value: tradingMode.accountName,
                        },
                        {
                          label: '策略与标的',
                          value: `${resultStrategy.name}（${resultStrategy.definition.symbols.join(' · ')}）`,
                        },
                      ]}
                      confirmLabel="确认启用实盘交易"
                      pendingLabel="正在启用..."
                      pending={toggleStrategy.isPending}
                      error={enableConfirmError}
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
                                {String(
                                  result.parameters.strategy_version ?? '未知',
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
                                          tradePage * TRADE_PAGE_SIZE + index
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
                                        return (
                                          <tr
                                            key={rowKey}
                                            className={
                                              clickable
                                                ? `clickable-row${isSelected ? ' selected-row' : ''}`
                                                : undefined
                                            }
                                            tabIndex={clickable ? 0 : undefined}
                                            aria-selected={
                                              clickable ? isSelected : undefined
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
                                                      focusTrade(trade, rowKey)
                                                    }
                                                  }
                                                : undefined
                                            }
                                          >
                                            <td className="symbol-cell">
                                              {trade.symbol}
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
                                            <td>{money(trade.entry_price)}</td>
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
                                {tradePageCount > 1 && (
                                  <div className="table-pagination">
                                    <Button
                                      variant="ghost"
                                      disabled={tradePage === 0}
                                      onClick={() =>
                                        setTradePage((page) => page - 1)
                                      }
                                    >
                                      上一页
                                    </Button>
                                    <span>
                                      第 {tradePage + 1} / {tradePageCount} 页
                                    </span>
                                    <Button
                                      variant="ghost"
                                      disabled={tradePage + 1 >= tradePageCount}
                                      onClick={() =>
                                        setTradePage((page) => page + 1)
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
                            <PaperComparisonPanel runId={result.id} />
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
          <BacktestHistory
            items={history.data || []}
            activeId={activeRunId}
            strategyNames={strategyNames}
            error={history.error}
            retrying={history.isFetching}
            onRetry={() => history.refetch()}
            onSelect={(id) => {
              setActiveRunId(id)
              setTradePage(0)
              setResultTab('overview')
              setActiveTab('run')
            }}
          />
        </SubTabPanel>
      )}
    </>
  )
}

function BacktestHistory({
  items,
  activeId,
  strategyNames,
  error,
  retrying,
  onRetry,
  onSelect,
}: {
  items: BacktestSummary[]
  activeId: string
  strategyNames: Map<string, string>
  error?: unknown
  retrying?: boolean
  onRetry?: () => void
  onSelect: (id: string) => void
}) {
  return (
    <Card>
      <div className="card-header">
        <div>
          <h2>最近回测</h2>
          <p>列表只加载摘要，点击时切换到单次回测并读取完整曲线和交易明细</p>
        </div>
        <History size={18} color="#a775ff" />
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
        <div className="backtest-history-list">
          {items.slice(0, 12).map((item) => {
            const symbols = parameterSymbols(item.parameters)
            const benchmark = parameterBenchmark(item.parameters)
            const active = item.id === activeId
            return (
              <button
                type="button"
                className={`backtest-history-item ${active ? 'active' : ''}`}
                key={item.id}
                onClick={() => onSelect(item.id)}
              >
                <span className={`history-status ${item.status}`}>
                  {['queued', 'running'].includes(item.status) ? (
                    <RotateCcw className="spin" size={14} />
                  ) : item.status === 'completed' ? (
                    <CheckCircle2 size={14} />
                  ) : (
                    <Clock3 size={14} />
                  )}
                </span>
                <span>
                  <strong>
                    {strategyNames.get(item.strategy_id) || '历史策略'}
                  </strong>
                  <small>
                    {symbols.join('、') || '原策略股票池'} · 基准 {benchmark} ·{' '}
                    {formatTime(item.created_at)}
                  </small>
                </span>
                <span
                  className={
                    Number(item.metrics?.total_return_pct) >= 0
                      ? 'positive'
                      : 'negative'
                  }
                >
                  {item.status === 'completed'
                    ? `${number(item.metrics.total_return_pct)}%`
                    : statusName(item.status)}
                </span>
              </button>
            )
          })}
        </div>
      ) : (
        <Empty
          title="还没有历史回测记录"
          detail="在单次回测标签页运行回测后，任务摘要会保留在这里。"
        />
      )}
    </Card>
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
