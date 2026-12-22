import { forwardRef, type ButtonHTMLAttributes, type HTMLAttributes, type PropsWithChildren, type ReactNode } from 'react'
import { AlertTriangle, LoaderCircle, RefreshCw, TrendingDown, TrendingUp } from 'lucide-react'
import { Link, useInRouterContext } from 'react-router-dom'
import { formatErrorMessage } from '../errors'

export function Card({ children, className = '', ...props }: PropsWithChildren<HTMLAttributes<HTMLElement>>) {
  return <section className={`glass-card ${className}`} {...props}>{children}</section>
}

export function PageHeader({
  eyebrow,
  title,
  description,
  actions,
}: {
  eyebrow?: string
  title: string
  description?: string
  actions?: ReactNode
}) {
  return (
    <header className="page-header">
      <div>
        {eyebrow && <p className="eyebrow">{eyebrow}</p>}
        <h1>{title}</h1>
        {description && <p className="page-description">{description}</p>}
      </div>
      {actions && <div className="page-actions">{actions}</div>}
    </header>
  )
}

export function Badge({
  children,
  tone = 'neutral',
}: PropsWithChildren<{ tone?: 'success' | 'warning' | 'danger' | 'info' | 'neutral' }>) {
  return <span className={`badge badge-${tone}`}>{children}</span>
}

export const Button = forwardRef<
  HTMLButtonElement,
  PropsWithChildren<
    ButtonHTMLAttributes<HTMLButtonElement> & { variant?: 'primary' | 'secondary' | 'danger' | 'ghost' }
  >
>(function Button({ children, variant = 'primary', className = '', ...props }, ref) {
  return (
    <button ref={ref} className={`button button-${variant} ${className}`} {...props}>
      {children}
    </button>
  )
})

export function StatCard({
  label,
  value,
  detail,
  trend,
  icon,
}: {
  label: string
  value: string
  detail?: string
  trend?: number
  icon?: ReactNode
}) {
  return (
    <Card className="stat-card">
      <div className="stat-topline">
        <span>{label}</span>
        <span className="stat-icon">{icon}</span>
      </div>
      <div className="stat-value">{value}</div>
      <div className="stat-detail">
        {trend !== undefined && (
          <span className={trend >= 0 ? 'positive' : 'negative'}>
            {trend >= 0 ? <TrendingUp size={14} /> : <TrendingDown size={14} />}
            {Math.abs(trend).toFixed(2)}%
          </span>
        )}
        {detail && <span>{detail}</span>}
      </div>
    </Card>
  )
}

export function Loading({ label = '正在读取数据' }: { label?: string }) {
  return (
    <div className="loading-state">
      <LoaderCircle className="spin" size={22} /> {label}
    </div>
  )
}

export interface ErrorPanelAction {
  label: string
  to?: string
  onClick?: () => void
}

export function ErrorPanel({
  message,
  error,
  title = '暂时无法完成请求',
  onRetry,
  retryLabel = '重试',
  retrying = false,
  secondaryAction,
  layout,
}: {
  message?: string
  error?: unknown
  title?: string
  onRetry?: () => void
  retryLabel?: string
  retrying?: boolean
  secondaryAction?: ErrorPanelAction
  layout?: 'inline' | 'centered'
}) {
  const inRouter = useInRouterContext()
  const formatted = formatErrorMessage(error !== undefined ? error : message)
  const centered = layout === 'centered' || (layout !== 'inline' && Boolean(onRetry || secondaryAction))

  const secondaryNode = secondaryAction ? (
    secondaryAction.to ? (
      inRouter ? (
        <Link to={secondaryAction.to} onClick={secondaryAction.onClick}>
          <Button type="button" variant="ghost">{secondaryAction.label}</Button>
        </Link>
      ) : (
        <a href={secondaryAction.to} onClick={secondaryAction.onClick}>
          <Button type="button" variant="ghost">{secondaryAction.label}</Button>
        </a>
      )
    ) : (
      <Button type="button" variant="ghost" onClick={secondaryAction.onClick}>{secondaryAction.label}</Button>
    )
  ) : null

  if (centered) {
    return (
      <Card className="error-panel-centered" role="alert">
        <div className="error-panel-icon" aria-hidden="true">
          <AlertTriangle size={20} />
        </div>
        <h3 className="error-panel-title">{title}</h3>
        <p className="error-panel-message">{formatted}</p>
        {(onRetry || secondaryNode) && (
          <div className="error-panel-actions">
            {onRetry && (
              <Button
                type="button"
                variant="ghost"
                className="button-retry"
                onClick={onRetry}
                disabled={retrying}
              >
                <RefreshCw size={14} className={retrying ? 'spin' : undefined} />
                {retrying ? '正在重试...' : retryLabel}
              </Button>
            )}
            {secondaryNode}
          </div>
        )}
      </Card>
    )
  }

  return (
    <Card className="error-panel" role="alert">
      <AlertTriangle size={20} />
      <div>
        <strong>{title}</strong>
        <p>{formatted}</p>
      </div>
    </Card>
  )
}

export function Empty({ title, detail }: { title: string; detail?: string }) {
  return (
    <div className="empty-state">
      <div className="empty-orb" />
      <strong>{title}</strong>
      {detail && <p>{detail}</p>}
    </div>
  )
}

export function Field({
  label,
  hint,
  children,
}: PropsWithChildren<{ label: string; hint?: string }>) {
  return (
    <label className="field">
      <span className="field-label">{label}</span>
      {children}
      {hint && <span className="field-hint">{hint}</span>}
    </label>
  )
}

export type CalloutVariant = 'info' | 'success' | 'warning' | 'danger'

export function Callout({
  variant = 'info',
  className = '',
  children,
  ...props
}: PropsWithChildren<HTMLAttributes<HTMLDivElement> & { variant?: CalloutVariant }>) {
  return (
    <div className={`${variant}-callout ${className}`.trim()} {...props}>
      {children}
    </div>
  )
}

export function ToggleSwitch({
  label,
  hint,
  checked,
  disabled = false,
  onChange,
  className = '',
}: {
  label: string
  hint?: string
  checked: boolean
  disabled?: boolean
  onChange: (checked: boolean) => void
  className?: string
}) {
  return (
    <div className={`toggle-row ${className}`.trim()}>
      <div>
        <strong>{label}</strong>
        {hint && <p className="field-hint">{hint}</p>}
      </div>
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        aria-label={label}
        disabled={disabled}
        className={`toggle ${checked ? 'on' : ''}`}
        onClick={() => onChange(!checked)}
      >
        <span />
      </button>
    </div>
  )
}
