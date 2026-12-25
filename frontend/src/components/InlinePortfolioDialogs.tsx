import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { api, money, number } from '../api'
import { orderTypeLabel } from '../labels'
import type { PortfolioOrder, PortfolioPosition, Strategy } from '../types'
import ConfirmDialog, { type ConfirmDialogScopeItem } from './ConfirmDialog'
import { useToast } from './toastContext'

const STOP_TYPES = new Set(['stop', 'stp', 'stop_limit', 'trailing_stop'])

function isProtectiveOrder(order: PortfolioOrder): boolean {
  return Boolean(order.parent_order_id || order.purpose === 'protective')
}

function orderPriceSummary(order: PortfolioOrder): string {
  if (order.limit_price) return `限价 ${money(order.limit_price)}`
  if (order.stop_price) return `止损 ${money(order.stop_price)}`
  return '市价'
}

function positionOwnershipSummary(position: PortfolioPosition): string {
  const parts = position.owners.map(
    (owner) => `${owner.strategy_name} ${number(owner.qty, 4)}`,
  )
  if (position.cash_management_qty) {
    parts.push(`现金管理 ${number(position.cash_management_qty, 4)}`)
  }
  if (position.unattributed_qty > 0) {
    parts.push(`手动/未归属 ${number(position.unattributed_qty, 4)}`)
  }
  return parts.join('；') || '手动/未归属'
}

function useInvalidatePortfolioQueries() {
  const client = useQueryClient()
  return () => {
    client.invalidateQueries({ queryKey: ['portfolio'] })
    client.invalidateQueries({ queryKey: ['dashboard'] })
    client.invalidateQueries({ queryKey: ['engine'] })
    client.invalidateQueries({ queryKey: ['risk-actions'] })
  }
}

export function CancelOrderDialog({
  order,
  controlContext,
  onClose,
}: {
  order: PortfolioOrder | null
  controlContext?: string
  onClose: () => void
}) {
  const invalidate = useInvalidatePortfolioQueries()
  const toast = useToast()
  const [error, setError] = useState('')

  const mutation = useMutation({
    mutationFn: (target: PortfolioOrder) => {
      if (!controlContext) {
        return Promise.reject(new Error('账户控制上下文不可用，请刷新后重试'))
      }
      return api<unknown>(
        `/api/orders/${encodeURIComponent(target.id)}/cancel`,
        {
          method: 'POST',
          body: JSON.stringify({
            reason: `用户手动撤销 ${target.symbol} 订单`,
            control_context: controlContext,
          }),
        },
      )
    },
    onSuccess: (_data, target) => {
      setError('')
      invalidate()
      toast.success(`已提交撤单请求：${target.symbol}`)
      onClose()
    },
    onError: (err) => {
      const msg = (err as Error).message || '撤单请求失败，请稍后重试'
      setError(msg)
      toast.error(msg)
    },
  })

  if (!order) return null

  const protective = isProtectiveOrder(order)
  const normalizedType = (order.type || '').trim().toLowerCase()
  const isStop = STOP_TYPES.has(normalizedType)
  const scopeItems: ConfirmDialogScopeItem[] = [
    { label: '标的', value: order.symbol },
    { label: '方向', value: order.side === 'buy' ? '买入' : '卖出' },
    {
      label: '类型',
      value: protective
        ? `${orderTypeLabel(order.type)} · 保护单`
        : orderTypeLabel(order.type),
    },
    { label: '数量', value: `${order.qty ?? '—'}` },
    { label: '价格', value: orderPriceSummary(order) },
  ]

  return (
    <ConfirmDialog
      open={Boolean(order)}
      onClose={() => {
        if (!mutation.isPending) {
          setError('')
          onClose()
        }
      }}
      onConfirm={() => {
        setError('')
        mutation.mutate(order)
      }}
      tier="standard"
      tone="danger"
      title={`确认撤销订单 · ${order.symbol}`}
      badge={protective ? { label: '保护单', tone: 'warning' } : undefined}
      warningBanner={
        protective
          ? isStop
            ? `该订单为持仓保护止损单，撤销后 ${order.symbol} 持仓将失去自动止损保护。`
            : `该订单为持仓保护单，撤销后 ${order.symbol} 持仓将失去自动止损/止盈保护。`
          : undefined
      }
      description={
        protective
          ? undefined
          : `确认撤销 ${order.symbol} 的该笔开放订单？仅撤销该笔订单，不影响其他订单与持仓保护。`
      }
      scopeItems={scopeItems}
      confirmLabel="确认撤单"
      pendingLabel="正在撤单..."
      pending={mutation.isPending}
      error={error || null}
    />
  )
}

