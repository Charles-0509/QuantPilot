// Shared Chinese label mappers for trading, monitoring, and configuration views.
const ACTION_LABELS: Record<string, string> = {
  buy: '买入',
  sell: '卖出',
  short: '卖出开空',
  cover: '买入平空',
}

const TIMEFRAME_LABELS: Record<string, string> = {
  '5min': '5分钟',
  '15min': '15分钟',
  '30min': '30分钟',
  '1hour': '1小时',
  '1day': '日线',
}

const ORDER_TYPE_LABELS: Record<string, string> = {
  market: '市价单',
  mkt: '市价单',
  limit: '限价单',
  lmt: '限价单',
  stop: '止损单',
  stp: '止损单',
  stop_limit: '止损限价单',
  trailing_stop: '移动止损单',
  bracket: '组合保护单',
  bracket_leg: '保护子单',
  oto: '触发关联单',
  oco: '二选一保护单',
  option_expiration: '期权到期',
  option_exercise: '期权行权',
  external: '外部委托',
}

const ORDER_STATUS_LABELS: Record<string, string> = {
  new: '待成交',
  accepted: '已受理',
  submitted: '已提交',
  presubmitted: '预提交',
  pending_new: '待确认',
  pending_submission: '等待提交',
  pending_reconciliation: '等待对账',
  accepted_for_bidding: '已受理竞价',
  held: '挂起待触发',
  partially_filled: '部分成交',
  partially_filled_canceled: '部分成交后撤单/到期',
  filled: '已成交',
  done_for_day: '当日结束',
  canceled: '已撤单',
  cancelled: '已撤单',
  expired: '已到期',
  replaced: '已改单',
  pending_cancel: '撤单中',
  pending_replace: '改单中',
  rejected: '已拒绝',
  stopped: '已停止',
  suspended: '已暂停',
  calculated: '已结算',
  inactive: '未激活',
  unknown: '状态未知',
}

const SIGNAL_STATUS_LABELS: Record<string, string> = {
  ...ORDER_STATUS_LABELS,
  pending: '待执行',
  risk_rejected: '风控拦截',
  skipped: '已跳过',
  failed: '执行失败',
  unfilled: '未成交',
  duplicate: '重复忽略',
}

const BACKTEST_STATUS_LABELS: Record<string, string> = {
  ...SIGNAL_STATUS_LABELS,
  rejected: '风控拒绝',
  expired: '限价单到期',
}

const EVENT_CATEGORY_LABELS: Record<string, string> = {
  risk: '风控',
  order: '订单',
  engine: '引擎',
  strategy: '策略',
  connection: '连接',
  broker: '券商',
  market_data: '行情',
  validation: '校验',
  cash_sweep: '现金管理',
  system: '系统',
  auth: '认证',
}

const CASH_SWEEP_STATE_LABELS: Record<string, string> = {
  disabled: '未启用',
  paused: '已暂停',
  cooldown: '冷却中',
  ready: '可执行',
}

const OPERATION_LABELS: Record<string, string> = {
  account: '账户信息',
  positions: '持仓同步',
  orders: '订单同步',
  'orders:open': '开放订单',
  'orders:all': '全部订单',
  clock: '交易时段',
  asset: '标的元数据',
  snapshots: '行情快照',
  latest_quotes: '实时报价',
  stock_bars: '股票K线',
  option_bars: '期权K线',
  option_quotes: '期权报价',
  option_snapshots: '期权快照',
  option_contract: '期权合约',
  submit_order: '提交委托',
  cancel_order: '撤销委托',
  liquidate: '平仓操作',
}

function normalizeCode(value: string): string {
  const trimmed = value.trim().toLowerCase()
  const dot = trimmed.lastIndexOf('.')
  return dot >= 0 ? trimmed.slice(dot + 1) : trimmed
}

export function actionLabel(action: string) {
  return ACTION_LABELS[action] ?? action
}

export function actionTone(action: string): 'success' | 'warning' {
  return action === 'buy' || action === 'cover' ? 'success' : 'warning'
}

export function timeframeLabel(timeframe?: string | null): string {
  if (!timeframe) return '—'
  return TIMEFRAME_LABELS[timeframe.trim().toLowerCase()] ?? timeframe
}

export function orderTypeLabel(type?: string | null): string {
  if (!type) return '—'
  return ORDER_TYPE_LABELS[normalizeCode(type)] ?? type
}

export function orderStatusLabel(status?: string | null): string {
  if (!status) return '—'
  return ORDER_STATUS_LABELS[normalizeCode(status)] ?? status
}

export function signalStatusLabel(status?: string | null): string {
  if (!status) return '—'
  return SIGNAL_STATUS_LABELS[normalizeCode(status)] ?? status
}

export function backtestStatusLabel(status?: string | null): string {
  if (!status) return '—'
  return BACKTEST_STATUS_LABELS[normalizeCode(status)] ?? status
}

export function eventCategoryLabel(category?: string | null): string {
  if (!category) return '—'
  return EVENT_CATEGORY_LABELS[category.trim().toLowerCase()] ?? category
}

export function cashSweepStateLabel(state?: string | null): string {
  if (!state) return '—'
  return CASH_SWEEP_STATE_LABELS[state.trim().toLowerCase()] ?? state
}

export function operationLabel(operation?: string | null): string {
  if (!operation) return '—'
  return OPERATION_LABELS[operation.trim().toLowerCase()] ?? operation
}
