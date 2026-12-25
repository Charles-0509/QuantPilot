import { useCallback, useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, PlugZap, ShieldCheck } from 'lucide-react'
import { api } from '../api'
import { resetBrokerQueries } from '../queryCache'
import { Badge, Button, Callout, Card, Field, ToggleSwitch } from './UI'
import ConfirmDialog from './ConfirmDialog'
import Modal from './Modal'
import MarketDataSourcePanel from './MarketDataSourcePanel'
import RemoteUpdateBanner from './RemoteUpdateBanner'
import { useDirtyFormSync } from '../hooks/useDirtyFormSync'

export type BrokerConfig = {
  broker: 'alpaca' | 'ibkr'
  trading_mode: 'paper' | 'live'
  ibkr_gateway_url: string
  ibkr_account_id: string
  ibkr_verify_tls: boolean
  revision: number
  market_data_source?: 'alpaca' | 'ibkr'
}
const defaults: BrokerConfig = {
  broker: 'alpaca',
  trading_mode: 'paper',
  ibkr_gateway_url: 'https://127.0.0.1:5000/v1/api',
  ibkr_account_id: '',
  ibkr_verify_tls: true,
  revision: 0,
}
type Challenge = {
  challenge_token: string
  disclaimer: string
  account_id: string
  expires_at: string
}

function serializeBrokerDraft(c: BrokerConfig) {
  return JSON.stringify({
    broker: c.broker,
    trading_mode: c.trading_mode,
    ibkr_gateway_url: c.ibkr_gateway_url,
    ibkr_account_id: c.ibkr_account_id,
    ibkr_verify_tls: c.ibkr_verify_tls,
  })
}

function serializeBrokerServer(c: BrokerConfig) {
  return JSON.stringify({
    broker: c.broker,
    trading_mode: c.trading_mode,
    ibkr_gateway_url: c.ibkr_gateway_url,
    ibkr_account_id: c.ibkr_account_id,
    ibkr_verify_tls: c.ibkr_verify_tls,
    revision: c.revision,
    market_data_source: c.market_data_source ?? 'alpaca',
  })
}

