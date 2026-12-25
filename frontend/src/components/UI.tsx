import {
  type ButtonHTMLAttributes,
  type HTMLAttributes,
  type PropsWithChildren,
  type ReactNode,
  type Ref,
} from 'react'
import {
  AlertTriangle,
  LoaderCircle,
  RefreshCw,
  TrendingDown,
  TrendingUp,
} from 'lucide-react'
import { Link, useInRouterContext } from 'react-router-dom'
import { formatErrorMessage } from '../errors'
import { useUrlTab } from './urlTab'
import { getTabElementId, getTabPanelElementId, useTablist } from './useTablist'

export type SubTabItem<T extends string = string> = {
  id: T
  label: string
  badge?: ReactNode
  hidden?: boolean
}

export function SubTabs<T extends string>({
  tabs,
  value,
  onChange,
  defaultTab,
  paramName = 'tab',
  ariaLabel,
  idPrefix,
  variant = 'primary',
  right,
  children,
}: {
  tabs: ReadonlyArray<SubTabItem<T>>
  value?: T
  onChange?: (id: T) => void
  defaultTab?: T
  paramName?: string
  ariaLabel?: string
  idPrefix?: string
  variant?: 'primary' | 'inner'
  right?: ReactNode
  children?: ReactNode
}) {
  const visibleTabs = tabs.filter((tab) => !tab.hidden)
  const validIds = visibleTabs.map((tab) => tab.id)
  const fallbackTab =
    defaultTab && validIds.includes(defaultTab)
      ? defaultTab
      : (validIds[0] as T)
  const isControlled = value !== undefined && onChange !== undefined

  if (isControlled) {
    return (
      <SubTabsView
        tabs={visibleTabs}
        activeTab={value}
        onSelect={onChange}
        ariaLabel={ariaLabel}
        idPrefix={idPrefix}
        variant={variant}
        right={right}
      >
        {children}
      </SubTabsView>
    )
  }

  return (
    <UrlSyncedSubTabs
      tabs={visibleTabs}
      validIds={validIds}
      defaultTab={fallbackTab}
      paramName={paramName}
      ariaLabel={ariaLabel}
      idPrefix={idPrefix}
      variant={variant}
      right={right}
    >
      {children}
    </UrlSyncedSubTabs>
  )
}

function UrlSyncedSubTabs<T extends string>({
  tabs,
  validIds,
  defaultTab,
  paramName,
  ariaLabel,
  idPrefix,
  variant,
  right,
  children,
}: {
  tabs: ReadonlyArray<SubTabItem<T>>
  validIds: readonly T[]
  defaultTab: T
  paramName: string
  ariaLabel?: string
  idPrefix?: string
  variant: 'primary' | 'inner'
  right?: ReactNode
  children?: ReactNode
}) {
  const [activeTab, setActiveTab] = useUrlTab(validIds, defaultTab, paramName)
  return (
    <SubTabsView
      tabs={tabs}
      activeTab={activeTab}
      onSelect={setActiveTab}
      ariaLabel={ariaLabel}
      idPrefix={idPrefix}
      variant={variant}
      right={right}
    >
      {children}
    </SubTabsView>
  )
}

function SubTabsView<T extends string>({
  tabs,
  activeTab,
  onSelect,
  ariaLabel,
  idPrefix,
  variant,
  right,
  children,
}: {
  tabs: ReadonlyArray<SubTabItem<T>>
  activeTab: T
  onSelect: (id: T) => void
  ariaLabel?: string
  idPrefix?: string
  variant: 'primary' | 'inner'
  right?: ReactNode
  children?: ReactNode
}) {
  const tabIds = tabs.map((tab) => tab.id)
  const { getTabProps, getPanelProps } = useTablist({
    ids: tabIds,
    activeId: activeTab,
    onSelect,
    idPrefix,
  })

  return (
    <>
      <div className={`sub-tabs-bar sub-tabs-${variant}`}>
        <div className="sub-tabs" role="tablist" aria-label={ariaLabel}>
          {tabs.map((tab) => {
            const active = tab.id === activeTab
            return (
              <button
                key={tab.id}
                type="button"
                className={`sub-tab ${active ? 'active' : ''}`}
                {...getTabProps(tab.id)}
              >
                <span>{tab.label}</span>
                {tab.badge}
              </button>
            )
          })}
        </div>
        {right && <div className="sub-tabs-right">{right}</div>}
      </div>
      {children !== undefined && (
        <div {...getPanelProps(activeTab)}>{children}</div>
      )}
    </>
  )
}

