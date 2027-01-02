import { useEffect, useState, type SubmitEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  CheckCircle2,
  Database,
  Eye,
  EyeOff,
  KeyRound,
  LockKeyhole,
  LogOut,
  Save,
  Server,
  ShieldCheck,
  Trash2,
  UserRound,
  WifiOff,
} from 'lucide-react'
import { Link, useLocation } from 'react-router-dom'
import { api, ApiError, formatTime } from '../api'
import { resetBrokerQueries } from '../queryCache'
import {
  Badge,
  Button,
  Callout,
  Card,
  Field,
  Loading,
  PageHeader,
  SubTabPanel,
  SubTabs,
  type CalloutVariant,
} from '../components/UI'
import { useUrlTab } from '../components/urlTab'
import ConfirmDialog from '../components/ConfirmDialog'
import {
  connectionPresentation,
  errorCategoryLabel,
  operationLabel,
} from '../status'
import type { AuthUser, ConnectionConfig, ConnectionStatus } from '../types'
import BrokerSettingsPanel from '../components/BrokerSettingsPanel'
import BrokerSetupGate from '../components/BrokerSetupGate'
import AiSettingsPanel from '../components/AiSettingsPanel'
import AlertSettingsPanel from '../components/AlertSettingsPanel'
import { useMarketDataInfo } from '../components/marketDataHooks'
import { useUnsavedChangesGuard } from '../hooks/useUnsavedChangesGuard'
import UnsavedChangesDialog from '../components/UnsavedChangesDialog'

const SETTINGS_TABS = [
  'broker',
  'ai',
  'alerts',
  'diagnostics',
  'security',
] as const
type SettingsTab = (typeof SETTINGS_TABS)[number]