export default function BrokerSettingsPanel({
  onDirtyChange,
}: {
  onDirtyChange?: (dirty: boolean) => void
} = {}) {
  const client = useQueryClient()
  const config = useQuery({
    queryKey: ['broker-config'],
    queryFn: () => api<BrokerConfig>('/api/brokers/config'),
  })
  const [target, setTarget] = useState<BrokerConfig>(defaults)
  const [baselineDraft, setBaselineDraft] = useState<string>(() =>
    serializeBrokerDraft(defaults),
  )
  const [accounts, setAccounts] = useState<
    Array<{ account_id: string; paper: boolean }>
  >([])
  const [challenge, setChallenge] = useState<Challenge | null>(null)
  const [modalOpen, setModalOpen] = useState(false)
  const [paperConfirmOpen, setPaperConfirmOpen] = useState(false)
  const [paperConfirmError, setPaperConfirmError] = useState('')
  const [confirmation, setConfirmation] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [pendingTarget, setPendingTarget] = useState<BrokerConfig | null>(null)
  const pendingTargetRef = useRef<BrokerConfig | null>(null)
  const input = useRef<HTMLInputElement>(null)

  const isDirty =
    Boolean(config.data?.broker) &&
    serializeBrokerDraft(target) !== baselineDraft

  const applyServerConfig = useCallback((loaded: BrokerConfig) => {
    if (loaded.broker) {
      setTarget(loaded)
      setBaselineDraft(serializeBrokerDraft(loaded))
    }
  }, [])

  const { hasRemoteUpdate, reloadFromServer, keepLocalDraft, markSynced } =
    useDirtyFormSync({
      data: config.data?.broker ? config.data : undefined,
      isDirty,
      getSnapshot: serializeBrokerServer,
      onSync: applyServerConfig,
    })

  useEffect(() => {
    onDirtyChange?.(isDirty)
  }, [isDirty, onDirtyChange])

  useEffect(() => {
    return () => {
      onDirtyChange?.(false)
    }
  }, [onDirtyChange])

  useEffect(() => {
    if (modalOpen) input.current?.focus()
  }, [modalOpen, challenge])

  const resetConsent = () => {
    setConfirmation('')
    setChallenge(null)
    setModalOpen(false)
    pendingTargetRef.current = null
    setPendingTarget(null)
  }
  const edit = (patch: Partial<BrokerConfig>) => {
    resetConsent()
    setError('')
    setNotice('')
    setTarget((current) => ({ ...current, ...patch, trading_mode: 'paper' }))
  }
  const save = useMutation({
    mutationFn: (
      body: BrokerConfig & {
        confirmation_text?: string
        challenge_token?: string
      },
    ) =>
      api<BrokerConfig>('/api/brokers/config', {
        method: 'PUT',
        body: JSON.stringify(body),
      }),
    onSuccess: (saved) => {
      setTarget(saved)
      setBaselineDraft(serializeBrokerDraft(saved))
      markSynced(saved)
      resetConsent()
      setPaperConfirmOpen(false)
      setPaperConfirmError('')
      setError('')
      setNotice(
        saved.trading_mode === 'live'
          ? '已确认 IBKR 真实账户。引擎保持暂停，请核对策略和风控后手动启动。'
          : '已保存模拟环境连接。引擎保持暂停；现金归集已关闭。',
      )
      resetBrokerQueries(client)
    },
    onError: (err: Error) => {
      setError(err.message)
      resetConsent()
    },
  })
  const probe = useMutation({
    mutationFn: () =>
      api<{ accounts: Array<{ account_id: string; paper: boolean }> }>(
        '/api/brokers/ibkr/probe',
        { method: 'POST', body: JSON.stringify(target) },
      ),
    onSuccess: (result) => {
      setAccounts(result.accounts)
      const paper = result.accounts.filter((a) => a.paper)
      if (!target.ibkr_account_id && paper.length === 1)
        edit({ ibkr_account_id: paper[0].account_id })
      setError('')
      setNotice('已读取网关账户；模拟/真实环境由IBKR返回值核验。')
    },
    onError: (err: Error) => setError(err.message),
  })
  const requestLive = useMutation({
    mutationFn: (body: BrokerConfig) =>
      api<Challenge>('/api/brokers/ibkr/live-challenge', {
        method: 'POST',
        body: JSON.stringify(body),
      }),
    onSuccess: (result, requested) => {
      if (
        pendingTargetRef.current &&
        JSON.stringify(pendingTargetRef.current) === JSON.stringify(requested)
      )
        setChallenge(result)
    },
    onError: (err: Error) => {
      setError(err.message)
      resetConsent()
    },
  })
  const openLive = () => {
    setError('')
    setNotice('')
    setConfirmation('')
    setChallenge(null)
    if (!target.ibkr_account_id.trim()) {
      setError('请先选择或填写 IBKR 账户ID')
      return
    }
    const next = {
      ...target,
      broker: 'ibkr' as const,
      trading_mode: 'live' as const,
    }
    pendingTargetRef.current = next
    setPendingTarget(next)
    setModalOpen(true)
    requestLive.mutate(next)
  }
  const live =
    config.data?.broker === 'ibkr' && config.data.trading_mode === 'live'
  const stagedSwitchToPaper =
    live && (target.broker !== 'ibkr' || target.trading_mode !== 'live')
  const submit = () => {
    if (target.broker === 'ibkr' && target.trading_mode === 'live') {
      openLive()
    } else if (stagedSwitchToPaper) {
      setPaperConfirmError('')
      setPaperConfirmOpen(true)
    } else {
      save.mutate({ ...target, trading_mode: 'paper' })
    }
  }
  const confirmPaperSwitch = () => {
    setPaperConfirmError('')
    save.mutate(
      { ...target, trading_mode: 'paper' },
      {
        onError: (err) =>
          setPaperConfirmError(
            (err as Error).message || '切换模拟环境失败，请检查账户配置后重试',
          ),
      },
    )
  }

  return (
    <>
      <Card style={{ marginBottom: 16 }}>
        <div className="card-header">
          <div>
            <h2>券商与交易账户</h2>
            <p>Alpaca Paper / IBKR；新连接默认模拟环境</p>
          </div>
          <Badge tone={live ? 'danger' : 'info'}>
            {live ? 'IBKR 真实账户' : '模拟环境'}
          </Badge>
        </div>
        <div className="form-section">
          {hasRemoteUpdate && (
            <RemoteUpdateBanner
              onReload={reloadFromServer}
              onKeepDraft={keepLocalDraft}
            />
          )}
          <Field label="选择券商">
            <select
              aria-label="选择券商"
              value={target.broker}
              onChange={(e) =>
                edit({ broker: e.target.value as BrokerConfig['broker'] })
              }
            >
              <option value="alpaca">Alpaca Paper</option>
              <option value="ibkr">Interactive Brokers（IBKR）</option>
            </select>
          </Field>
          {target.broker === 'ibkr' && (
            <>
              <Field
                label="IBKR 网关地址"
                hint="先在 Client Portal Gateway 的浏览器页面完成登录和双重认证。地址须可由服务器访问。"
              >
                <input
                  aria-label="IBKR 网关地址"
                  value={target.ibkr_gateway_url}
                  onChange={(e) => edit({ ibkr_gateway_url: e.target.value })}
                />
              </Field>
              <Field
                label="IBKR 账户ID"
                hint="点击读取网关账户后选择；账户环境会由IBKR核验。"
              >
                <input
                  aria-label="IBKR 账户ID"
                  value={target.ibkr_account_id}
                  onChange={(e) =>
                    edit({ ibkr_account_id: e.target.value.toUpperCase() })
                  }
                  list="ibkr-accounts"
                />
                <datalist id="ibkr-accounts">
                  {accounts.map((a) => (
                    <option key={a.account_id} value={a.account_id}>
                      {a.paper ? 'Paper' : '真实账户'}
                    </option>
                  ))}
                </datalist>
              </Field>
              <ToggleSwitch
                label="验证网关 TLS 证书"
                hint="默认开启。仅对你信任的本机/内网自签名网关关闭。"
                checked={target.ibkr_verify_tls}
                onChange={(checked) => edit({ ibkr_verify_tls: checked })}
              />
              <Button
                variant="secondary"
                disabled={probe.isPending || save.isPending}
                onClick={() => probe.mutate()}
              >
                <PlugZap size={15} />
                {probe.isPending ? '正在读取账户...' : '读取网关账户'}
              </Button>
              <ToggleSwitch
                label="启用 IBKR 真实账户"
                hint="每次从模拟环境切入真实账户，均需重新阅读风险并输入确认。"
                checked={target.trading_mode === 'live'}
                disabled={save.isPending || requestLive.isPending}
                onChange={(checked) => {
                  if (checked) {
                    openLive()
                  } else {
                    resetConsent()
                    setError('')
                    setNotice('')
                    setTarget((current) => ({
                      ...current,
                      trading_mode: 'paper',
                    }))
                  }
                }}
              />
              <p className="field-hint">
                当前IBKR接入使用REST轮询，支持美元美股/ETF、市价、限价和Bracket。移动止损与自动现金归集暂不启用。网关会话失效后需重新登录。
              </p>
            </>
          )}
          {target.broker === 'alpaca' && (
            <p className="field-hint">
              保存为当前券商后，在下方填写或更新 Alpaca Paper 密钥。
            </p>
          )}
          {stagedSwitchToPaper && (
            <Callout variant="warning" role="status">
              <AlertTriangle
                size={15}
                style={{
                  display: 'inline',
                  verticalAlign: 'middle',
                  marginRight: 6,
                }}
              />
              已暂存切换为模拟环境，点击“保存券商与账户”后生效；若需连接模拟账户，请清空或替换为模拟账户
              ID。
            </Callout>
          )}
          {((error && !paperConfirmOpen) || config.error) && (
            <div role="alert" className="form-error">
              {error || '无法读取券商配置，请刷新重试'}
            </div>
          )}
          {notice && (
            <Callout variant="success" role="status">
              {notice}
            </Callout>
          )}
          <div className="settings-actions">
            <Button
              disabled={
                save.isPending || requestLive.isPending || Boolean(config.error)
              }
              onClick={submit}
            >
              <ShieldCheck size={15} />
              {save.isPending ? '正在验证连接...' : '保存券商与账户'}
            </Button>
          </div>
        </div>
        <Modal
          open={modalOpen}
          onClose={resetConsent}
          title="启用 IBKR 真实交易账户"
          icon={<AlertTriangle size={20} color="#ff5a65" />}
          headerRight={<Badge tone="danger">IBKR 真实账户</Badge>}
          tone="danger"
          size="lg"
          dismissible={!save.isPending}
          initialFocusRef={input}
          footer={
            <>
              <Button
                type="button"
                variant="ghost"
                disabled={save.isPending}
                onClick={resetConsent}
              >
                取消
              </Button>
              <Button
                type="button"
                variant="danger"
                className="modal-confirm-danger"
                disabled={
                  confirmation !== '我同意并确认' ||
                  !challenge ||
                  save.isPending
                }
                onClick={() => {
                  if (pendingTargetRef.current && challenge) {
                    save.mutate({
                      ...pendingTargetRef.current,
                      confirmation_text: confirmation,
                      challenge_token: challenge.challenge_token,
                    })
                  }
                }}
              >
                {save.isPending ? '正在核验账户...' : '确认启用真实账户'}
              </Button>
            </>
          }
        >
          <div className="modal-scope-grid">
            <div className="modal-scope-tile">
              <span className="modal-scope-label">目标账户</span>
              <strong className="modal-scope-value">
                {pendingTarget?.ibkr_account_id}
              </strong>
            </div>
            <div className="modal-scope-tile">
              <span className="modal-scope-label">交易模式</span>
              <strong className="modal-scope-value">IBKR 真实资金交易</strong>
            </div>
          </div>
          <div className="danger-callout modal-impact-box">
            {challenge?.disclaimer || '正在加载风险说明...'}
          </div>
          <Field label="请输入“我同意并确认”">
            <input
              ref={input}
              aria-label="请输入我同意并确认"
              autoComplete="off"
              disabled={save.isPending}
              value={confirmation}
              onChange={(e) => setConfirmation(e.target.value)}
            />
          </Field>
          <p className="field-hint">
            本次确认仅用于上述账户和当前连接配置，切换模拟账户后不能复用。
          </p>
        </Modal>
        <ConfirmDialog
          open={paperConfirmOpen}
          onClose={() => {
            if (!save.isPending) {
              setPaperConfirmOpen(false)
              setPaperConfirmError('')
              setError('')
            }
          }}
          onConfirm={confirmPaperSwitch}
          tier="standard"
          tone="warning"
          title="确认切换为模拟环境"
          badge={{ label: 'IBKR 真实账户', tone: 'danger' }}
          description="保存后将撤销 IBKR 真实账户授权，交易引擎保持暂停；若需连接模拟账户，请清空或替换为模拟账户 ID。"
          scopeItems={[
            {
              label: '当前账户',
              value: config.data?.ibkr_account_id
                ? `${config.data.ibkr_account_id}（真实账户）`
                : 'IBKR 真实账户',
            },
            {
              label: '切换后模式',
              value:
                target.broker === 'alpaca'
                  ? 'Alpaca 模拟环境（引擎保持暂停）'
                  : 'IBKR 模拟环境（引擎保持暂停）',
            },
          ]}
          confirmLabel="确认切换并保存"
          pendingLabel="正在验证连接..."
          pending={save.isPending}
          error={paperConfirmError}
        />
      </Card>
      {config.data && (
        <MarketDataSourcePanel
          broker={config.data.broker}
          configuredSource={config.data.market_data_source || 'alpaca'}
        />
      )}
    </>
  )
}
