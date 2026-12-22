import type { SeriesMarker, Time, UTCTimestamp } from 'lightweight-charts'
import type { BacktestDecision } from '../types'
import { formatTime, money } from '../api'
import { parseUtcDate } from '../time'
import type { Bar } from './market/indicators'

export type TradeFocus = {
  kind: 'trade'
  id: string
  symbol: string
  entryTime: string
  exitTime: string
  entryPrice: number
  exitPrice: number
  side?: string
  pnl?: number
  reason?: string
}

export type DecisionFocus = {
  kind: 'decision'
  id: string
  symbol: string
  signalTime: string
  fillTime?: string
  signalPrice?: number
  fillPrice?: number
  action: BacktestDecision['action']
  status: BacktestDecision['status']
  reason?: string
}

export type ChartFocus = TradeFocus | DecisionFocus

export type NormalizedBar = Bar & {
  unix: UTCTimestamp
  timeframe?: string
  symbol?: string
}

const ACTION_LABELS: Record<string, string> = {
  buy: '买入',
  sell: '卖出',
  short: '开空',
  cover: '平空',
}

const DECISION_STATUS_LABELS: Record<string, string> = {
  filled: '已成交',
  rejected: '风控拒绝',
  expired: '限价单到期',
  cancelled: '已撤销',
  unfilled: '未执行',
  pending: '等待执行',
}

const OCC_OPTION_RE = /^[A-Z]{1,6}\d{6}[CP]\d{8}$/

export function isOptionSymbol(symbol: string): boolean {
  return OCC_OPTION_RE.test(symbol.trim().toUpperCase())
}

export function toUnixSeconds(
  value: string | number | Date | undefined | null,
): number | null {
  if (value == null || value === '') return null
  const ms = parseUtcDate(value).getTime()
  if (Number.isNaN(ms)) return null
  return Math.floor(ms / 1000)
}

/** Sort bars ascending by timestamp and deduplicate identical unix timestamps (keep last). */
export function normalizeBars(bars: Bar[]): NormalizedBar[] {
  const byTime = new Map<number, NormalizedBar>()
  for (const bar of bars) {
    const unix = toUnixSeconds(bar.timestamp)
    if (unix == null) continue
    byTime.set(unix, { ...bar, unix: unix as UTCTimestamp })
  }
  return Array.from(byTime.values()).sort((a, b) => a.unix - b.unix)
}

/** Binary search for exact match or closest bar index in a sorted array of unix timestamps. */
export function findNearestBarIndex(
  barTimes: number[],
  targetSeconds: number,
): number {
  if (!barTimes.length) return -1
  let lo = 0
  let hi = barTimes.length - 1
  while (lo <= hi) {
    const mid = (lo + hi) >> 1
    const value = barTimes[mid]
    if (value === targetSeconds) return mid
    if (value < targetSeconds) lo = mid + 1
    else hi = mid - 1
  }
  if (lo <= 0) return 0
  if (lo >= barTimes.length) return barTimes.length - 1
  return Math.abs(barTimes[lo] - targetSeconds) <
    Math.abs(barTimes[lo - 1] - targetSeconds)
    ? lo
    : lo - 1
}

function formatPriceShort(value: unknown): string {
  const num = Number(value)
  if (!Number.isFinite(num)) return ''
  return num.toFixed(2)
}

function exitMarkerStyle(side: string, reason: string) {
  const isShort = side === 'short'
  const position: 'aboveBar' | 'belowBar' = isShort ? 'belowBar' : 'aboveBar'
  const shape: 'arrowUp' | 'arrowDown' = isShort ? 'arrowUp' : 'arrowDown'

  if (reason.includes('止盈')) {
    return { position, shape, color: '#00e5ff', label: '止盈' }
  }
  if (reason.includes('止损')) {
    return { position, shape, color: '#f43f5e', label: reason }
  }
  if (isShort) {
    return { position, shape, color: '#38bdf8', label: '平空' }
  }
  return { position, shape, color: '#fb7185', label: reason || '卖出' }
}

