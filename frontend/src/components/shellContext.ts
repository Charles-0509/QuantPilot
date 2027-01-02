import { createContext, useContext, useEffect } from 'react'
import type { ConnectionStatus } from '../types'

export type WsConnectionState = 'connected' | 'reconnecting' | 'disconnected'

export const WsStatusContext = createContext<WsConnectionState>('disconnected')
export const WsReconnectContext = createContext<() => void>(() => {})

export function useWsStatus() {
  return useContext(WsStatusContext)
}

export function wsAwareRefetchInterval(
  wsState: WsConnectionState,
  fallbackMs: number,
  connectedMs: number | false = false,
): number | false {
  return wsState === 'connected' ? connectedMs : fallbackMs
}

export function useWsAwareRefetchInterval(
  fallbackMs: number,
  connectedMs: number | false = false,
): number | false {
  const wsState = useWsStatus()
  return wsAwareRefetchInterval(wsState, fallbackMs, connectedMs)
}

export function useWsReconnect() {
  return useContext(WsReconnectContext)
}
export type TradingMode = 'live' | 'paper' | 'unknown'

export type TradingModeCopy = {
  accountLabel: string
  accountShort: string
  tradingLabel: string
  dashboardEyebrow: string
  tradingEyebrow: string
  performanceEyebrow: string
  startEngineButton: string
  enableTradingButton: string
  disableTradingButton: string
  strategyEnableButton: string
  strategiesSectionSubtitle: string
  strategiesEmptyDetail: string
  performanceLoadingLabel: string
  performanceEmptyDetail: string
  riskCashSweepSubtitle: string
  editorPyramidingHint: string
  editorAllocationHint: string
  backtestDecisionsHint: string
  comparisonTitle: string
  comparisonSubtitle: string
  comparisonLoadingLabel: string
  comparisonOnlyLabel: string
  comparisonColumnLabel: string
}

export type TradingModeContextValue = {
  mode: TradingMode
  isLive: boolean
  isPaper: boolean
  isUnknown: boolean
  broker: string | null
  brokerLabel: string
  accountId: string | null
  accountName: string
  connected: boolean
  copy: TradingModeCopy
}

