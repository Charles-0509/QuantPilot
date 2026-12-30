import { useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import {
  AlertTriangle,
  Check,
  FlaskConical,
  Info,
  Sparkles,
  X,
} from 'lucide-react'
import { api } from '../api'
import type { AiSettings, RuleDefinition, StrategyDraft } from '../types'
import BrokerSetupGate from './BrokerSetupGate'
import { Badge, Button, Callout, Card, ErrorPanel } from './UI'
import {
  computeStrategyDraftDiff,
  splitDraftWarnings,
} from './strategyDraftDiff'

const AI_DRAFT_TIMEOUT_MS = 95_000

const EXAMPLES = [
  'QQQ 在 15 分钟线上，RSI14 低于 30 且收盘价高于 200 日均线时买入，RSI 回到 55 以上卖出，止损 2%，止盈 5%，每次用 5% 资金。',
  'SPY 日线突破过去 20 天最高收盘价时买入，跌破过去 10 天最低收盘价时卖出，用 ATR 2 倍止损。',
]

type ActiveRequest = {
  controller: AbortController
  canceled: boolean
  timedOut: boolean
}

export default function StrategyAssistant({
  current,
  disabled,
  onDraft,
  onDraftAndBacktest,
  backtestDisabled = false,
}: {
  current: RuleDefinition | null
  disabled?: boolean
  onDraft: (definition: RuleDefinition) => void
  onDraftAndBacktest?: (definition: RuleDefinition) => void
  backtestDisabled?: boolean
}) {
  const [text, setText] = useState('')
  const [stagedDraft, setStagedDraft] = useState<StrategyDraft | null>(null)
  const activeRequestRef = useRef<ActiveRequest | null>(null)

  const settings = useQuery({
    queryKey: ['ai-settings'],
    queryFn: () => api<AiSettings>('/api/ai/settings'),
  })

  const draft = useMutation({
    mutationFn: async (): Promise<StrategyDraft | null> => {
      if (activeRequestRef.current) {
        activeRequestRef.current.canceled = true
        activeRequestRef.current.controller.abort()
      }
      const req: ActiveRequest = {
        controller: new AbortController(),
        canceled: false,
        timedOut: false,
      }
      activeRequestRef.current = req
      const timer = window.setTimeout(() => {
        req.timedOut = true
        req.controller.abort()
      }, AI_DRAFT_TIMEOUT_MS)

      try {
        const result = await api<StrategyDraft>('/api/ai/strategy-draft', {
          method: 'POST',
          body: JSON.stringify({ text, current_definition: current }),
          signal: req.controller.signal,
        })
        if (req.canceled) return null
        return result
      } catch (err) {
        if (req.canceled) {
          return null
        }
        if (req.timedOut) {
          throw new Error(
            'AI 生成策略超时（已超过 95 秒），请简化描述或稍后重试',
            { cause: err },
          )
        }
        throw err
      } finally {
        window.clearTimeout(timer)
        if (activeRequestRef.current === req) {
          activeRequestRef.current = null
        }
      }
    },
    onSuccess: (result) => {
      if (!result) return
      setStagedDraft(result)
    },
  })

  useEffect(() => {
    return () => {
      if (activeRequestRef.current) {
        activeRequestRef.current.canceled = true
        activeRequestRef.current.controller.abort()
        activeRequestRef.current = null
      }
    }
  }, [])

  const handleCancel = () => {
    if (activeRequestRef.current) {
      activeRequestRef.current.canceled = true
      activeRequestRef.current.controller.abort()
      activeRequestRef.current = null
    }
    draft.reset()
  }

  const handleApply = () => {
    if (!stagedDraft) return
    onDraft(stagedDraft.definition)
    setStagedDraft(null)
  }

  const handleDiscard = () => {
    setStagedDraft(null)
  }

  const diffs = useMemo(
    () =>
      stagedDraft
        ? computeStrategyDraftDiff(current, stagedDraft.definition)
        : [],
    [current, stagedDraft],
  )

  const { riskWarnings, advisoryNotes } = useMemo(
    () => splitDraftWarnings(stagedDraft?.warnings ?? []),
    [stagedDraft],
  )

  return (
    <Card style={{ marginBottom: 16 }}>
      <div className="form-section">
        <div className="form-section-title">
          <div>
            <h3>
              <Sparkles
                size={16}
                style={{
                  display: 'inline',
                  verticalAlign: 'middle',
                  marginRight: 6,
                }}
              />
              用自然语言写策略
            </h3>
            <p>
              {current
                ? '当前处于修改模式：AI 将基于现有规则生成草稿，确认后才会覆盖下方表单。'
                : '用中文描述买卖规则，AI 会生成待确认的规则草稿，确认后才会写入下方表单。'}
            </p>
          </div>
          <Badge tone="info">AI DRAFT</Badge>
        </div>
        {settings.data && !settings.data.configured ? (
          <BrokerSetupGate
            variant="banner"
            target="ai"
            description="尚未配置大模型服务。配置接口类型（OpenAI 兼容或 Anthropic）、地址、模型和 API Key 后即可生成策略草稿。"
            actionLabel="前往配置 AI 服务 →"
          />
        ) : (
          <>
            <textarea
              rows={4}
              value={text}
              disabled={disabled || draft.isPending}
              onChange={(event) => setText(event.target.value)}
              placeholder={EXAMPLES[0]}
              style={{ width: '100%' }}
            />
            <div
              style={{
                display: 'flex',
                gap: 8,
                flexWrap: 'wrap',
                marginTop: 8,
                alignItems: 'center',
              }}
            >
              {EXAMPLES.map((example) => (
                <button
                  key={example}
                  type="button"
                  disabled={disabled || draft.isPending}
                  className="badge badge-neutral"
                  style={{
                    cursor:
                      disabled || draft.isPending ? 'not-allowed' : 'pointer',
                    border: 'none',
                    opacity: disabled || draft.isPending ? 0.5 : 1,
                  }}
                  onClick={() => setText(example)}
                >
                  示例：{example.slice(0, 18)}…
                </button>
              ))}
              <div
                style={{
                  marginLeft: 'auto',
                  display: 'flex',
                  gap: 8,
                  alignItems: 'center',
                }}
              >
                {draft.isPending && (
                  <Button type="button" variant="ghost" onClick={handleCancel}>
                    <X size={14} />
                    取消生成
                  </Button>
                )}
                <Button
                  type="button"
                  disabled={
                    disabled || draft.isPending || text.trim().length < 4
                  }
                  onClick={() => draft.mutate()}
                >
                  <Sparkles size={14} />
                  {draft.isPending
                    ? '正在生成（约 10–60 秒）'
                    : current
                      ? '按描述修改策略'
                      : '生成策略草稿'}
                </Button>
              </div>
            </div>
          </>
        )}
        {draft.error && (
          <div style={{ marginTop: 12 }}>
            <ErrorPanel error={draft.error} />
          </div>
        )}
        {stagedDraft && (
          <div className="draft-preview-card" data-testid="ai-draft-preview">
            <div className="draft-preview-header">
              <div className="draft-preview-title">
                <span className="draft-preview-dot" aria-hidden="true" />
                <strong>待确认的 AI 草稿（尚未覆盖下方表单）</strong>
              </div>
              <span className="draft-preview-count">
                {diffs.length > 0
                  ? `${diffs.length} 项规则变更`
                  : '未检测到字段变更'}
              </span>
            </div>

            {diffs.length > 0 ? (
              <div className="draft-preview-table-wrap">
                <table className="draft-preview-table">
                  <thead>
                    <tr>
                      <th>字段</th>
                      <th>当前设置</th>
                      <th className="draft-preview-proposed-head">AI 建议</th>
                    </tr>
                  </thead>
                  <tbody>
                    {diffs.map((item) => (
                      <tr key={item.field}>
                        <td className="draft-preview-field">{item.label}</td>
                        <td className="draft-preview-before">{item.before}</td>
                        <td className="draft-preview-after">{item.after}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <Callout variant="info">
                AI 返回的草稿与当前编辑器配置一致，没有需要变更的规则字段。
              </Callout>
            )}

            {(stagedDraft.explanation ||
              stagedDraft.assumptions.length > 0) && (
              <div className="draft-preview-callouts">
                {stagedDraft.explanation && (
                  <Callout variant="info" style={{ whiteSpace: 'pre-wrap' }}>
                    <div className="draft-callout-title">
                      <Info size={14} />
                      <strong>AI 的理解</strong>
                    </div>
                    <div>{stagedDraft.explanation}</div>
                  </Callout>
                )}
                {stagedDraft.assumptions.length > 0 && (
                  <Callout variant="warning">
                    <div className="draft-callout-title">
                      <AlertTriangle size={14} />
                      <strong>AI 替你做的假设（请确认）</strong>
                    </div>
                    <ul>
                      {stagedDraft.assumptions.map((item) => (
                        <li key={item}>{item}</li>
                      ))}
                    </ul>
                  </Callout>
                )}
              </div>
            )}

            {riskWarnings.length > 0 && (
              <Callout variant="danger">
                <div className="draft-callout-title">
                  <AlertTriangle size={14} />
                  <strong>风险提示</strong>
                </div>
                <ul>
                  {riskWarnings.map((item) => (
                    <li key={item}>{item}</li>
                  ))}
                </ul>
              </Callout>
            )}

            {advisoryNotes.length > 0 && (
              <Callout variant="info">
                <div className="draft-callout-title">
                  <Info size={14} />
                  <strong>使用提示</strong>
                </div>
                <ul>
                  {advisoryNotes.map((item) => (
                    <li key={item}>{item}</li>
                  ))}
                </ul>
              </Callout>
            )}

            <div className="draft-preview-actions">
              <Button
                type="button"
                variant="ghost"
                disabled={disabled}
                onClick={handleDiscard}
              >
                放弃草稿
              </Button>
              {onDraftAndBacktest && (
                <Button
                  type="button"
                  variant="secondary"
                  disabled={disabled || backtestDisabled}
                  onClick={() => {
                    if (!stagedDraft) return
                    onDraftAndBacktest(stagedDraft.definition)
                    setStagedDraft(null)
                  }}
                >
                  <FlaskConical size={14} />
                  应用并回测
                </Button>
              )}
              <Button type="button" disabled={disabled} onClick={handleApply}>
                <Check size={14} />
                应用到编辑器
              </Button>
            </div>
          </div>
        )}
      </div>
    </Card>
  )
}
