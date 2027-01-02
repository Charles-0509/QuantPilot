import { useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Bell,
  CheckCircle2,
  LoaderCircle,
  Plus,
  Send,
  Trash2,
  XCircle,
} from 'lucide-react'
import { api, formatTime } from '../api'
import { formatErrorMessage } from '../errors'
import type {
  AlertChannel,
  AlertChannelType,
  AlertDelivery,
  AlertSeverityFilter,
  AlertTestResult,
} from '../types'
import {
  Badge,
  Button,
  Callout,
  Card,
  Empty,
  ErrorPanel,
  Field,
  Loading,
  ToggleSwitch,
} from './UI'
import { useToast } from './toastContext'

const CHANNEL_PRESETS: ReadonlyArray<{
  type: AlertChannelType
  label: string
  placeholder: string
  hint: string
}> = [
  {
    type: 'slack',
    label: 'Slack',
    placeholder: 'https://hooks.slack.com/services/T000/B000/XXXX',
    hint: '使用 Slack Incoming Webhook URL，自动发送带标题与类别的 Block Kit 通知。',
  },
  {
    type: 'discord',
    label: 'Discord',
    placeholder: 'https://discord.com/api/webhooks/000000000/XXXX',
    hint: '使用 Discord 频道 Webhook URL，按严重级别显示颜色 Embed 卡片。',
  },
  {
    type: 'telegram',
    label: 'Telegram',
    placeholder:
      'https://api.telegram.org/bot<TOKEN>/sendMessage?chat_id=<CHAT_ID>',
    hint: '填写 Telegram Bot sendMessage 完整地址（含 chat_id 参数），URL 将加密保存。',
  },
  {
    type: 'custom',
    label: '自定义 JSON',
    placeholder: 'https://alerts.example.com/quantpilot/webhook',
    hint: '发送标准 JSON POST（event, severity, category, symbol, message, timestamp），可选 Bearer Token。',
  },
]

const CATEGORY_LABELS: Record<string, string> = {
  quarantine: '安全隔离',
  circuit_breaker: '风险熔断',
  broker_disconnect: '券商断开',
  broker_reconnect: '券商恢复',
  order_timeout: '订单超时',
  engine_pause: '引擎暂停',
  test: '测试告警',
}

