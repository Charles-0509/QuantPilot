import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import {
  AlertTriangle,
  Code2,
  FlaskConical,
  LoaderCircle,
  Play,
  RefreshCw,
} from 'lucide-react'
import { Link } from 'react-router-dom'
import { api, number } from '../api'
import { shanghaiDateOffset } from '../time'
import type { DraftBacktestResult, RuleDefinition } from '../types'
import EquityChart from './EquityChart'
import { Badge, Button, Callout, Card, ErrorPanel, Field } from './UI'

export type PreviewTab = 'backtest' | 'json'

const RANGE_PRESETS = [
  { id: '3M', label: '3个月', days: 90 },
  { id: '6M', label: '6个月', days: 180 },
  { id: '1Y', label: '1年', days: 365 },
  { id: '2Y', label: '2年', days: 730 },
] as const

type RangePresetId = (typeof RANGE_PRESETS)[number]['id']

const BENCHMARKS = ['SPY', 'QQQ', 'IWM', 'DIA', 'VTI', 'VOO'] as const

function formatPct(val: unknown): string {
  if (typeof val !== 'number' || Number.isNaN(val)) return '—'
  return `${val >= 0 ? '+' : ''}${val.toFixed(2)}%`
}

function formatRatio(val: unknown): string {
  if (typeof val !== 'number' || Number.isNaN(val)) return '—'
  return number(val, 2)
}

export interface DraftBacktestPanelProps {
  definition: RuleDefinition
  currentSnapshot: string
  brokerConfigured: boolean
  activeTab: PreviewTab
  onTabChange: (tab: PreviewTab) => void
  /** Incrementing nonce to trigger an immediate draft run from parent (header or AI assistant) */
  runNonce: number
  /** Optional override definition for immediate AI draft run before state commit */
  pendingRunDefinition?: RuleDefinition | null
  onPendingRunConsumed?: () => void
  onRunningChange?: (running: boolean) => void
}

