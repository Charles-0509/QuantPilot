import { formatShanghaiDateTime } from './time'

export class ApiError extends Error {
  status: number
  constructor(message: string, status: number) {
    super(message)
    this.status = status
  }
}

const FIELD_LABELS: Record<string, string> = {
  'definition.name': '策略名称',
  'definition.description': '策略说明',
  'definition.symbols': '股票池',
  'definition.timeframe': 'K线周期',
  'definition.warmup_bars': '预热K线数',
  'definition.direction': '交易方向',
  'definition.instrument': '交易品种',
  'definition.schedule.weekdays': '交易星期',
  'definition.risk.max_symbol_pct': '单股票上限 %',
  'definition.risk.max_positions': '最大持仓只数',
  'definition.risk.cooldown_bars': '冷却K线数',
  'definition.position.mode': '仓位模式',
  'definition.position.value': '仓位数值',
  'definition.position.max_additions': '最大加仓次数',
  'definition.position.allocation': '资金分配方式',
  'definition.position.score_lookback': '评分回看K线数',
  'definition.order.type': '委托类型',
  'definition.order.limit_offset_bps': '限价偏移基点',
  'definition.order.time_in_force': '订单有效期',
  'definition.order.stop_loss.value': '止损数值',
  'definition.order.stop_loss.atr_period': '止损 ATR 周期',
  'definition.order.take_profit.value': '止盈数值',
  'definition.order.take_profit.atr_period': '止盈 ATR 周期',
  'definition.order.trailing_stop.value': '移动止损数值',
  'definition.option': '期权参数',
  'definition.option.right': '期权合约类型',
  'definition.option.min_dte': '期权最短到期天数',
  'definition.option.max_dte': '期权最长到期天数',
  'definition.option.strike_mode': '行权价模式',
  'definition.option.strike_offset_pct': '行权价偏移 %',
  'definition.option.min_open_interest': '期权最小持仓量',
  'definition.option.max_spread_pct': '期权最大买卖价差 %',
  'definition.option.stop_loss_pct': '期权权利金止损 %',
  'definition.option.take_profit_pct': '期权权利金止盈 %',
  'definition.option.close_dte': '期权到期前平仓天数',
  'option.right': '期权合约类型',
  'option.min_dte': '期权最短到期天数',
  'option.max_dte': '期权最长到期天数',
  'option.strike_mode': '行权价模式',
  'option.strike_offset_pct': '行权价偏移 %',
  'option.min_open_interest': '期权最小持仓量',
  'option.max_spread_pct': '期权最大买卖价差 %',
  'option.stop_loss_pct': '期权权利金止损 %',
  'option.take_profit_pct': '期权权利金止盈 %',
  'option.close_dte': '期权到期前平仓天数',
  'definition.paper_validation.expires_at': '模拟验证过期时间',
  'definition.paper_validation.max_entries': '模拟验证最大开仓次数',
  'definition.paper_validation.max_quantity': '模拟验证最大股数',
  'definition.paper_validation.max_notional': '模拟验证最大金额',
  max_symbol_pct: '单股票持仓上限 %',
  max_total_exposure_pct: '总持仓上限 %',
  max_positions: '最大持仓只数',
  max_daily_loss_pct: '单日亏损限制 %',
  max_intraday_drawdown_pct: '盘中最大回撤限制 %',
  stale_data_seconds: '行情数据过期阈值',
  cash_sweep_enabled: '启用自动现金管理',
  cash_sweep_symbol: '现金管理理财标的',
  cash_sweep_buffer_pct: '现金保留缓冲比例',
  cash_sweep_paused_until: '暂停自动买入至',
  cash_sweep_cooldown_minutes: '买入/赎回后冷却（分钟）',
  cash_sweep_min_trade_usd: '最小买入金额（USD）',
  strategy_id: '策略',
  start: '开始日期',
  end: '结束日期',
  initial_cash: '初始资金',
  slippage_bps: '滑点（基点）',
  commission: '每笔佣金',
  symbols: '回测标的',
  benchmark: '对比基准',
  data_feed: '行情数据',
  provider: '模型服务商',
  base_url: '接口地址',
  model: '模型名称',
  api_key: 'API 密钥',
  username: '用户名',
  password: '密码',
  old_password: '原密码',
  new_password: '新密码',
}