export default function AlertSettingsPanel() {
  const client = useQueryClient()
  const toast = useToast()
  const [name, setName] = useState('')
  const [channelType, setChannelType] = useState<AlertChannelType>('slack')
  const [webhookUrl, setWebhookUrl] = useState('')
  const [bearerToken, setBearerToken] = useState('')
  const [severityFilter, setSeverityFilter] =
    useState<AlertSeverityFilter>('critical')
  const [cooldownSeconds, setCooldownSeconds] = useState(300)
  const [enabled, setEnabled] = useState(true)
  const [formError, setFormError] = useState('')
  const [testResults, setTestResults] = useState<
    Record<string, AlertTestResult>
  >({})

  const channelsQuery = useQuery({
    queryKey: ['alert-channels'],
    queryFn: () => api<AlertChannel[]>('/api/alerts/channels'),
  })

  const deliveriesQuery = useQuery({
    queryKey: ['alert-deliveries'],
    queryFn: () => api<AlertDelivery[]>('/api/alerts/deliveries?limit=30'),
  })

  const createChannel = useMutation({
    mutationFn: () =>
      api<AlertChannel>('/api/alerts/channels', {
        method: 'POST',
        body: JSON.stringify({
          name: name.trim(),
          channel_type: channelType,
          webhook_url: webhookUrl.trim(),
          bearer_token: bearerToken.trim() || null,
          severity_filter: severityFilter,
          enabled,
          cooldown_seconds: cooldownSeconds,
        }),
      }),
    onSuccess: () => {
      setName('')
      setWebhookUrl('')
      setBearerToken('')
      setFormError('')
      client.invalidateQueries({ queryKey: ['alert-channels'] })
      toast.success('告警通道已加密保存')
    },
    onError: (err) => {
      setFormError(formatErrorMessage(err, '保存告警通道失败'))
    },
  })

  const toggleChannel = useMutation({
    mutationFn: ({ id, nextEnabled }: { id: string; nextEnabled: boolean }) =>
      api<AlertChannel>(`/api/alerts/channels/${id}`, {
        method: 'PUT',
        body: JSON.stringify({ enabled: nextEnabled }),
      }),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ['alert-channels'] })
    },
    onError: (err) => {
      toast.error(formatErrorMessage(err, '更新告警通道状态失败'))
    },
  })

  const deleteChannel = useMutation({
    mutationFn: (id: string) =>
      api<void>(`/api/alerts/channels/${id}`, { method: 'DELETE' }),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ['alert-channels'] })
      toast.success('已删除告警通道')
    },
    onError: (err) => {
      toast.error(formatErrorMessage(err, '删除告警通道失败'))
    },
  })

  const testChannel = useMutation({
    mutationFn: (id: string) =>
      api<AlertTestResult>(`/api/alerts/channels/${id}/test`, {
        method: 'POST',
      }),
    onSuccess: (res, id) => {
      setTestResults((prev) => ({ ...prev, [id]: res }))
      client.invalidateQueries({ queryKey: ['alert-deliveries'] })
      if (res.ok) {
        toast.success(
          `测试告警发送成功（HTTP ${res.http_status ?? 200} · ${res.latency_ms ?? 0}ms）`,
        )
      } else {
        toast.error(res.error || '测试告警发送失败')
      }
    },
    onError: (err, id) => {
      const msg = formatErrorMessage(err, '测试告警请求失败')
      setTestResults((prev) => ({
        ...prev,
        [id]: { ok: false, http_status: null, latency_ms: null, error: msg },
      }))
      toast.error(msg)
    },
  })

  const activePreset =
    CHANNEL_PRESETS.find((item) => item.type === channelType) ??
    CHANNEL_PRESETS[0]

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault()
    setFormError('')
    if (!name.trim()) {
      setFormError('请填写通道名称')
      return
    }
    if (!webhookUrl.trim()) {
      setFormError('请填写 Webhook URL')
      return
    }
    createChannel.mutate()
  }

  return (
    <div className="stack">
      <Card>
        <div className="form-section">
          <div className="form-section-title">
            <div>
              <h3>
                <Bell
                  size={16}
                  style={{
                    display: 'inline',
                    verticalAlign: 'middle',
                    marginRight: 6,
                  }}
                />
                告警通知通道（Outbound Webhooks）
              </h3>
              <p>
                当触发风险熔断、标的进入安全隔离、订单对账超时或券商断开时，后台异步推送至外部群组或接口，绝不阻塞交易下单。
              </p>
            </div>
            <Badge tone="info">ENCRYPTED AT REST</Badge>
          </div>

          <form className="stack" onSubmit={handleSubmit}>
            <div
              className="alert-preset-grid"
              role="group"
              aria-label="通知预设"
            >
              {CHANNEL_PRESETS.map((preset) => (
                <button
                  key={preset.type}
                  type="button"
                  className={`filter-chip${channelType === preset.type ? ' active' : ''}`}
                  onClick={() => setChannelType(preset.type)}
                >
                  {preset.label}
                </button>
              ))}
            </div>
            <p className="field-hint" style={{ margin: 0 }}>
              {activePreset.hint}
            </p>

            <div className="form-grid">
              <Field label="通道名称">
                <input
                  aria-label="通道名称"
                  placeholder="例如：实盘值班 Slack"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                />
              </Field>
              <Field
                label="告警级别过滤"
                hint="仅严重事件：熔断、安全隔离、券商断开；全部执行事件：包含超时与恢复通知"
              >
                <select
                  aria-label="告警级别过滤"
                  value={severityFilter}
                  onChange={(e) =>
                    setSeverityFilter(e.target.value as AlertSeverityFilter)
                  }
                >
                  <option value="critical">仅严重事件（Critical Only）</option>
                  <option value="all">全部执行事件（Verbose）</option>
                </select>
              </Field>
            </div>

            <Field
              label="Webhook URL"
              hint="仅允许公网地址（自动拒绝内网/回环 IP 以防 SSRF）；保存后以 Fernet 加密存储，界面仅显示脱敏后缀。"
            >
              <input
                aria-label="Webhook URL"
                type="url"
                placeholder={activePreset.placeholder}
                value={webhookUrl}
                onChange={(e) => setWebhookUrl(e.target.value)}
              />
            </Field>

            <div className="form-grid">
              <Field
                label="Bearer Token（可选）"
                hint="自定义 Webhook 鉴权令牌，加密存储且不会回显到浏览器"
              >
                <input
                  aria-label="Bearer Token"
                  type="password"
                  placeholder="留空则不附加 Authorization 请求头"
                  value={bearerToken}
                  onChange={(e) => setBearerToken(e.target.value)}
                />
              </Field>
              <Field
                label="去重冷却窗口（秒）"
                hint="同一类事件在冷却窗口内只推送一次，防止断开重连风暴"
              >
                <input
                  aria-label="去重冷却窗口"
                  type="number"
                  min={0}
                  max={86400}
                  value={cooldownSeconds}
                  onChange={(e) => setCooldownSeconds(Number(e.target.value))}
                />
              </Field>
            </div>

            <ToggleSwitch
              label="立即启用该告警通道"
              checked={enabled}
              onChange={setEnabled}
            />

            {formError && (
              <Callout variant="danger" role="alert">
                {formError}
              </Callout>
            )}

            <div>
              <Button type="submit" disabled={createChannel.isPending}>
                {createChannel.isPending ? (
                  <LoaderCircle className="spin" size={14} />
                ) : (
                  <Plus size={14} />
                )}
                {createChannel.isPending ? '正在验证并保存...' : '添加告警通道'}
              </Button>
            </div>
          </form>
        </div>
      </Card>

      <Card>
        <div className="card-header">
          <div>
            <h2>已配置的告警通道</h2>
            <p>
              已保存的 Webhook URL 与令牌均已加密，点击「测试告警」验证连通性
            </p>
          </div>
          <Badge tone="neutral">{channelsQuery.data?.length ?? 0} 个通道</Badge>
        </div>
        <div className="card-pad stack">
          {channelsQuery.isLoading ? (
            <Loading label="正在读取告警通道" />
          ) : channelsQuery.error ? (
            <ErrorPanel
              error={channelsQuery.error}
              onRetry={() => channelsQuery.refetch()}
              retrying={channelsQuery.isFetching}
            />
          ) : !channelsQuery.data?.length ? (
            <Empty
              title="尚未配置告警通道"
              detail="在上方添加 Slack、Discord、Telegram 或自定义 Webhook，以便离线时及时获知熔断与隔离事件。"
            />
          ) : (
            <div className="stack">
              {channelsQuery.data.map((ch) => {
                const testRes = testResults[ch.id]
                const testingThis =
                  testChannel.isPending && testChannel.variables === ch.id
                return (
                  <div key={ch.id} className="alert-channel-item">
                    <div className="alert-channel-main">
                      <div className="alert-channel-title">
                        <strong>{ch.name}</strong>
                        <Badge tone="info">
                          {ch.channel_type.toUpperCase()}
                        </Badge>
                        <Badge
                          tone={
                            ch.severity_filter === 'critical'
                              ? 'warning'
                              : 'neutral'
                          }
                        >
                          {ch.severity_filter === 'critical'
                            ? '仅严重事件'
                            : '全部执行事件'}
                        </Badge>
                        <Badge tone={ch.enabled ? 'success' : 'neutral'}>
                          {ch.enabled ? '已启用' : '已停用'}
                        </Badge>
                      </div>
                      <div className="field-hint">
                        {ch.url_preview}
                        {ch.has_bearer_token ? ' · 已配置 Bearer Token' : ''} ·
                        冷却 {ch.cooldown_seconds}s
                      </div>
                      {testRes && (
                        <div
                          className="field-hint"
                          style={{
                            display: 'flex',
                            alignItems: 'center',
                            gap: 6,
                            color: testRes.ok
                              ? 'var(--success)'
                              : 'var(--danger)',
                          }}
                        >
                          {testRes.ok ? (
                            <CheckCircle2 size={13} />
                          ) : (
                            <XCircle size={13} />
                          )}
                          <span>
                            {testRes.ok
                              ? `测试成功 · HTTP ${testRes.http_status ?? 200} · ${testRes.latency_ms ?? 0}ms`
                              : `测试失败 · ${testRes.error || `HTTP ${testRes.http_status ?? '—'}`}`}
                          </span>
                        </div>
                      )}
                    </div>
                    <div className="inline-actions">
                      <Button
                        type="button"
                        variant="secondary"
                        disabled={testingThis}
                        onClick={() => testChannel.mutate(ch.id)}
                      >
                        {testingThis ? (
                          <LoaderCircle className="spin" size={13} />
                        ) : (
                          <Send size={13} />
                        )}
                        测试告警
                      </Button>
                      <Button
                        type="button"
                        variant="ghost"
                        disabled={toggleChannel.isPending}
                        onClick={() =>
                          toggleChannel.mutate({
                            id: ch.id,
                            nextEnabled: !ch.enabled,
                          })
                        }
                      >
                        {ch.enabled ? '停用' : '启用'}
                      </Button>
                      <Button
                        type="button"
                        variant="ghost"
                        aria-label={`删除 ${ch.name}`}
                        disabled={deleteChannel.isPending}
                        onClick={() => deleteChannel.mutate(ch.id)}
                      >
                        <Trash2 size={14} />
                      </Button>
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </div>
      </Card>

      <Card>
        <div className="card-header">
          <div>
            <h2>最近告警投递日志</h2>
            <p>记录每次 Webhook 推送的状态、HTTP 响应码、重试次数与耗时</p>
          </div>
          <Button
            type="button"
            variant="ghost"
            disabled={deliveriesQuery.isFetching}
            onClick={() => deliveriesQuery.refetch()}
          >
            刷新日志
          </Button>
        </div>
        {deliveriesQuery.isLoading ? (
          <Loading label="正在读取投递日志" />
        ) : deliveriesQuery.error ? (
          <div className="card-pad">
            <ErrorPanel
              error={deliveriesQuery.error}
              onRetry={() => deliveriesQuery.refetch()}
              retrying={deliveriesQuery.isFetching}
            />
          </div>
        ) : !deliveriesQuery.data?.length ? (
          <div className="card-pad">
            <Empty
              title="暂无告警投递记录"
              detail="触发告警或点击测试告警后，投递结果将记录在此。"
            />
          </div>
        ) : (
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th>时间</th>
                  <th>通道</th>
                  <th>事件</th>
                  <th>状态</th>
                  <th>HTTP / 耗时</th>
                  <th>详情</th>
                </tr>
              </thead>
              <tbody>
                {deliveriesQuery.data.map((row) => (
                  <tr key={row.id}>
                    <td>{formatTime(row.created_at)}</td>
                    <td>
                      {row.channel_name}
                      <div className="field-hint">
                        {row.channel_type.toUpperCase()}
                      </div>
                    </td>
                    <td>
                      {CATEGORY_LABELS[row.event_category] ||
                        row.event_category}
                      {row.symbol ? ` · ${row.symbol}` : ''}
                    </td>
                    <td>
                      <Badge
                        tone={
                          row.status === 'sent'
                            ? 'success'
                            : row.status === 'failed'
                              ? 'danger'
                              : 'neutral'
                        }
                      >
                        {row.status === 'sent'
                          ? '已送达'
                          : row.status === 'failed'
                            ? '失败'
                            : '已去重'}
                      </Badge>
                    </td>
                    <td>
                      {row.http_status ?? '—'}
                      {row.latency_ms != null ? ` · ${row.latency_ms}ms` : ''}
                      <div className="field-hint">重试 {row.attempts} 次</div>
                    </td>
                    <td>{row.error || row.message}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  )
}
