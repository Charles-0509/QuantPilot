import type { CSSProperties } from 'react'
import { Link, useInRouterContext } from 'react-router-dom'
import { Card } from './UI'

export type BrokerSetupGateProps = {
  variant?: 'card' | 'banner'
  target?: 'broker' | 'ai'
  to?: string
  onAction?: () => void
  badge?: string
  title?: string
  description?: string
  actionLabel?: string
  secondaryAction?: { label: string; to: string }
  className?: string
  style?: CSSProperties
}

const DEFAULTS = {
  broker: {
    to: '/settings#broker-credentials',
    badge: '需要券商连接',
    title: '连接券商模拟账户，解锁自动交易与实时快照',
    description:
      '完成 Alpaca Paper 或 IBKR 模拟连接后，即可获取历史行情、运行回测并启动策略引擎。',
    cardActionLabel: '配置券商连接 →',
    bannerActionLabel: '配置券商 →',
  },
  ai: {
    to: '/settings?tab=ai',
    badge: '需要配置 AI',
    title: '配置大模型服务，解锁 AI 策略助手',
    description:
      '尚未配置大模型服务。配置接口类型（OpenAI 兼容或 Anthropic）、地址、模型和 API Key 后即可生成策略草稿。',
    cardActionLabel: '配置 AI 服务 →',
    bannerActionLabel: '前往配置 AI 服务 →',
  },
} as const

export default function BrokerSetupGate({
  variant = 'card',
  target = 'broker',
  to,
  onAction,
  badge,
  title,
  description,
  actionLabel,
  secondaryAction,
  className = '',
  style,
}: BrokerSetupGateProps) {
  const inRouter = useInRouterContext()
  const preset = DEFAULTS[target]
  const href = to ?? preset.to
  const resolvedBadge = badge ?? preset.badge
  const resolvedTitle = title ?? preset.title
  const resolvedDescription = description ?? preset.description
  const resolvedActionLabel =
    actionLabel ??
    (variant === 'banner' ? preset.bannerActionLabel : preset.cardActionLabel)

  const renderPrimaryAction = (actionClassName: string) => {
    if (onAction) {
      return (
        <button type="button" className={actionClassName} onClick={onAction}>
          {resolvedActionLabel}
        </button>
      )
    }
    if (inRouter) {
      return (
        <Link to={href} className={actionClassName}>
          {resolvedActionLabel}
        </Link>
      )
    }
    return (
      <a href={href} className={actionClassName}>
        {resolvedActionLabel}
      </a>
    )
  }

  if (variant === 'banner') {
    return (
      <div
        className={`broker-setup-banner ${className}`.trim()}
        style={style}
        role="status"
      >
        <span className="broker-setup-banner-text">{resolvedDescription}</span>
        {renderPrimaryAction('broker-setup-banner-action')}
      </div>
    )
  }

  return (
    <Card
      className={`onboarding-card broker-setup-card ${className}`.trim()}
      style={style}
    >
      <div className="onboarding-head">
        {resolvedBadge && (
          <span className="onboarding-badge">{resolvedBadge}</span>
        )}
        <h2>{resolvedTitle}</h2>
        <p>{resolvedDescription}</p>
      </div>
      <div className="onboarding-actions">
        {renderPrimaryAction('button button-primary')}
        {secondaryAction &&
          (inRouter ? (
            <Link to={secondaryAction.to} className="button button-ghost">
              {secondaryAction.label}
            </Link>
          ) : (
            <a href={secondaryAction.to} className="button button-ghost">
              {secondaryAction.label}
            </a>
          ))}
      </div>
    </Card>
  )
}