export function ClosePositionDialog({
  position,
  controlContext,
  onClose,
}: {
  position: PortfolioPosition | null
  controlContext?: string
  onClose: () => void
}) {
  const invalidate = useInvalidatePortfolioQueries()
  const toast = useToast()
  const [error, setError] = useState('')

  const mutation = useMutation({
    mutationFn: (target: PortfolioPosition) => {
      if (!controlContext) {
        return Promise.reject(new Error('账户控制上下文不可用，请刷新后重试'))
      }
      return api<unknown>(
        `/api/positions/${encodeURIComponent(target.symbol)}/close`,
        {
          method: 'POST',
          body: JSON.stringify({
            reason: `用户手动平仓 ${target.symbol}`,
            control_context: controlContext,
          }),
        },
      )
    },
    onSuccess: (_data, target) => {
      setError('')
      invalidate()
      toast.success(`已提交平仓请求：${target.symbol}`)
      onClose()
    },
    onError: (err) => {
      const msg = (err as Error).message || '平仓请求失败，请稍后重试'
      setError(msg)
      toast.error(msg)
    },
  })

  if (!position) return null

  const plDisplay =
    position.unrealized_pl == null
      ? '—'
      : `${money(position.unrealized_pl)}${position.unrealized_plpc != null ? ` (${position.unrealized_plpc.toFixed(2)}%)` : ''}`
  const scopeItems: ConfirmDialogScopeItem[] = [
    { label: '标的', value: position.symbol },
    {
      label: '数量',
      value: `${number(position.qty, 4)}${position.instrument === 'option' ? ' 张' : ' 股'}`,
    },
    { label: '市值', value: money(position.market_value) },
    { label: '未实现盈亏', value: plDisplay },
    { label: '策略归属', value: positionOwnershipSummary(position) },
  ]

  return (
    <ConfirmDialog
      open={Boolean(position)}
      onClose={() => {
        if (!mutation.isPending) {
          setError('')
          onClose()
        }
      }}
      onConfirm={() => {
        setError('')
        mutation.mutate(position)
      }}
      tier="standard"
      tone="danger"
      title={`确认平仓 · ${position.symbol}`}
      description={`将以市价平掉 ${position.symbol} 全部持仓，并仅撤销该标的的开放订单；其他标的持仓与保护单不受影响。`}
      scopeItems={scopeItems}
      confirmLabel="确认平仓"
      pendingLabel="正在平仓..."
      pending={mutation.isPending}
      error={error || null}
    />
  )
}

export function CancelStrategyEntriesDialog({
  strategy,
  controlContext,
  onClose,
}: {
  controlContext?: string
  strategy: Strategy | null
  onClose: () => void
}) {
  const invalidate = useInvalidatePortfolioQueries()
  const toast = useToast()
  const [error, setError] = useState('')

  const mutation = useMutation({
    mutationFn: (target: Strategy) =>
      api<unknown>(
        `/api/strategies/${encodeURIComponent(target.id)}/cancel-entries`,
        {
          method: 'POST',
          body: JSON.stringify({ control_context: controlContext }),
        },
      ),
    onSuccess: (_data, target) => {
      setError('')
      invalidate()
      toast.success(`已提交策略「${target.name}」未成交入场单撤单请求`)
      onClose()
    },
    onError: (err) => {
      const msg = (err as Error).message || '撤销策略入场单失败，请稍后重试'
      setError(msg)
      toast.error(msg)
    },
  })

  if (!strategy) return null

  const scopeItems: ConfirmDialogScopeItem[] = [
    { label: '策略名称', value: strategy.name },
    { label: '标的池', value: strategy.definition.symbols.join(' · ') },
    { label: '影响范围', value: '仅该策略未成交入场单（保留保护单）' },
  ]

  return (
    <ConfirmDialog
      open={Boolean(strategy)}
      onClose={() => {
        if (!mutation.isPending) {
          setError('')
          onClose()
        }
      }}
      onConfirm={() => {
        setError('')
        mutation.mutate(strategy)
      }}
      tier="standard"
      tone="warning"
      title={`确认撤销策略入场单 · ${strategy.name}`}
      description={`仅撤销策略「${strategy.name}」尚未成交的入场单；已有持仓的止损/止盈保护单及其他策略订单均保持有效。`}
      scopeItems={scopeItems}
      confirmLabel="确认撤销入场单"
      pendingLabel="正在撤销..."
      pending={mutation.isPending}
      error={error || null}
    />
  )
}