export function SubTabPanel({
  idPrefix,
  tabId,
  className,
  children,
  ...props
}: PropsWithChildren<
  HTMLAttributes<HTMLDivElement> & {
    idPrefix: string
    tabId: string
  }
>) {
  return (
    <div
      id={getTabPanelElementId(idPrefix, tabId)}
      role="tabpanel"
      aria-labelledby={getTabElementId(idPrefix, tabId)}
      className={className}
      {...props}
    >
      {children}
    </div>
  )
}

export function Card({
  children,
  className = '',
  ...props
}: PropsWithChildren<HTMLAttributes<HTMLElement>>) {
  return (
    <section className={`glass-card ${className}`} {...props}>
      {children}
    </section>
  )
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
}: PropsWithChildren<{
  tone?: 'success' | 'warning' | 'danger' | 'info' | 'neutral'
}>) {
  return <span className={`badge badge-${tone}`}>{children}</span>
}

export function Button({
  children,
  variant = 'primary',
  className = '',
  ref,
  ...props
}: PropsWithChildren<
  ButtonHTMLAttributes<HTMLButtonElement> & {
    variant?: 'primary' | 'secondary' | 'danger' | 'ghost'
    ref?: Ref<HTMLButtonElement>
  }
>) {
  return (
    <button
      ref={ref}
      className={`button button-${variant} ${className}`}
      {...props}
    >
      {children}
    </button>
  )
}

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

export interface ErrorPanelProps {
  error: unknown
  title?: string
  onRetry?: () => void
  retryLabel?: string
  retrying?: boolean
  secondaryAction?: ErrorPanelAction
  layout?: 'inline' | 'centered'
}

export function ErrorPanel({
  error,
  title = '暂时无法完成请求',
  onRetry,
  retryLabel = '重试',
  retrying = false,
  secondaryAction,
  layout,
}: ErrorPanelProps) {
  const inRouter = useInRouterContext()
  const formatted = formatErrorMessage(error)
  const centered =
    layout === 'centered' ||
    (layout !== 'inline' && Boolean(onRetry || secondaryAction))

  const secondaryNode = secondaryAction ? (
    secondaryAction.to ? (
      inRouter ? (
        <Link to={secondaryAction.to} onClick={secondaryAction.onClick}>
          <Button type="button" variant="ghost">
            {secondaryAction.label}
          </Button>
        </Link>
      ) : (
        <a href={secondaryAction.to} onClick={secondaryAction.onClick}>
          <Button type="button" variant="ghost">
            {secondaryAction.label}
          </Button>
        </a>
      )
    ) : (
      <Button type="button" variant="ghost" onClick={secondaryAction.onClick}>
        {secondaryAction.label}
      </Button>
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
                <RefreshCw
                  size={14}
                  className={retrying ? 'spin' : undefined}
                />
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

export function Empty({
  title,
  detail,
  action,
}: {
  title: string
  detail?: string
  action?: ReactNode
}) {
  return (
    <div className="empty-state">
      <div className="empty-orb" />
      <strong>{title}</strong>
      {detail && <p>{detail}</p>}
      {action && <div style={{ marginTop: 10 }}>{action}</div>}
    </div>
  )
}

export function Field({
  label,
  hint,
  error,
  children,
}: PropsWithChildren<{ label: string; hint?: string; error?: string | null }>) {
  return (
    <label className={`field${error ? ' field-invalid' : ''}`}>
      <span className="field-label">{label}</span>
      {children}
      {error ? (
        <span className="field-error" role="alert">
          {error}
        </span>
      ) : (
        hint && <span className="field-hint">{hint}</span>
      )}
    </label>
  )
}

export type CalloutVariant = 'info' | 'success' | 'warning' | 'danger'

export function Callout({
  variant = 'info',
  className = '',
  children,
  ...props
}: PropsWithChildren<
  HTMLAttributes<HTMLDivElement> & { variant?: CalloutVariant }
>) {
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
