import type {
  Condition,
  ConditionGroup,
  OptionConfig,
  PriceGuard,
  RuleDefinition,
} from '../types'
import { TRADE_KIND_LABEL, tradeKind } from './instrumentHelpers'
import { formatConditionLabel } from './ruleBuilderHelpers'

export type DraftDiffItem = {
  field: string
  label: string
  before: string
  after: string
}

const TIMEFRAME_LABELS: Record<string, string> = {
  '5Min': '5分钟',
  '15Min': '15分钟',
  '30Min': '30分钟',
  '1Hour': '1小时',
  '1Day': '日线',
}

const OPTION_STRIKE_LABELS: Record<OptionConfig['strike_mode'], string> = {
  atm: '平值 ATM',
  otm_pct: '虚值 OTM',
  itm_pct: '实值 ITM',
}

const ALLOCATION_LABELS: Record<string, string> = {
  list_order: '按股票池顺序',
  score: '按近期涨幅排序',
  budget_split: '平分可用资金',
}

function formatTimeframe(timeframe?: string | null): string {
  if (!timeframe) return '—'
  return TIMEFRAME_LABELS[timeframe] || timeframe
}

function formatSymbols(symbols?: string[] | null): string {
  if (!symbols || symbols.length === 0) return '未设置'
  return symbols.join(', ')
}

function formatInstrumentAndDirection(
  def?: Partial<RuleDefinition> | null,
): string {
  if (!def) return '—'
  const kind = tradeKind(def as RuleDefinition)
  const base = TRADE_KIND_LABEL[kind]
  if (kind !== 'option' || !def.option) return base
  const right = def.option.right === 'put' ? '看跌 Put' : '看涨 Call'
  const strike =
    def.option.strike_mode === 'atm'
      ? OPTION_STRIKE_LABELS.atm
      : `${OPTION_STRIKE_LABELS[def.option.strike_mode]} ${def.option.strike_offset_pct}%`
  return `${base}（${right}，${def.option.min_dte}-${def.option.max_dte} DTE，${strike}）`
}

function formatConditionNode(node: Condition | ConditionGroup): string {
  if (node.type === 'condition') {
    const label = node.label?.trim()
    return label || formatConditionLabel(node)
  }
  return formatConditionGroup(node, true)
}

export function formatConditionGroup(
  group?: ConditionGroup | null,
  nested = false,
): string {
  if (!group || !Array.isArray(group.children) || group.children.length === 0) {
    return '无'
  }
  const joiner = group.op === 'OR' ? ' 或 ' : ' 且 '
  const inner = group.children
    .map((child) => formatConditionNode(child))
    .join(joiner)
  if (group.negate) {
    return `非(${inner})`
  }
  if (nested && group.children.length > 1) {
    return `(${inner})`
  }
  return inner
}

function formatPosition(def?: Partial<RuleDefinition> | null): string {
  if (!def?.position) return '—'
  const { mode, value, allow_pyramiding, max_additions, allocation } =
    def.position
  const kind = tradeKind(def as RuleDefinition)
  let main: string
  if (mode === 'percent_equity') {
    main = `账户净值 ${value}%`
  } else if (mode === 'fixed_notional') {
    main = `固定金额 ${value} USD`
  } else if (mode === 'fixed_qty') {
    main = `固定${kind === 'option' ? '张数' : '股数'} ${value} ${kind === 'option' ? '张' : '股'}`
  } else if (mode === 'risk_based') {
    main = `按止损风险 ${value}%`
  } else {
    main = `${mode} ${value}`
  }
  const extras: string[] = []
  if (allow_pyramiding) {
    extras.push(`允许加仓(最多${max_additions}次)`)
  }
  if (
    allocation &&
    allocation !== 'list_order' &&
    ALLOCATION_LABELS[allocation]
  ) {
    extras.push(ALLOCATION_LABELS[allocation])
  }
  return extras.length > 0 ? `${main} · ${extras.join('，')}` : main
}

function formatGuard(guard: PriceGuard): string {
  if (guard.mode === 'atr') {
    return `${guard.value}×ATR(${guard.atr_period})`
  }
  return `${guard.value}%`
}

