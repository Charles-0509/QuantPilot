export type Timeframe = '5Min' | '15Min' | '30Min' | '1Hour' | '1Day'

export type Operand = {
  kind: 'price' | 'indicator' | 'number'
  field?: string | null
  indicator?: string | null
  params?: Record<string, number | boolean>
  value?: number | null
  offset?: number
}

export type Condition = {
  type: 'condition'
  left: Operand
  operator: '>' | '>=' | '<' | '<=' | '==' | 'crosses_above' | 'crosses_below'
  right: Operand
  label?: string
}

export type ConditionGroup = {
  type: 'group'
  op: 'AND' | 'OR'
  negate?: boolean
  children: Array<Condition | ConditionGroup>
}

export type RuleDefinition = {
  version: 1
  name: string
  description: string
  symbols: string[]
  timeframe: Timeframe
  warmup_bars: number
  schedule: { session: 'regular'; weekdays: number[] }
  entry: ConditionGroup
  exit: ConditionGroup
  position: {
    mode: 'percent_equity' | 'fixed_notional' | 'fixed_qty' | 'risk_based'
    value: number
    allow_pyramiding: boolean
    max_additions: number
    allocation?: 'list_order' | 'score' | 'budget_split'
    score_lookback?: number
  }
  order: {
    type: 'market' | 'limit'
    limit_offset_bps: number
    time_in_force: 'day' | 'gtc'
    stop_loss: PriceGuard | null
    take_profit: PriceGuard | null
    trailing_stop: { mode: 'percent' | 'price'; value: number } | null
  }
  risk: { max_symbol_pct: number; max_positions: number; cooldown_bars: number }
  direction?: 'long' | 'short'
  instrument?: 'stock' | 'option'
  option?: OptionConfig | null
}

export type OptionConfig = {
  right: 'call' | 'put'
  min_dte: number
  max_dte: number
  strike_mode: 'atm' | 'otm_pct' | 'itm_pct'
  strike_offset_pct: number
  min_open_interest: number
  max_spread_pct: number
  stop_loss_pct: number | null
  take_profit_pct: number | null
  close_dte: number
}

export type PriceGuard = {
  mode: 'percent' | 'atr'
  value: number
  atr_period: number
}

export type Strategy = {
  id: string
  name: string
  description: string
  template_key: string | null
  is_template: boolean
  enabled: boolean
  version: number
  definition: RuleDefinition
  created_at: string
  updated_at: string
}

export type StrategyVersion = {
  id: number
  strategy_id: string
  version: number
  definition: RuleDefinition
  created_at: string
}

export type BacktestRun = {
  id: string
  strategy_id: string
  status: string
  parameters: Record<string, unknown>
  metrics: Record<string, number>
  equity_curve: Array<{ timestamp: string; equity: number }>
  benchmark_curve: Array<{ timestamp: string; equity: number }>
  trades: Array<Record<string, string | number>>
  decisions?: BacktestDecision[] | null
  error: string | null
  created_at: string
  completed_at: string | null
}

export type BacktestSummary = Omit<
  BacktestRun,
  'equity_curve' | 'benchmark_curve' | 'trades' | 'decisions'
>

export type DraftBacktestResult = {
  id: string
  status: 'queued' | 'running' | 'completed' | 'failed'
  parameters: Record<string, unknown>
  metrics: Record<string, number | null>
  equity_curve: Array<{ timestamp: string; equity: number }>
  benchmark_curve: Array<{ timestamp: string; equity: number }>
  trade_count: number
  warnings: string[]
  error: string | null
  created_at: string
  completed_at: string | null
}

export type BacktestDecision = {
  symbol: string
  signal_time: string
  action: 'buy' | 'sell' | 'short' | 'cover'
  status:
    'pending' | 'filled' | 'rejected' | 'expired' | 'cancelled' | 'unfilled'
  reason?: string
  signal_price?: number
  requested_qty?: number | null
  requested_notional?: number | null
  approved_qty?: number | null
  approved_notional?: number | null
  limit_notional?: number | null
  priority_rank?: number
  fill_time?: string
  fill_price?: number
}

export type ScenarioSummary = {
  final_equity: number | null
  total_return_pct: number | null
  max_drawdown_pct: number | null
  trade_count: number | null
  win_rate_pct: number | null
  sharpe: number | null
}

