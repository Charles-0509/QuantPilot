import type { TradingModeContextValue } from './shellContext'
import ConfirmDialog from './ConfirmDialog'
import { Button } from './UI'

export function needsStrategyActivationDialog({
  isLive,
  isDirty = false,
  hasSymbolOverride = false,
}: {
  isLive: boolean
  isDirty?: boolean
  hasSymbolOverride?: boolean
}): boolean {
  return isLive || isDirty || hasSymbolOverride
}

export interface StrategyActivationDialogProps {
  open: boolean
  onClose: () => void
  strategyName: string
  savedSymbols: string[]
  tradingMode: TradingModeContextValue
  pending: boolean
  error?: string
  /** StrategyEditor unsaved draft state */
  isDirty?: boolean
  draftSymbols?: string[]
  /** Backtests symbol override list (null/undefined when not overridden) */
  overrideSymbols?: string[] | null
  /** Primary action: save+enable (dirty), sync+enable (override), or enable */
  onConfirmPrimary: () => void
  /** Secondary action: enable saved version (dirty) or keep saved symbols & enable (override) */
  onConfirmSecondary?: () => void
}

export default function StrategyActivationDialog({
  open,
  onClose,
  strategyName,
  savedSymbols,
  tradingMode,
  pending,
  error,
  isDirty = false,
  draftSymbols,
  overrideSymbols,
  onConfirmPrimary,
  onConfirmSecondary,
}: StrategyActivationDialogProps) {
  const isLive = tradingMode.isLive
  const hasOverride = Boolean(overrideSymbols && overrideSymbols.length > 0)
  const tradingLabel = tradingMode.copy.tradingLabel
  const tone = isLive ? 'danger' : 'warning'

  let title = isLive ? '确认启用实盘策略' : `确认启用${tradingLabel}`
  if (hasOverride) {
    title = isLive
      ? '确认同步覆盖标的并启用实盘交易'
      : `确认覆盖标的并启用${tradingLabel}`
  } else if (isDirty) {
    title = isLive
      ? '确认保存草稿并启用实盘策略'
      : `确认保存草稿并启用${tradingLabel}`
  }

  const savedLabel = savedSymbols.join(' · ') || '未设置'
  const overrideLabel = overrideSymbols?.join(' · ') || ''
  const draftLabel = (draftSymbols || savedSymbols).join(' · ') || '未设置'

  let description: string
  if (hasOverride) {
    description = isLive
      ? `本次回测使用的是覆盖标的（${overrideLabel}），而策略“${strategyName}”当前保存的股票池为（${savedLabel}）。启用后，当交易引擎运行且触发信号时，系统将向 ${tradingMode.accountName} 提交真实资金委托。`
      : `本次回测使用的是覆盖标的（${overrideLabel}），而策略“${strategyName}”当前保存的股票池为（${savedLabel}）。确认后将先同步股票池再启用${tradingLabel}。`
  } else if (isDirty) {
    description = isLive
      ? `策略“${strategyName}”存在未保存的编辑器修改。确认将先保存当前草稿，并向 ${tradingMode.accountName} 启用真实资金自动交易；也可选择直接启用上一次已保存的版本。`
      : `策略“${strategyName}”存在未保存的编辑器修改。确认将先保存当前草稿再启用${tradingLabel}，也可选择直接启用上一次已保存的版本。`
  } else {
    description = `启用策略“${strategyName}”后，当交易引擎运行且触发信号时，系统将向 ${tradingMode.accountName} 提交真实资金委托。`
  }

  const scopeItems: Array<{ label: string; value: string }> = []
  if (isLive) {
    scopeItems.push({
      label: '目标账户',
      value: tradingMode.accountName,
    })
  }
  if (hasOverride) {
    scopeItems.push(
      {
        label: '当前策略股票池',
        value: savedLabel,
      },
      {
        label: '回测覆盖标的',
        value: overrideLabel,
      },
    )
  } else if (isDirty) {
    scopeItems.push(
      {
        label: '当前草稿标的',
        value: `${strategyName}（${draftLabel}）`,
      },
      {
        label: '未保存提示',
        value: '编辑器中有未保存修改，直接启用将按上次已保存版本运行',
      },
    )
  } else {
    scopeItems.push({
      label: '策略与标的',
      value: `${strategyName}（${savedLabel}）`,
    })
  }

  let confirmLabel = isLive ? '确认启用实盘交易' : `确认启用${tradingLabel}`
  if (hasOverride) {
    confirmLabel = isLive
      ? '同步覆盖标的并启用实盘交易'
      : `同步覆盖标的并启用${tradingLabel}`
  } else if (isDirty) {
    confirmLabel = isLive
      ? '保存草稿并启用实盘交易'
      : `保存草稿并启用${tradingLabel}`
  }

  const secondaryButtonLabel = hasOverride
    ? `保留原股票池（${savedSymbols.join('、')}）直接启用${isLive ? '实盘交易' : ''}`
    : isDirty
      ? `直接启用上次已保存版本${isLive ? '（实盘）' : ''}`
      : null

  return (
    <ConfirmDialog
      open={open}
      onClose={onClose}
      onConfirm={onConfirmPrimary}
      tier="standard"
      tone={tone}
      title={title}
      badge={
        isLive
          ? { label: tradingMode.accountName, tone: 'danger' }
          : undefined
      }
      description={description}
      scopeItems={scopeItems}
      details={
        secondaryButtonLabel && onConfirmSecondary ? (
          <div style={{ marginTop: 12 }}>
            <Button
              type="button"
              variant="ghost"
              disabled={pending}
              onClick={onConfirmSecondary}
            >
              {secondaryButtonLabel}
            </Button>
          </div>
        ) : undefined
      }
      confirmLabel={confirmLabel}
      pendingLabel="正在启用..."
      pending={pending}
      error={error}
    />
  )
}