const COPY_BY_MODE: Record<TradingMode, TradingModeCopy> = {
  live: {
    accountLabel: '实盘',
    accountShort: '实盘账户',
    tradingLabel: '实盘交易',
    dashboardEyebrow: 'MISSION CONTROL / LIVE ACCOUNT',
    tradingEyebrow: 'AUTONOMOUS EXECUTION / LIVE',
    performanceEyebrow: 'LIVE ACCOUNT ATTRIBUTION',
    startEngineButton: '启动实盘引擎',
    enableTradingButton: '启用实盘交易',
    disableTradingButton: '停止实盘交易',
    strategyEnableButton: '启用实盘交易',
    strategiesSectionSubtitle: '自定义策略支持一键快速回测、编辑与实盘启停',
    strategiesEmptyDetail:
      '复制内置模板或创建空白策略，完成回测后再启用实盘交易。',
    performanceLoadingLabel: '正在按策略汇总实盘成交',
    performanceEmptyDetail: '策略在实盘账户成交后，这里会自动出现。',
    riskCashSweepSubtitle:
      '只用实盘账户可核实的现金与现金管理份额；启用后将按冷却期与最小买入阈值管理闲置资金。',
    editorPyramidingHint:
      '例如 3 表示首次建仓后最多再加仓 2 次；回测与实盘按同一规则计数。',
    editorAllocationHint:
      '资金或持仓名额不够时决定谁先成交；回测与实盘使用同一顺序，落选原因会写入逐笔决策。',
    backtestDecisionsHint:
      '每个信号的申请数量、风控结论和成交；超限的入场整单拒绝，与实盘规则相同',
    comparisonTitle: '与实盘逐笔对照',
    comparisonSubtitle:
      '按“行情 → 信号 → 风控 → 委托 → 成交”找出回测与实盘第一次不一致的环节',
    comparisonLoadingLabel: '正在匹配实盘信号与成交',
    comparisonOnlyLabel: '仅实盘',
    comparisonColumnLabel: '实盘',
  },
  paper: {
    accountLabel: '模拟盘',
    accountShort: '模拟盘',
    tradingLabel: '模拟交易',
    dashboardEyebrow: 'MISSION CONTROL / PAPER ENVIRONMENT',
    tradingEyebrow: 'AUTONOMOUS EXECUTION / PAPER',
    performanceEyebrow: 'PAPER ATTRIBUTION',
    startEngineButton: '启动引擎',
    enableTradingButton: '启用模拟交易',
    disableTradingButton: '停止模拟交易',
    strategyEnableButton: '启用',
    strategiesSectionSubtitle: '自定义策略支持一键快速回测、编辑与模拟盘启停',
    strategiesEmptyDetail:
      '复制内置模板或创建空白策略，完成回测后再启用模拟交易。',
    performanceLoadingLabel: '正在按策略汇总模拟盘成交',
    performanceEmptyDetail: '策略在模拟盘成交后，这里会自动出现。',
    riskCashSweepSubtitle:
      '只用模拟盘可核实的现金与现金管理份额；启用后将按冷却期与最小买入阈值管理闲置资金。',
    editorPyramidingHint:
      '例如 3 表示首次建仓后最多再加仓 2 次；回测与模拟盘按同一规则计数。',
    editorAllocationHint:
      '资金或持仓名额不够时决定谁先成交；回测与模拟盘使用同一顺序，落选原因会写入逐笔决策。',
    backtestDecisionsHint:
      '每个信号的申请数量、风控结论和成交；超限的入场整单拒绝，与模拟盘规则相同',
    comparisonTitle: '与模拟盘逐笔对照',
    comparisonSubtitle:
      '按“行情 → 信号 → 风控 → 委托 → 成交”找出回测与模拟盘第一次不一致的环节',
    comparisonLoadingLabel: '正在匹配模拟盘信号与成交',
    comparisonOnlyLabel: '仅模拟盘',
    comparisonColumnLabel: '模拟盘',
  },
  unknown: {
    accountLabel: '当前账户',
    accountShort: '当前账户',
    tradingLabel: '当前账户交易',
    dashboardEyebrow: 'MISSION CONTROL / ACCOUNT',
    tradingEyebrow: 'AUTONOMOUS EXECUTION',
    performanceEyebrow: 'ACCOUNT ATTRIBUTION',
    startEngineButton: '启动引擎',
    enableTradingButton: '启用当前账户交易',
    disableTradingButton: '停止当前账户交易',
    strategyEnableButton: '启用',
    strategiesSectionSubtitle: '自定义策略支持一键快速回测、编辑与当前账户启停',
    strategiesEmptyDetail:
      '复制内置模板或创建空白策略，完成回测后再启用当前账户交易。',
    performanceLoadingLabel: '正在按策略汇总当前账户成交',
    performanceEmptyDetail: '策略在当前账户成交后，这里会自动出现。',
    riskCashSweepSubtitle:
      '只用当前账户可核实的现金与现金管理份额；启用后将按冷却期与最小买入阈值管理闲置资金。',
    editorPyramidingHint:
      '例如 3 表示首次建仓后最多再加仓 2 次；回测与当前账户按同一规则计数。',
    editorAllocationHint:
      '资金或持仓名额不够时决定谁先成交；回测与当前账户使用同一顺序，落选原因会写入逐笔决策。',
    backtestDecisionsHint:
      '每个信号的申请数量、风控结论和成交；超限的入场整单拒绝，与当前账户规则相同',
    comparisonTitle: '与当前账户逐笔对照',
    comparisonSubtitle:
      '按“行情 → 信号 → 风控 → 委托 → 成交”找出回测与当前账户第一次不一致的环节',
    comparisonLoadingLabel: '正在匹配当前账户信号与成交',
    comparisonOnlyLabel: '仅当前账户',
    comparisonColumnLabel: '当前账户',
  },
}