export default function SettingsPage() {
  const [activeTab, setActiveTab] = useUrlTab<SettingsTab>(
    SETTINGS_TABS,
    'broker',
  )
  const client = useQueryClient()
  const location = useLocation()
  const [apiKeyId, setApiKeyId] = useState('')
  const [apiSecretKey, setApiSecretKey] = useState('')
  const [showSecret, setShowSecret] = useState(false)
  const [formError, setFormError] = useState('')
  const [notice, setNotice] = useState('')
  const [removeModalOpen, setRemoveModalOpen] = useState(false)
  const [removeError, setRemoveError] = useState('')
  const [savedCredentials, setSavedCredentials] = useState(false)
  const [brokerDirty, setBrokerDirty] = useState(false)
  const [aiDirty, setAiDirty] = useState(false)
  const unsavedGuard = useUnsavedChangesGuard({
    isDirty: brokerDirty || aiDirty,
    title: '放弃未保存的设置更改？',
    description:
      '当前设置表单有未保存的修改，离开页面将丢失这些更改。确定要放弃修改并继续吗？',
  })
  const connection = useQuery({
    queryKey: ['connection'],
    queryFn: () => api<ConnectionStatus>('/api/connection'),
  })
  const config = useQuery({
    queryKey: ['connection-config'],
    queryFn: () => api<ConnectionConfig>('/api/connection/config'),
  })
  const marketData = useMarketDataInfo()

  useEffect(() => {
    if (
      location.hash === '#broker-credentials' &&
      !connection.isLoading &&
      !config.isLoading
    ) {
      document
        .getElementById('broker-credentials')
        ?.scrollIntoView?.({ behavior: 'smooth', block: 'start' })
    }
  }, [location.hash, connection.isLoading, config.isLoading])

  const save = useMutation({
    mutationFn: () =>
      api<ConnectionConfig>('/api/connection/config', {
        method: 'PUT',
        body: JSON.stringify({
          api_key_id: apiKeyId,
          api_secret_key: apiSecretKey,
          data_feed: 'iex',
        }),
      }),
    onSuccess: () => {
      setApiKeyId('')
      setApiSecretKey('')
      setFormError('')
      setSavedCredentials(true)
      setNotice(
        connection.data?.broker === 'ibkr'
          ? 'Alpaca 行情密钥已验证并保存，行情来源已更新；IBKR 交易不受影响。'
          : 'Alpaca Paper 配置已验证并保存。交易引擎已暂停，请在自动交易页面确认后重新启动。',
      )
      resetBrokerQueries(client)
    },
    onError: (error: Error) =>
      setFormError(
        error instanceof ApiError
          ? error.message
          : '保存连接配置失败，请稍后重试',
      ),
  })
  const remove = useMutation({
    mutationFn: () =>
      api<ConnectionConfig>('/api/connection/config', { method: 'DELETE' }),
    onSuccess: () => {
      setApiKeyId('')
      setApiSecretKey('')
      setFormError('')
      setRemoveError('')
      setRemoveModalOpen(false)
      setSavedCredentials(false)
      setNotice('当前账户的网页 Alpaca 配置已移除，交易引擎保持暂停。')
      resetBrokerQueries(client)
    },
    onError: (error: Error) => {
      const msg =
        error instanceof ApiError
          ? error.message
          : '移除网页配置失败，请稍后重试'
      setRemoveError(msg)
      setFormError(msg)
    },
  })

  if (connection.isLoading || config.isLoading)
    return <Loading label="正在读取本机连接配置" />
  const status = connection.data
  const saved = config.data
  const connectionView = connectionPresentation(
    status,
    Boolean(connection.error),
  )
  const statusIconColor =
    connectionView.tone === 'success'
      ? '#42e6a4'
      : connectionView.tone === 'danger'
        ? '#ff647c'
        : '#f2bd5c'
  const statusCalloutVariant: CalloutVariant =
    connectionView.tone === 'success'
      ? 'success'
      : connectionView.tone === 'danger'
        ? 'danger'
        : connectionView.tone === 'warning'
          ? 'warning'
          : 'info'
  const sourceLabel =
    status?.broker === 'ibkr'
      ? 'IBKR 本机网关'
      : saved?.source === 'web'
        ? '网页加密配置'
        : saved?.source === 'env'
          ? '.env 后备配置'
          : '尚未配置'
  const submit = (event: SubmitEvent<HTMLFormElement>) => {
    event.preventDefault()
    setNotice('')
    setSavedCredentials(false)
    if (!apiKeyId.trim() || !apiSecretKey.trim()) {
      setFormError('请完整填写 Alpaca Paper API Key 与 Secret')
      return
    }
    setFormError('')
    save.mutate()
  }
  const removeWebConfig = () => {
    setRemoveError('')
    setRemoveModalOpen(true)
  }

  return (
    <>
      <PageHeader
        eyebrow="SECURE SYSTEM CONFIG"
        title="设置"
        description="选择Alpaca或IBKR。IBKR默认模拟盘，真实账户每次启用需要风险确认。密钥不会返回到浏览器。"
        actions={
          <Badge tone={connectionView.tone}>{connectionView.label}</Badge>
        }
      />
      <SubTabs
        idPrefix="settings-tabs"
        ariaLabel="设置分区"
        value={activeTab}
        onChange={setActiveTab}
        tabs={[
          { id: 'broker', label: '券商与行情' },
          { id: 'ai', label: 'AI 助手' },
          { id: 'alerts', label: '告警通知' },
          { id: 'diagnostics', label: '诊断与系统' },
          { id: 'security', label: '账户安全' },
        ]}
      />

      {activeTab === 'broker' && (
        <SubTabPanel idPrefix="settings-tabs" tabId="broker">
          <BrokerSettingsPanel onDirtyChange={setBrokerDirty} />
          <Card id="broker-credentials">
            <div className="card-header">
              <div>
                <h2>
                  {status?.broker === 'ibkr'
                    ? 'Alpaca 行情密钥'
                    : 'Alpaca Paper 连接'}
                </h2>
                <p>
                  {status?.broker === 'ibkr'
                    ? '只用于读取免费行情，不会在 Alpaca 下单；免费注册的 Paper 账户密钥即可'
                    : '保存前会连接 Alpaca Paper 验证账户'}
                </p>
              </div>
              <ShieldCheck size={19} color="#3df6de" />
            </div>
            <form className="form-section" onSubmit={submit}>
              <Field
                label="API Key ID"
                hint="填入 Alpaca Paper Account 生成的 Key ID；保存后只显示末四位。"
              >
                <input
                  aria-label="API Key ID"
                  autoComplete="off"
                  value={apiKeyId}
                  onChange={(event) => setApiKeyId(event.target.value)}
                  placeholder={
                    saved?.api_key_hint
                      ? `当前已保存 ${saved.api_key_hint}，输入新值以替换`
                      : '输入 Alpaca Paper API Key ID'
                  }
                />
              </Field>
              <Field
                label="API Secret Key"
                hint="仅用于本机验证和调用，保存后不会显示或发送回浏览器。"
              >
                <div className="input-with-action">
                  <input
                    aria-label="API Secret Key"
                    autoComplete="new-password"
                    type={showSecret ? 'text' : 'password'}
                    value={apiSecretKey}
                    onChange={(event) => setApiSecretKey(event.target.value)}
                    placeholder="输入 Alpaca Paper API Secret Key"
                  />
                  <button
                    type="button"
                    className="icon-button input-action"
                    onClick={() => setShowSecret((value) => !value)}
                    title={showSecret ? '隐藏 Secret' : '显示 Secret'}
                    aria-label={showSecret ? '隐藏 Secret' : '显示 Secret'}
                  >
                    {showSecret ? <EyeOff size={16} /> : <Eye size={16} />}
                  </button>
                </div>
              </Field>
              {formError && (
                <div className="form-error" role="alert">
                  {formError}
                </div>
              )}
              {notice && (
                <Callout variant="success" role="status">
                  <div>{notice}</div>
                  {savedCredentials && (
                    <div className="callout-actions">
                      <Link
                        to="/strategies"
                        className="button button-ghost callout-link"
                      >
                        前往策略库
                      </Link>
                      <Link
                        to="/backtests"
                        className="button button-ghost callout-link"
                      >
                        运行回测
                      </Link>
                      <Link
                        to="/trading"
                        className="button button-primary callout-link"
                      >
                        打开自动交易
                      </Link>
                    </div>
                  )}
                </Callout>
              )}
              <div className="settings-actions">
                <Button
                  type="submit"
                  disabled={save.isPending || remove.isPending}
                >
                  <Save size={15} />
                  {save.isPending
                    ? '正在验证 Alpaca Paper...'
                    : '验证并保存连接'}
                </Button>
                {saved?.source === 'web' && (
                  <Button
                    type="button"
                    variant="danger"
                    disabled={save.isPending || remove.isPending}
                    onClick={removeWebConfig}
                  >
                    <Trash2 size={15} />
                    {remove.isPending ? '正在移除...' : '移除网页配置'}
                  </Button>
                )}
              </div>
            </form>
          </Card>
        </SubTabPanel>
      )}

      {activeTab === 'ai' && (
        <SubTabPanel idPrefix="settings-tabs" tabId="ai">
          <AiSettingsPanel onDirtyChange={setAiDirty} />
        </SubTabPanel>
      )}

      {activeTab === 'alerts' && (
        <SubTabPanel idPrefix="settings-tabs" tabId="alerts">
          <AlertSettingsPanel />
        </SubTabPanel>
      )}

      {activeTab === 'diagnostics' && (
        <SubTabPanel
          idPrefix="settings-tabs"
          tabId="diagnostics"
          className="stack"
        >
          <Card>
            <div className="card-header">
              <div>
                <h2>当前连接状态</h2>
                <p>当前券商与交易环境</p>
              </div>
              {connectionView.state === 'connected' ? (
                <CheckCircle2 size={19} color={statusIconColor} />
              ) : (
                <WifiOff size={19} color={statusIconColor} />
              )}
            </div>
            <div className="card-pad stack">
              <StatusRow
                icon={<ShieldCheck size={16} />}
                label="运行状态"
                value={connectionView.label}
              />
              <StatusRow
                icon={<KeyRound size={16} />}
                label="配置来源"
                value={sourceLabel}
              />
              {status?.broker === 'ibkr' && (
                <StatusRow
                  icon={<KeyRound size={16} />}
                  label="Alpaca 行情密钥"
                  value={
                    saved?.configured
                      ? saved.api_key_hint || '已保存'
                      : '尚未配置'
                  }
                />
              )}
              <StatusRow
                icon={<KeyRound size={16} />}
                label={status?.broker === 'ibkr' ? '账户ID' : 'API 密钥'}
                value={
                  status?.broker === 'ibkr'
                    ? status.account_id || '尚未选择'
                    : saved?.configured
                      ? saved.api_key_hint || '已保存'
                      : '尚未配置'
                }
              />
              <StatusRow
                icon={<LockKeyhole size={16} />}
                label="交易环境"
                value={status?.paper === false ? 'IBKR 真实账户' : '模拟账户'}
              />
              <StatusRow
                icon={<Server size={16} />}
                label="行情数据源"
                value={
                  marketData.data
                    ? `${marketData.data.label}：盘中 ${marketData.data.live}；历史 ${marketData.data.history}`
                    : '—'
                }
              />
              <StatusRow
                icon={<Database size={16} />}
                label="最后更新"
                value={saved?.updated_at ? formatTime(saved.updated_at) : '—'}
              />
              <StatusRow
                icon={<CheckCircle2 size={16} />}
                label="最近连接成功"
                value={formatTime(status?.last_success_at)}
              />
              <StatusRow
                icon={<WifiOff size={16} />}
                label="最近连接失败"
                value={formatTime(status?.last_failure_at)}
              />
              <StatusRow
                icon={<Server size={16} />}
                label="下次自动重试"
                value={formatTime(status?.retry_at)}
              />
              <StatusRow
                icon={<WifiOff size={16} />}
                label="连续失败"
                value={
                  status?.consecutive_failures === undefined
                    ? '—'
                    : `${status.consecutive_failures} 次`
                }
              />
              <StatusRow
                icon={<WifiOff size={16} />}
                label="最近错误类型"
                value={errorCategoryLabel(status?.last_error_category)}
              />
              {status?.operation_issues?.map((item) => (
                <StatusRow
                  key={`${item.channel}-${item.operation}`}
                  icon={<WifiOff size={16} />}
                  label={`待复核 · ${operationLabel(item.operation)}`}
                  value={`${errorCategoryLabel(item.category)} · ${formatTime(item.at)}`}
                />
              ))}
              {!connection.error && connectionView.state === 'unconfigured' ? (
                <BrokerSetupGate
                  variant="banner"
                  description="尚未配置券商连接凭据，请切换到「券商与行情」标签页完成配置。"
                  actionLabel="前往配置券商 →"
                  onAction={() => setActiveTab('broker')}
                />
              ) : (
                <Callout variant={statusCalloutVariant}>
                  {connection.error
                    ? '无法读取券商连接状态，请稍后重试。'
                    : status?.message || connectionView.label}
                </Callout>
              )}
            </div>
          </Card>
          <Card>
            <div className="card-header">
              <div>
                <h2>服务器存储与系统边界</h2>
                <p>连接凭据只在当前 QuantPilot 实例的数据目录内使用</p>
              </div>
            </div>
            <div className="settings-security-grid">
              <SecurityItem
                label="加密保存"
                value="券商密钥在本机加密存储，不会明文保存或回传浏览器"
              />
              <SecurityItem
                label="账户隔离"
                value="每位用户独立使用自己的 Alpaca Paper 凭据或 IBKR 网关和账户"
              />
              <SecurityItem
                label="变更保护"
                value="保存或移除配置后，引擎会暂停且不会自动恢复"
              />
              <SecurityItem
                label="资产范围"
                value="美股 / ETF 做多；按策略开启的股票做空与买入期权；常规交易时段"
              />
              <SecurityItem label="实时订阅" value="IEX 最多 30 个股票代码" />
              <SecurityItem
                label="部署要求"
                value="保护 data/ 目录，运行自动交易的主机需保持开机联网"
              />
            </div>
          </Card>
        </SubTabPanel>
      )}

      {activeTab === 'security' && (
        <SubTabPanel idPrefix="settings-tabs" tabId="security">
          <AccountSecurity />
        </SubTabPanel>
      )}
      <ConfirmDialog
        open={removeModalOpen}
        onClose={() => {
          if (!remove.isPending) {
            setRemoveModalOpen(false)
            setRemoveError('')
          }
        }}
        onConfirm={() => {
          setNotice('')
          setRemoveError('')
          remove.mutate()
        }}
        tier="standard"
        tone="danger"
        title={
          status?.broker === 'ibkr'
            ? '确认移除 Alpaca 行情密钥'
            : '确认移除 Alpaca 网页配置'
        }
        description={
          status?.broker === 'ibkr'
            ? '移除 Alpaca 行情密钥后，行情数据源将改用 IBKR。确认移除吗？'
            : '移除当前账户保存的 Alpaca Paper 密钥后，交易引擎将保持暂停，直到重新配置密钥。确认移除吗？'
        }
        confirmLabel="确认移除"
        pendingLabel="正在移除..."
        pending={remove.isPending}
        error={removeError}
      />
      <UnsavedChangesDialog {...unsavedGuard.dialogProps} />
    </>
  )
}