export function buildChartMarkers(
  bars: NormalizedBar[],
  trades: Array<Record<string, string | number>>,
  decisions: BacktestDecision[] | null | undefined,
  symbol: string,
  showSignalMarkers: boolean,
): SeriesMarker<Time>[] {
  if (!bars.length || !symbol) return []
  const targetSymbol = symbol.trim().toUpperCase()
  const barTimes = bars.map((bar) => Number(bar.unix))
  const items: Array<{
    time: UTCTimestamp
    order: number
    marker: SeriesMarker<Time>
  }> = []

  for (const trade of trades) {
    if (
      String(trade.symbol || '')
        .trim()
        .toUpperCase() !== targetSymbol
    )
      continue
    const side = String(trade.side || 'long')
    const isShort = side === 'short'

    const entrySec = toUnixSeconds(trade.entry_time)
    if (entrySec != null) {
      const idx = findNearestBarIndex(barTimes, entrySec)
      if (idx >= 0) {
        const time = bars[idx].unix
        const priceText = formatPriceShort(trade.entry_price)
        items.push({
          time,
          order: 0,
          marker: {
            time,
            position: isShort ? 'aboveBar' : 'belowBar',
            shape: isShort ? 'arrowDown' : 'arrowUp',
            color: isShort ? '#f59e0b' : '#10b981',
            text: `${isShort ? '开空' : '买入'}${priceText ? ` ${priceText}` : ''}`,
          },
        })
      }
    }

    const exitSec = toUnixSeconds(trade.exit_time)
    if (exitSec != null) {
      const idx = findNearestBarIndex(barTimes, exitSec)
      if (idx >= 0) {
        const time = bars[idx].unix
        const reason = String(trade.reason || '')
        const style = exitMarkerStyle(side, reason)
        const priceText = formatPriceShort(trade.exit_price)
        items.push({
          time,
          order: 1,
          marker: {
            time,
            position: style.position,
            shape: style.shape,
            color: style.color,
            text: `${style.label}${priceText ? ` ${priceText}` : ''}`,
          },
        })
      }
    }
  }

  if (showSignalMarkers && decisions?.length) {
    for (const decision of decisions) {
      if (decision.symbol.trim().toUpperCase() !== targetSymbol) continue
      if (decision.status === 'filled') continue
      const sec = toUnixSeconds(decision.signal_time)
      if (sec == null) continue
      const idx = findNearestBarIndex(barTimes, sec)
      if (idx < 0) continue
      const time = bars[idx].unix
      const isRejected = decision.status === 'rejected'
      const position: 'aboveBar' | 'belowBar' =
        decision.action === 'sell' || decision.action === 'short'
          ? 'aboveBar'
          : 'belowBar'
      items.push({
        time,
        order: 2,
        marker: {
          time,
          position,
          shape: 'circle',
          color: isRejected ? '#f43f5e' : '#f59e0b',
          text: isRejected
            ? '风控拒绝'
            : DECISION_STATUS_LABELS[decision.status] || '未成交',
        },
      })
    }
  }

  items.sort((a, b) =>
    a.time === b.time ? a.order - b.order : Number(a.time) - Number(b.time),
  )
  return items.map((item) => item.marker)
}

export function computeFocusRange(
  barTimes: number[],
  focus: ChartFocus,
): { from: number; to: number } | null {
  if (!barTimes.length) return null

  if (focus.kind === 'trade') {
    const entrySec = toUnixSeconds(focus.entryTime)
    const exitSec = toUnixSeconds(focus.exitTime)
    const startIdx =
      entrySec != null ? findNearestBarIndex(barTimes, entrySec) : -1
    const endIdx =
      exitSec != null ? findNearestBarIndex(barTimes, exitSec) : startIdx
    if (startIdx < 0 && endIdx < 0) return null
    const lo = Math.min(
      startIdx >= 0 ? startIdx : endIdx,
      endIdx >= 0 ? endIdx : startIdx,
    )
    const hi = Math.max(
      startIdx >= 0 ? startIdx : endIdx,
      endIdx >= 0 ? endIdx : startIdx,
    )
    const span = Math.max(1, hi - lo)
    const pad = Math.max(10, Math.ceil(span * 0.45))
    return {
      from: Math.max(0, lo - pad),
      to: Math.min(barTimes.length - 1, hi + pad) + 2,
    }
  }

  const targetSec =
    toUnixSeconds(focus.fillTime || focus.signalTime) ??
    toUnixSeconds(focus.signalTime)
  if (targetSec == null) return null
  const centerIdx = findNearestBarIndex(barTimes, targetSec)
  if (centerIdx < 0) return null
  const pad = 16
  return {
    from: Math.max(0, centerIdx - pad),
    to: Math.min(barTimes.length - 1, centerIdx + pad) + 2,
  }
}

export function formatFocusSummary(focus: ChartFocus): string {
  if (focus.kind === 'trade') {
    const entryAction = focus.side === 'short' ? '开空' : '买入'
    const exitLabel = focus.reason || (focus.side === 'short' ? '平空' : '卖出')
    const pnlPart =
      focus.pnl != null && Number.isFinite(focus.pnl)
        ? ` (${focus.pnl >= 0 ? '+' : ''}${money(focus.pnl)})`
        : ''
    return `已定位: ${focus.symbol} ${entryAction} ${money(focus.entryPrice)} → ${exitLabel} ${money(focus.exitPrice)}${pnlPart}`
  }

  const actionLabel = ACTION_LABELS[focus.action] || focus.action
  const statusLabel = DECISION_STATUS_LABELS[focus.status] || focus.status
  const price = focus.fillPrice ?? focus.signalPrice
  const pricePart =
    price != null && Number.isFinite(price) ? ` ${money(price)}` : ''
  return `已定位: ${focus.symbol} ${actionLabel}${pricePart} · ${statusLabel} (${formatTime(focus.fillTime || focus.signalTime)})`
}