export type FeedComparison = {
  primary_feed: string
  other_feed: string
  valid: boolean
  note: string
  primary_actual: Record<string, string>
  other_actual: Record<string, string>
  common_signals: number
  primary_only: number
  other_only: number
  primary_only_samples: string[][]
  other_only_samples: string[][]
  primary_trades: number
  other_trades: number
  primary_return_pct: number | null
  other_return_pct: number | null
  return_diff_pct: number | null
}

export type PaperComparisonRow = {
  symbol: string
  signal_time: string
  action: string
  stage:
    | 'signal'
    | 'risk'
    | 'quantity'
    | 'fill'
    | 'match'
    | 'version'
    | 'pending'
    | 'fees'
  stage_label: string
  version_mismatch?: boolean
  missing_fields?: string[]
  backtest?: {
    status: string
    reason?: string
    requested_qty?: number
    approved_qty?: number
    approved_notional?: number
    fill_price?: number
    fill_time?: string
    qty?: number
    fees?: number
    data_feed?: string
  }
  paper?: {
    status: string
    reason?: string
    requested_qty?: number
    approved_qty?: number
    approved_notional?: number
    equity?: number
    filled_qty?: number
    fill_price?: number
    fill_time?: string
    source?: string
    fees?: number
    order_id?: string
    reference_price?: number
    data_feed?: string
    decision_time?: string
    submitted_at?: string
  }
}

export type PaperComparison = {
  summary: {
    matched: number
    backtest_only: number
    paper_only: number
    total: number
    by_stage: Record<string, number>
  }
  first_divergence: {
    signal_time: string
    symbol: string
    stage: string
    stage_label: string
  } | null
  rows: PaperComparisonRow[]
  window: { start: string; end: string }
  note: string
}

export type RiskActionItem = {
  order_id: string
  client_order_id: string
  symbol: string
  side: string
  type: string
  status: string
  remaining_qty: number
  role: string
  role_label: string
}
export type ProtectionRow = {
  strategy_id: string
  symbol: string
  owned_qty: number
  protected_qty: number
  status:
    | 'protected'
    | 'unprotected'
    | 'over_protected'
    | 'not_configured'
    | 'engine_managed'
    | 'unknown'
  broker_qty?: number
  strategy_name?: string
  message?: string
  stop_price?: number
  take_price?: number
  quote_at?: string
  bid?: number
  review_required?: boolean
}

export type RiskAction = {
  id: number
  kind:
    | 'circuit_breaker'
    | 'user_pause'
    | 'strategy_entries'
    | 'account_cancel'
    | 'emergency_liquidate'
    | 'single_order_cancel'
    | 'single_position_close'
  scope: 'entries' | 'strategy' | 'account' | 'order' | 'position'
  reason: string
  status: 'completed' | 'pending_reconciliation'
  details: {
    observed_at?: string
    cancelled?: RiskActionItem[]
    other_terminal?: RiskActionItem[]
    unconfirmed?: string[]
    initial_cancelled?: RiskActionItem[]
    initial_snapshot?: {
      observed_at?: string
      protection?: ProtectionRow[]
      kept?: RiskActionItem[]
    }
    still_open?: RiskActionItem[]
    kept?: RiskActionItem[]
    protection?: ProtectionRow[]
    protection_problems?: ProtectionRow[]
    errors?: Record<string, string>
    checks?: Array<{
      observed_at: string
      status: string
      still_open: number
      protection_problems: number
    }>
    note?: string
  }
  created_at: string
  updated_at: string
}

export type ResearchTrial = {
  id: string
  label: string
  kind: 'base' | 'neighbor' | 'custom'
  definition_hash: string
  dataset_sha256: string
  metrics: Record<string, number | null>
  created_at: string
}

export type ResearchStudy = {
  id: string
  strategy_id: string
  strategy_version: number
  status:
    | 'preparing'
    | 'exploring'
    | 'training'
    | 'frozen'
    | 'evaluating'
    | 'evaluated'
    | 'failed'
  train_start: string
  train_end: string
  oos_end: string
  parameters: Record<string, unknown>
  trial_count: number
  frozen_trial_id: string | null
  frozen_at: string | null
  error: string | null
  created_at: string
  updated_at: string
  trials?: ResearchTrial[]
  stability?: {
    neighbors: number
    base_return_pct?: number
    neighbor_min_return_pct?: number
    neighbor_max_return_pct?: number
    neighbor_profitable_share?: number
    fragile?: boolean
  }
  frozen_definition?: RuleDefinition | null
  report?: ResearchReport | null
}