function AccountSecurity() {
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [error, setError] = useState('')
  const [logoutAllOpen, setLogoutAllOpen] = useState(false)
  const [logoutAllError, setLogoutAllError] = useState('')
  const me = useQuery({
    queryKey: ['auth-me'],
    queryFn: () => api<AuthUser>('/api/auth/me'),
  })
  const changePassword = useMutation({
    mutationFn: () =>
      api<void>('/api/auth/change-password', {
        method: 'POST',
        body: JSON.stringify({
          current_password: currentPassword,
          new_password: newPassword,
        }),
      }),
    onSuccess: () => window.location.reload(),
    onError: (requestError: Error) =>
      setError(
        requestError instanceof ApiError
          ? requestError.message
          : '修改密码失败',
      ),
  })
  const logoutAll = useMutation({
    mutationFn: () => api<void>('/api/auth/logout-all', { method: 'POST' }),
    onSuccess: () => window.location.reload(),
    onError: (requestError: Error) => {
      const msg =
        requestError instanceof ApiError
          ? requestError.message
          : '注销会话失败，请稍后重试'
      setLogoutAllError(msg)
      setError(msg)
    },
  })
  const submit = (event: SubmitEvent<HTMLFormElement>) => {
    event.preventDefault()
    setError('')
    if (newPassword.length < 12) {
      setError('新密码至少需要12位')
      return
    }
    if (newPassword !== confirmPassword) {
      setError('两次输入的新密码不一致')
      return
    }
    changePassword.mutate()
  }
  const revokeAll = () => {
    setLogoutAllError('')
    setLogoutAllOpen(true)
  }

  return (
    <Card>
      <div className="card-header">
        <div>
          <h2>账户与会话安全</h2>
          <p>登录会话凭证仅在服务器端以安全摘要保存，不会明文存储</p>
        </div>
        <UserRound size={19} color="#a775ff" />
      </div>
      <div className="two-column card-pad">
        <div className="stack">
          <StatusRow
            icon={<UserRound size={16} />}
            label="当前账户"
            value={
              me.data
                ? `${me.data.username} · ${me.data.role === 'admin' ? '管理员' : '普通用户'}`
                : '—'
            }
          />
          <StatusRow
            icon={<LockKeyhole size={16} />}
            label="会话有效期"
            value="12小时"
          />
          <Callout variant="warning">
            修改密码后会注销全部设备，需要使用新密码重新登录。
          </Callout>
          <Button
            type="button"
            variant="danger"
            onClick={revokeAll}
            disabled={logoutAll.isPending}
          >
            <LogOut size={15} />
            {logoutAll.isPending ? '正在注销...' : '退出所有设备'}
          </Button>
        </div>
        <form className="stack" onSubmit={submit}>
          <Field label="当前密码">
            <input
              aria-label="当前密码"
              type="password"
              autoComplete="current-password"
              value={currentPassword}
              onChange={(event) => setCurrentPassword(event.target.value)}
            />
          </Field>
          <Field label="新密码" hint="长度至少12位">
            <input
              aria-label="新密码"
              type="password"
              autoComplete="new-password"
              value={newPassword}
              onChange={(event) => setNewPassword(event.target.value)}
            />
          </Field>
          <Field label="确认新密码">
            <input
              aria-label="确认新密码"
              type="password"
              autoComplete="new-password"
              value={confirmPassword}
              onChange={(event) => setConfirmPassword(event.target.value)}
            />
          </Field>
          {error && (
            <div className="form-error" role="alert">
              {error}
            </div>
          )}
          <Button type="submit" disabled={changePassword.isPending}>
            <KeyRound size={15} />
            {changePassword.isPending ? '正在更新...' : '修改密码并注销会话'}
          </Button>
        </form>
      </div>
      <ConfirmDialog
        open={logoutAllOpen}
        onClose={() => {
          if (!logoutAll.isPending) {
            setLogoutAllOpen(false)
            setLogoutAllError('')
          }
        }}
        onConfirm={() => {
          setLogoutAllError('')
          logoutAll.mutate()
        }}
        tier="standard"
        tone="danger"
        title="确认退出所有设备"
        description="此操作将立即注销包括当前浏览器在内的全部登录会话，所有设备都需要重新输入密码登录。确认继续吗？"
        confirmLabel="确认退出全部会话"
        pendingLabel="正在注销..."
        pending={logoutAll.isPending}
        error={logoutAllError}
      />
    </Card>
  )
}

function StatusRow({
  icon,
  label,
  value,
}: {
  icon: React.ReactNode
  label: string
  value: string
}) {
  return (
    <div className="toggle-row">
      <div
        style={{
          display: 'flex',
          gap: 10,
          alignItems: 'center',
          color: '#8293aa',
        }}
      >
        {icon}
        <span>{label}</span>
      </div>
      <strong className="status-row-value">{value}</strong>
    </div>
  )
}

function SecurityItem({ label, value }: { label: string; value: string }) {
  return (
    <div className="metric-item">
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  )
}