export function formatBrokerLabel(broker?: string | null): string {
  if (!broker) return 'IBKR'
  if (broker.toLowerCase() === 'ibkr') return 'IBKR'
  if (broker.toLowerCase() === 'alpaca') return 'Alpaca'
  return broker.toUpperCase()
}

export function createTradingModeValue(
  connection?: Partial<ConnectionStatus> | null,
  hasError = false,
): TradingModeContextValue {
  const configured = connection?.configured !== false
  const mode: TradingMode =
    hasError ||
    !connection ||
    !configured ||
    typeof connection.paper !== 'boolean'
      ? 'unknown'
      : connection.paper === false
        ? 'live'
        : 'paper'
  const broker = connection?.broker ?? null
  const brokerLabel = broker ? formatBrokerLabel(broker) : '券商'
  const accountId = connection?.account_id?.trim() || null
  const accountSuffix = accountId ? ` (${accountId})` : ''
  const accountName =
    mode === 'live'
      ? `${broker ? formatBrokerLabel(broker) : 'IBKR'} 真实账户${accountSuffix}`
      : mode === 'paper'
        ? `${brokerLabel} 模拟账户${accountSuffix}`
        : '当前账户'

  return {
    mode,
    isLive: mode === 'live',
    isPaper: mode === 'paper',
    isUnknown: mode === 'unknown',
    broker,
    brokerLabel: broker ? formatBrokerLabel(broker) : 'IBKR',
    accountId,
    accountName,
    connected: Boolean(connection?.connected),
    copy: COPY_BY_MODE[mode],
  }
}

export function resolveEffectiveTradingMode(
  contextMode: TradingModeContextValue,
  localPaper?: boolean | null,
  localBroker?: string | null,
  localAccountId?: string | null,
): TradingModeContextValue {
  const accountId = localAccountId?.trim() || contextMode.accountId || undefined
  if (localPaper === false && !contextMode.isLive) {
    return createTradingModeValue({
      broker: (localBroker || contextMode.broker || 'ibkr') as
        'alpaca' | 'ibkr',
      configured: true,
      connected: contextMode.connected,
      paper: false,
      account_id: accountId,
    })
  }
  if (contextMode.isUnknown && typeof localPaper === 'boolean') {
    return createTradingModeValue({
      broker: (localBroker || contextMode.broker || undefined) as
        'alpaca' | 'ibkr' | undefined,
      configured: true,
      connected: contextMode.connected,
      paper: localPaper,
      account_id: accountId,
    })
  }
  if (accountId && accountId !== contextMode.accountId) {
    return createTradingModeValue({
      broker: (localBroker || contextMode.broker || undefined) as
        'alpaca' | 'ibkr' | undefined,
      configured: !contextMode.isUnknown,
      connected: contextMode.connected,
      paper:
        contextMode.mode === 'unknown'
          ? undefined
          : contextMode.mode === 'paper',
      account_id: accountId,
    })
  }
  return contextMode
}

export const TradingModeContext = createContext<TradingModeContextValue>(
  createTradingModeValue(null),
)

export function useTradingMode() {
  return useContext(TradingModeContext)
}

export type LiveBannerOverride = {
  isLive?: boolean
  broker?: string | null
  accountId?: string | null
} | null

export const LiveBannerOverrideContext = createContext<
  (override: LiveBannerOverride) => void
>(() => {})

export function useLiveBannerOverride(override: LiveBannerOverride) {
  const setOverride = useContext(LiveBannerOverrideContext)
  const isLive = override?.isLive
  const broker = override?.broker ?? null
  const accountId = override?.accountId ?? null
  const hasOverride = override !== null
  useEffect(() => {
    if (!hasOverride) {
      setOverride(null)
      return
    }
    setOverride({ isLive, broker, accountId })
    return () => setOverride(null)
  }, [setOverride, hasOverride, isLive, broker, accountId])
}