export type ResearchReport = {
  evaluated_at: string
  dataset_sha256: string
  frozen_definition_hash: string
  trial_count: number
  train: Record<string, number | null> | null
  out_of_sample: Record<string, number | null>
  stress: Array<
    { label: string; slippage_bps: number; extra_commission: number } & Record<
      string,
      number | null | string
    >
  >
  breakdown: {
    annual_basis?: 'mark_to_market' | 'closed_trades'
    concentration_basis?: 'loss' | 'profit'
    top_trade_count?: number
    symbols: Array<{
      symbol: string
      pnl: number
      trades: number
      return_pct: number
      share_of_pnl: number | null
      buy_hold_pct: number | null
      excess_contribution_pct?: number | null
    }>
    years: Array<{
      year: number
      pnl: number | null
      trades: number
      return_pct: number | null
      benchmark_pct: number | null
      excess_pct: number | null
      share_of_pnl: number | null
    }>
    total_pnl: number
    top5_trades_share: number | null
    ambiguous_trades: number
    answers: Record<
      'single_symbol' | 'single_year' | 'ambiguous_trades',
      { answer: boolean | null; detail: string }
    >
  }
  intrabar_scenarios?: {
    conservative: ScenarioSummary
    optimistic: ScenarioSummary
  } | null
}

export type ConnectionState =
  'unconfigured' | 'connected' | 'degraded' | 'circuit_open' | 'unknown'

export type ConnectionStatus = {
  broker?: 'alpaca' | 'ibkr'
  account_id?: string
  configured: boolean
  connected: boolean
  state?: ConnectionState
  paper: boolean
  feed: string
  source?: 'web' | 'env' | 'none'
  message: string
  consecutive_failures?: number
  last_success_at?: string | null
  last_failure_at?: string | null
  retry_at?: string | null
  last_error_category?: string | null
  execution_dependencies_ready?: boolean
  operation_issues?: Array<{
    operation: string
    channel: string
    category?: string
    at?: string
  }>
}

export type EngineOperationalStatus =
  'active' | 'degraded' | 'circuit_open' | 'paused' | 'reconciling'

export type ExecutionIncident = {
  id: number
  symbol: string
  status: string
  reason: string
  updated_at: string
  details: {
    actual_qty?: number | null
    owned_qty?: number
    reserved_sell_qty?: number
    snapshot_started_at?: string
    positions_observed_at?: string
    orders_observed_at?: string
    snapshot_completed_at?: string
    snapshot_error?: string
    destructive?: boolean
    resolution?: string
    snapshot_attempts?: number
    symbol_endpoint_qty?: number
    triggered_at?: string
    open_orders?: Array<{
      id: string
      parent_order_id?: string
      status: string
      qty: string | number
      filled_qty: string | number
      remaining_qty?: number
    }> | null
  }
}

export type EngineStatus = {
  status: string
  broker?: 'alpaca' | 'ibkr'
  control_context?: string
  operational_status?: EngineOperationalStatus
  operational_reason?: string
  accepting_new_orders?: boolean
  reason: string
  last_heartbeat: string | null
  enabled_strategies?: number
  paper?: boolean
  connection_state?: ConnectionState
  last_alpaca_success_at?: string | null
  next_retry_at?: string | null
  active_incidents?: string[]
  execution_incidents?: ExecutionIncident[]
  evaluation_health?: EvaluationHealth
  blocked_symbols?: string[]
  last_reconciled_at?: string | null
  reconciliation_error?: string | null
  unresolved_orders?: Array<{
    symbol: string
    qty: number
    purpose: string
    created_at: string
    reference?: string
    error?: string
  }>
}

export type EvaluationRow = {
  strategy_id: string
  strategy_name: string
  symbol: string
  timeframe: Timeframe
  outcome: string
  bar_timestamp: string | null
  checked_at: string
  stalled: boolean
  entry_matched?: boolean
  exit_matched?: boolean
  has_position?: boolean
  error?: string
}