export default function DraftBacktestPanel({
  definition,
  currentSnapshot,
  brokerConfigured,
  activeTab,
  onTabChange,
  runNonce,
  pendingRunDefinition,
  onPendingRunConsumed,
  onRunningChange,
}: DraftBacktestPanelProps) {
  const [rangePreset, setRangePreset] = useState<RangePresetId>('6M')
  const [benchmark, setBenchmark] = useState<string>('SPY')
  const [initialCash, setInitialCash] = useState<number>(100_000)
  const [activeDraftId, setActiveDraftId] = useState<string | null>(null)
  const [lastRunSnapshot, setLastRunSnapshot] = useState<string | null>(null)
  const lastHandledNonceRef = useRef(0)

  const startDraft = useMutation({
    mutationFn: (overrideDef?: RuleDefinition) => {
      const defToRun = overrideDef ?? definition
      const preset =
        RANGE_PRESETS.find((item) => item.id === rangePreset) ??
        RANGE_PRESETS[1]
      const endDate = shanghaiDateOffset(0)
      const startDate = shanghaiDateOffset(-preset.days)
      return api<DraftBacktestResult>('/api/backtests/draft', {
        method: 'POST',
        body: JSON.stringify({
          definition: defToRun,
          start: `${startDate}T00:00:00Z`,
          end: `${endDate}T23:59:59Z`,
          initial_cash: initialCash,
          benchmark,
        }),
      })
    },
    onSuccess: (created, overrideDef) => {
      setActiveDraftId(created.id)
      const snap = overrideDef
        ? JSON.stringify({ ...overrideDef, symbols: overrideDef.symbols })
        : currentSnapshot
      setLastRunSnapshot(snap)
      onTabChange('backtest')
    },
  })

  const draftQuery = useQuery({
    queryKey: ['draft-backtest', activeDraftId],
    queryFn: () =>
      api<DraftBacktestResult>(`/api/backtests/draft/${activeDraftId}`),
    enabled: Boolean(activeDraftId),
    retry: false,
    refetchInterval: (query) => {
      const status = query.state.data?.status
      if (!status || status === 'queued' || status === 'running') {
        return 1500
      }
      return false
    },
  })

  const result = draftQuery.data
  const isRunning =
    startDraft.isPending ||
    Boolean(
      activeDraftId &&
      (!result || result.status === 'queued' || result.status === 'running'),
    )

  useEffect(() => {
    onRunningChange?.(isRunning)
  }, [isRunning, onRunningChange])

  useEffect(() => {
    if (runNonce > 0 && runNonce !== lastHandledNonceRef.current) {
      lastHandledNonceRef.current = runNonce
      if (brokerConfigured) {
        onTabChange('backtest')
        startDraft.mutate(pendingRunDefinition ?? undefined)
        onPendingRunConsumed?.()
      } else {
        onTabChange('backtest')
        onPendingRunConsumed?.()
      }
    }
  }, [
    runNonce,
    brokerConfigured,
    pendingRunDefinition,
    onPendingRunConsumed,
    onTabChange,
    startDraft,
  ])

  const isStale = Boolean(
    lastRunSnapshot &&
    lastRunSnapshot !== currentSnapshot &&
    result &&
    result.status === 'completed',
  )

  const metrics = result?.metrics ?? {}
  const totalReturn = metrics.total_return_pct
  const maxDrawdown = metrics.max_drawdown_pct
  const sharpe = metrics.sharpe
  const winRate = metrics.win_rate_pct

  return (
    <Card
      className="draft-preview-sidebar-card"
      data-testid="draft-preview-panel"
    >
      <div
        className="draft-sidebar-tabs"
        role="tablist"
        aria-label="草稿预览切换"
      >
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'backtest'}
          className={`draft-sidebar-tab${activeTab === 'backtest' ? ' active' : ''}`}
          onClick={() => onTabChange('backtest')}
        >
          <FlaskConical size={14} aria-hidden="true" />
          <span>草稿回测</span>
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'json'}
          className={`draft-sidebar-tab${activeTab === 'json' ? ' active' : ''}`}
          onClick={() => onTabChange('json')}
        >
          <Code2 size={14} aria-hidden="true" />
          <span>规则 JSON</span>
        </button>
      </div>

      {activeTab === 'json' ? (
        <div className="draft-sidebar-body">
          <p className="field-hint" style={{ marginTop: 0 }}>
            实时同步当前表单的 RuleDefinition v1 结构，保存前不会修改线上策略。
          </p>
          <pre className="json-preview">
            {JSON.stringify(definition, null, 2)}
          </pre>
        </div>
      ) : (
        <div className="draft-sidebar-body stack">
          {!brokerConfigured && (
            <Callout variant="warning">
              <span>
                尚未配置券商行情连接，暂时无法运行草稿回测。请先前往{' '}
                <Link className="symbol-link" to="/settings">
                  设置页
                </Link>{' '}
                完成券商配置。
              </span>
            </Callout>
          )}

          <div className="draft-backtest-controls">
            <div
              className="draft-backtest-presets"
              role="group"
              aria-label="回测区间"
            >
              {RANGE_PRESETS.map((preset) => (
                <button
                  key={preset.id}
                  type="button"
                  className={`filter-chip${rangePreset === preset.id ? ' active' : ''}`}
                  onClick={() => setRangePreset(preset.id)}
                >
                  {preset.label}
                </button>
              ))}
            </div>
            <div className="draft-backtest-inputs">
              <Field label="基准">
                <select
                  aria-label="草稿回测基准"
                  value={benchmark}
                  onChange={(e) => setBenchmark(e.target.value)}
                >
                  {BENCHMARKS.map((sym) => (
                    <option key={sym} value={sym}>
                      {sym}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="初始资金 (USD)">
                <input
                  aria-label="草稿回测初始资金"
                  type="number"
                  min={1000}
                  step={1000}
                  value={initialCash}
                  onChange={(e) => setInitialCash(Number(e.target.value))}
                />
              </Field>
            </div>
            <Button
              type="button"
              variant="primary"
              disabled={!brokerConfigured || isRunning}
              onClick={() => startDraft.mutate(undefined)}
              style={{ width: '100%' }}
            >
              {isRunning ? (
                <LoaderCircle className="spin" size={14} />
              ) : (
                <Play size={14} />
              )}
              {isRunning ? '正在回测草稿...' : '回测草稿'}
            </Button>
          </div>

          {startDraft.error && (
            <ErrorPanel
              title="无法启动草稿回测"
              error={startDraft.error}
              layout="inline"
            />
          )}

          {draftQuery.error && (
            <ErrorPanel
              title="读取草稿回测状态失败"
              error={draftQuery.error}
              layout="inline"
            />
          )}

          {isRunning && (
            <Callout variant="info" role="status">
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <LoaderCircle className="spin" size={15} />
                <span>
                  {result?.status === 'running'
                    ? '正在拉取历史行情并执行草稿回测...'
                    : '草稿回测已提交，正在排队执行...'}
                </span>
              </div>
            </Callout>
          )}

          {result?.status === 'failed' && (
            <Callout variant="danger" role="alert">
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <AlertTriangle size={15} />
                <span>
                  {result.error || '草稿回测执行失败，请检查规则或区间'}
                </span>
              </div>
            </Callout>
          )}

          {isStale && (
            <Callout
              variant="warning"
              role="status"
              data-testid="draft-backtest-stale"
            >
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  gap: 8,
                  flexWrap: 'wrap',
                }}
              >
                <span>规则已修改，当前预览结果已过期</span>
                <Button
                  type="button"
                  variant="ghost"
                  disabled={!brokerConfigured || isRunning}
                  onClick={() => startDraft.mutate(undefined)}
                >
                  <RefreshCw size={13} />
                  重新回测
                </Button>
              </div>
            </Callout>
          )}

          {result?.status === 'completed' && (
            <>
              <div className="draft-backtest-kpi-grid">
                <div className="metric-item">
                  <span>总收益</span>
                  <strong
                    className={
                      typeof totalReturn === 'number' && totalReturn >= 0
                        ? 'positive'
                        : 'negative'
                    }
                  >
                    {formatPct(totalReturn)}
                  </strong>
                </div>
                <div className="metric-item">
                  <span>最大回撤</span>
                  <strong className="negative">{formatPct(maxDrawdown)}</strong>
                </div>
                <div className="metric-item">
                  <span>Sharpe</span>
                  <strong>{formatRatio(sharpe)}</strong>
                </div>
                <div className="metric-item">
                  <span>胜率</span>
                  <strong>
                    {typeof winRate === 'number' && !Number.isNaN(winRate)
                      ? `${winRate.toFixed(1)}%`
                      : '—'}
                  </strong>
                </div>
              </div>

              <div className="draft-backtest-meta">
                <Badge tone="neutral">成交 {result.trade_count} 笔</Badge>
                <span className="field-hint">
                  临时预览 · 不会写入历史回测记录
                </span>
              </div>

              {result.equity_curve.length > 0 && (
                <div className="draft-backtest-chart">
                  <EquityChart
                    equity={result.equity_curve}
                    benchmark={result.benchmark_curve}
                    benchmarkLabel={String(
                      result.parameters.benchmark || benchmark,
                    )}
                  />
                </div>
              )}

              {result.warnings.length > 0 && (
                <Callout variant="warning">
                  <ul style={{ margin: 0, paddingLeft: 18 }}>
                    {result.warnings.map((warning) => (
                      <li key={warning}>{warning}</li>
                    ))}
                  </ul>
                </Callout>
              )}
            </>
          )}

          {!activeDraftId && !startDraft.error && (
            <p className="field-hint" style={{ margin: 0 }}>
              点击「回测草稿」即可在当前页面快速验证未保存修改或锁定策略的新规则，不会修改线上策略或污染回测历史。
            </p>
          )}
        </div>
      )}
    </Card>
  )
}