function translateValidationMsg(msg: string): string {
  if (!msg) return msg
  let res = msg.replace(/^Value error,\s*/i, '')
  res = res.replace(
    /Input should be less than or equal to (\d+(?:\.\d+)?)/g,
    '数值必须小于或等于 $1',
  )
  res = res.replace(
    /Input should be greater than or equal to (\d+(?:\.\d+)?)/g,
    '数值必须大于或等于 $1',
  )
  res = res.replace(
    /Input should be greater than (\d+(?:\.\d+)?)/g,
    '数值必须大于 $1',
  )
  res = res.replace(
    /Input should be less than (\d+(?:\.\d+)?)/g,
    '数值必须小于 $1',
  )
  res = res.replace(/Field required/g, '不能为空')
  res = res.replace(
    /String should have at least (\d+) characters/g,
    '字符长度至少为 $1 位',
  )
  res = res.replace(
    /String should have at most (\d+) characters/g,
    '字符长度最多为 $1 位',
  )
  res = res.replace(
    /String should match pattern '\^https\?:\/\/'/g,
    '格式不正确，必须以 http:// 或 https:// 开头',
  )
  res = res.replace(
    /String should match pattern '([^']+)'/g,
    '格式不符合要求（需匹配 $1）',
  )
  res = res.replace(/String should match pattern \S+/g, '格式不符合要求')
  res = res.replace(
    /List should have at least (\d+) items/g,
    '列表至少需要 $1 项',
  )
  res = res.replace(
    /List should have at most (\d+) items/g,
    '列表最多允许 $1 项',
  )
  res = res.replace(
    /Input should be a valid integer, unable to parse string as an integer/g,
    '请输入有效的整数',
  )
  res = res.replace(
    /Input should be a valid number, unable to parse string as a number/g,
    '请输入有效的数字',
  )
  res = res.replace(
    /Input should be a valid boolean, unable to parse string as a boolean/g,
    '请输入有效的布尔值',
  )
  return res
}

export function formatApiErrorDetail(
  payload: unknown,
  fallback: string,
): string {
  if (!payload || typeof payload !== 'object') return fallback
  const record = payload as Record<string, unknown>
  const detail = record.detail ?? record.message ?? record.error
  if (typeof detail === 'string' && detail.trim())
    return translateValidationMsg(detail)
  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => {
        if (typeof item === 'string') return translateValidationMsg(item)
        if (item && typeof item === 'object') {
          const entry = item as Record<string, unknown>
          const rawLoc = Array.isArray(entry.loc)
            ? entry.loc.filter((l) => l !== 'body').join('.')
            : ''
          const locLabel = FIELD_LABELS[rawLoc] || rawLoc
          const rawMsg =
            typeof entry.msg === 'string'
              ? entry.msg
              : typeof entry.message === 'string'
                ? entry.message
                : JSON.stringify(item)
          const msg = translateValidationMsg(rawMsg)
          return locLabel ? `${locLabel}: ${msg}` : msg
        }
        return String(item)
      })
      .filter(Boolean)
    if (messages.length) return messages.join('；')
  }
  if (detail && typeof detail === 'object') {
    try {
      return JSON.stringify(detail)
    } catch {
      return fallback
    }
  }
  return fallback
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const method = (init?.method || 'GET').toUpperCase()
  const csrf = readCookie('quantpilot_csrf')
  const defaultSignal =
    method === 'GET'
      ? AbortSignal.timeout(
          path.startsWith('/api/market/') ||
            path.startsWith('/api/performance/')
            ? 60000
            : 15000,
        )
      : method === 'POST' && path === '/api/ai/strategy-draft'
        ? AbortSignal.timeout(95000)
        : undefined
  const response = await fetch(path, {
    ...init,
    signal: init?.signal ?? defaultSignal,
    credentials: 'include',
    headers: {
      'Content-Type': 'application/json',
      ...(csrf && !['GET', 'HEAD', 'OPTIONS'].includes(method)
        ? { 'X-CSRF-Token': csrf }
        : {}),
      ...(init?.headers || {}),
    },
  })
  if (!response.ok) {
    let message = `请求失败 (${response.status})`
    try {
      const payload = await response.json()
      message = formatApiErrorDetail(payload, message)
    } catch {
      // Keep the fallback message.
    }
    if (response.status === 401 && !path.startsWith('/api/auth/')) {
      window.dispatchEvent(new CustomEvent('quantpilot:unauthorized'))
    }
    const requestId = response.headers?.get?.('X-Request-ID')
    throw new ApiError(
      requestId ? `${message} · 请求 #${requestId}` : message,
      response.status,
    )
  }
  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}

export async function apiForm<T>(
  path: string,
  values: Record<string, string>,
): Promise<T> {
  const response = await fetch(path, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams(values),
  })
  if (!response.ok) {
    let message = `请求失败 (${response.status})`
    try {
      const payload = await response.json()
      message = formatApiErrorDetail(payload, message)
    } catch {
      // Keep the fallback message.
    }
    throw new ApiError(message, response.status)
  }
  return response.json() as Promise<T>
}

function readCookie(name: string) {
  const prefix = `${name}=`
  const item = document.cookie
    .split('; ')
    .find((value) => value.startsWith(prefix))
  return item ? decodeURIComponent(item.slice(prefix.length)) : ''
}

export function money(value: unknown, currency = 'USD') {
  const number = Number(value || 0)
  return new Intl.NumberFormat('zh-CN', {
    style: 'currency',
    currency,
    maximumFractionDigits: 2,
  }).format(number)
}

export function number(value: unknown, digits = 2) {
  return Number(value || 0).toLocaleString('zh-CN', {
    maximumFractionDigits: digits,
  })
}

export function formatTime(value?: string | null) {
  if (!value) return '—'
  return formatShanghaiDateTime(value)
}