export type EvaluationHealth = {
  checked_at: string
  expected?: number
  missing?: string[]
  tracked: number
  stalled: string[]
  rows: EvaluationRow[]
}

export type PortfolioPosition = {
  symbol: string
  qty: number
  side: string
  avg_entry_price: number | null
  current_price: number | null
  market_value: number
  cost_basis: number | null
  unrealized_pl: number | null
  unrealized_plpc: number | null
  change_today_pct: number | null
  owners: Array<{
    strategy_id: string
    strategy_name: string
    qty: number
    side?: 'long' | 'short'
  }>
  strategy_qty: number
  unattributed_qty: number
  cash_management_qty?: number
  exposure_pct?: number
  instrument?: 'stock' | 'option'
  underlying?: string
  expiration?: string
  option_right?: 'call' | 'put'
  strike?: number
}

export type PortfolioOrder = {
  purpose?: string
  id: string
  parent_order_id: string | null
  symbol: string
  side: string
  type: string
  status: string
  qty: string | number | null
  filled_qty: string | number | null
  limit_price: string | number | null
  stop_price: string | number | null
  submitted_at: string | null
  strategy_id?: string | null
  strategy_name: string | null
}

export type PortfolioSnapshot = {
  snapshot_id?: string
  protection?: ProtectionRow[]
  risk_limits?: {
    max_symbol_pct: number
    max_total_exposure_pct: number
    cash_sweep_enabled: boolean
  }
  as_of: string
  source: string
  paper: boolean
  status: 'ok' | 'suspect' | 'unavailable'
  errors: string[]
  checks: string[]
  market_open?: boolean
  next_open?: string | null
  next_close?: string | null
  account?: {
    equity: number
    last_equity: number | null
    cash: number
    buying_power: number
    market_value: number
    day_change: number | null
    day_change_pct: number | null
    exposure_pct: number | null
    risk_exposure_pct?: number
    trading_blocked: boolean
  }
  positions?: PortfolioPosition[]
  orders?: PortfolioOrder[]
}

export type CashSweepStatus = {
  state: 'disabled' | 'paused' | 'cooldown' | 'ready'
  reason: string
  until: string | null
  last_rotation_at: string | null
  min_trade_usd: number
  recent_orders?: Array<{
    reference: string
    created_at: string
    symbol: string
    side: 'buy' | 'sell'
    qty: number
    filled_qty?: number
    status: string
    reason?: string | null
  }>
}

export type DataAvailability = 'fresh' | 'stale' | 'unavailable' | boolean

export type DashboardData = {
  connection: ConnectionStatus
  portfolio?: PortfolioSnapshot
  engine: EngineStatus
  events: Array<{
    id?: number
    level: string
    category: string
    message: string
    created_at: string
  }>
  signals: Array<{
    symbol: string
    strategy_id?: string
    strategy_name?: string
    action: string
    price: number
    reason: string
    status: string
    created_at: string
  }>
  fills?: Array<{
    order_id?: string
    strategy_id?: string
    time_confirmed?: boolean
    filled_at: string
    symbol: string
    side: string
    qty: number
    requested_qty?: number | null
    status?: string
    account_confirmed?: boolean
    price: number | null
    kind: string
    label: string
    strategy_name: string
  }>
}

export type RiskSettings = {
  id: number
  max_symbol_pct: number
  max_total_exposure_pct: number
  max_positions: number
  max_daily_loss_pct: number
  max_intraday_drawdown_pct: number
  stale_data_seconds: number
  cash_sweep_enabled: boolean
  cash_sweep_symbol: string
  cash_sweep_buffer_pct: number
  cash_sweep_paused_until: string | null
  cash_sweep_cooldown_minutes: number
  cash_sweep_min_trade_usd: number
}

export type ConnectionConfig = {
  configured: boolean
  paper: true
  source: 'web' | 'env' | 'none'
  api_key_hint: string | null
  feed: 'iex'
  updated_at: string | null
}

export type AuthUser = {
  id: number
  username: string
  role: 'admin' | 'user'
  is_active: boolean
  alpaca_configured: boolean
  created_at: string
  last_login_at: string | null
}

export type AuthStatus = {
  setup_required: boolean
  authenticated: boolean
  user: AuthUser | null
}