function formatProtection(def?: Partial<RuleDefinition> | null): string {
  if (!def) return '—'
  if (def.instrument === 'option' && def.option) {
    const parts: string[] = []
    if (def.option.stop_loss_pct != null) {
      parts.push(`止损 ${def.option.stop_loss_pct}%`)
    }
    if (def.option.take_profit_pct != null) {
      parts.push(`止盈 ${def.option.take_profit_pct}%`)
    }
    if (def.option.close_dte != null) {
      parts.push(`到期前 ${def.option.close_dte} 天平仓`)
    }
    return parts.length > 0 ? parts.join(' / ') : '无'
  }
  const order = def.order
  if (!order) return '—'
  if (order.trailing_stop) {
    const unit = order.trailing_stop.mode === 'price' ? ' USD' : '%'
    return `移动止损 ${order.trailing_stop.value}${unit}`
  }
  const parts: string[] = []
  if (order.stop_loss) {
    parts.push(`止损 ${formatGuard(order.stop_loss)}`)
  }
  if (order.take_profit) {
    parts.push(`止盈 ${formatGuard(order.take_profit)}`)
  }
  return parts.length > 0 ? parts.join(' / ') : '无'
}

export function computeStrategyDraftDiff(
  current: RuleDefinition | null,
  draft: Partial<RuleDefinition>,
): DraftDiffItem[] {
  const rows: Array<{
    field: string
    label: string
    before: string
    after: string
    presentInDraft: boolean
  }> = [
    {
      field: 'name',
      label: '策略名称',
      before: current ? current.name || '未命名' : '—',
      after: draft.name || '未命名',
      presentInDraft: draft.name !== undefined,
    },
    {
      field: 'symbols',
      label: '股票池',
      before: current ? formatSymbols(current.symbols) : '—',
      after: formatSymbols(draft.symbols),
      presentInDraft: draft.symbols !== undefined,
    },
    {
      field: 'timeframe',
      label: 'K线周期',
      before: current ? formatTimeframe(current.timeframe) : '—',
      after: formatTimeframe(draft.timeframe),
      presentInDraft: draft.timeframe !== undefined,
    },
    {
      field: 'instrument',
      label: '品种与方向',
      before: current ? formatInstrumentAndDirection(current) : '—',
      after: formatInstrumentAndDirection(draft),
      presentInDraft:
        draft.instrument !== undefined ||
        draft.direction !== undefined ||
        draft.option !== undefined,
    },
    {
      field: 'entry',
      label: '入场条件',
      before: current ? formatConditionGroup(current.entry) : '—',
      after: formatConditionGroup(draft.entry),
      presentInDraft: draft.entry !== undefined,
    },
    {
      field: 'exit',
      label: '离场条件',
      before: current ? formatConditionGroup(current.exit) : '—',
      after: formatConditionGroup(draft.exit),
      presentInDraft: draft.exit !== undefined,
    },
    {
      field: 'position',
      label: '仓位管理',
      before: current ? formatPosition(current) : '—',
      after: formatPosition(draft),
      presentInDraft: draft.position !== undefined,
    },
    {
      field: 'protection',
      label: '止损/止盈',
      before: current ? formatProtection(current) : '—',
      after: formatProtection(draft),
      presentInDraft:
        draft.order !== undefined ||
        (draft.instrument === 'option' && draft.option !== undefined),
    },
  ]

  return rows
    .filter((row) => row.presentInDraft && row.before !== row.after)
    .map(({ field, label, before, after }) => ({ field, label, before, after }))
}

const ROUTINE_ADVISORY_PREFIX = '这是草稿'

export function splitDraftWarnings(warnings: string[] = []): {
  riskWarnings: string[]
  advisoryNotes: string[]
} {
  const riskWarnings: string[] = []
  const advisoryNotes: string[] = []
  for (const item of warnings) {
    if (item.trim().startsWith(ROUTINE_ADVISORY_PREFIX)) {
      advisoryNotes.push(item)
    } else if (item.trim()) {
      riskWarnings.push(item)
    }
  }
  return { riskWarnings, advisoryNotes }
}