export type OAuthToken = {
  access_token: string
  token_type: 'bearer'
  expires_in: number
  scope: 'admin' | 'user'
}

export type PerformanceTrade = {
  symbol: string
  qty: number
  entry_time: string
  entry_price: number
  entry_reason: string
  exit_time: string
  exit_price: number
  exit_kind: string
  exit_label: string
  exit_reason: string
  pnl: number
  pnl_pct: number
  holding_minutes: number
  exit_order_id: string
  side?: 'long' | 'short'
}

export type StrategyPerformanceSummary = {
  strategy_id: string
  name: string
  enabled: boolean
  symbols: string[]
  realized_pnl: number
  unrealized_pnl: number | null
  total_pnl: number | null
  trades: number
  wins: number
  losses: number
  win_rate: number | null
  profit_factor: number | null
  max_drawdown: number
  realized_max_drawdown?: number
  mtm_max_drawdown_pct?: number | null
  valuation_complete?: boolean
  open_lot_count: number
}

export type StrategyPerformanceDetail = StrategyPerformanceSummary & {
  avg_win: number | null
  avg_loss: number | null
  capital_base?: number | null
  mtm_curve?: Array<{
    date: string
    equity: number
    realized: number
    unrealized: number
    complete: boolean
  }>
  valuation_missing?: string[]
  fees?: number
  avg_holding_minutes: number | null
  exit_breakdown: Record<string, { count: number; pnl: number }>
  trade_list: PerformanceTrade[]
  total_trades?: number
  page?: number
  page_size?: number
  total_pages?: number
  open_lots: Array<{
    symbol: string
    qty: number
    side?: 'long' | 'short'
    entry_price: number
    entry_time: string
    current_price: number | null
    unrealized_pnl: number | null
  }>
  ownership_cleared_qty: number
  unmatched_sell_qty: number
  unpriced_owned_qty?: number
  diagnosis: string[]
  first_trade_at: string | null
}

export type StrategyDraft = {
  definition: RuleDefinition
  explanation: string
  assumptions: string[]
  warnings: string[]
}

export type MarketDataInfo = {
  source: 'alpaca' | 'ibkr'
  label: string
  live: string
  history: string
  configured_source?: 'alpaca' | 'ibkr'
}

export type AiProvider = 'openai' | 'openai_responses' | 'anthropic'

export type AiSettings = {
  configured: boolean
  provider: AiProvider
  base_url: string
  model: string
  updated_at: string | null
}

export type WatchlistGroup = {
  id: number
  name: string
  position: number
  symbols: string[]
}

export type WatchQuote = {
  symbol: string
  price: number | null
  price_time: string | null
  session: 'pre' | 'regular' | 'post' | 'closed' | null
  prev_close: number | null
  change: number | null
  change_pct: number | null
  open: number | null
  high: number | null
  low: number | null
  volume_live: number | null
  prev_volume: number | null
  avg_volume_30: number | null
  high_52w: number | null
  low_52w: number | null
  history_feed: string | null
  live_feed: string | null
}

export type SymbolDetail = WatchQuote & {
  name: string | null
  exchange: string | null
  asset_class: string | null
}

export type AlertChannelType = 'slack' | 'discord' | 'telegram' | 'custom'
export type AlertSeverityFilter = 'critical' | 'all'

export type AlertChannel = {
  id: string
  name: string
  channel_type: AlertChannelType
  url_preview: string
  has_bearer_token: boolean
  severity_filter: AlertSeverityFilter
  enabled: boolean
  cooldown_seconds: number
  created_at: string
  updated_at: string
}

export type AlertDelivery = {
  id: number
  channel_id: string | null
  channel_name: string
  channel_type: string
  event_category: string
  severity: string
  symbol: string | null
  message: string
  status: 'sent' | 'failed' | 'suppressed'
  http_status: number | null
  latency_ms: number | null
  attempts: number
  error: string | null
  created_at: string
}

export type AlertTestResult = {
  ok: boolean
  http_status: number | null
  latency_ms: number | null
  error: string | null
}

export type ActiveAlertItem = {
  id: string
  severity: string
  category: string
  symbol: string | null
  message: string
  created_at: string
}

export type ActiveAlertsSummary = {
  incident_count: number
  items: ActiveAlertItem[]
}
