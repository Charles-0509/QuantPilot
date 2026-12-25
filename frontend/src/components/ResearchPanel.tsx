import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Lock, Microscope, Play, RefreshCw, Sparkles } from 'lucide-react'
import { api, formatTime, money, number } from '../api'
import type { ResearchStudy, Strategy } from '../types'
import { shanghaiDateOffset } from '../time'
import { Badge, Button, Card, Empty, ErrorPanel, Field } from './UI'
import ConfirmDialog from './ConfirmDialog'

const STATUS: Record<
  ResearchStudy['status'],
  { label: string; tone: 'info' | 'warning' | 'success' | 'danger' | 'neutral' }
> = {
  preparing: { label: '正在冻结行情快照', tone: 'info' },
  exploring: { label: '训练期探索中', tone: 'info' },
  training: { label: '正在计算训练期试验', tone: 'info' },
  frozen: { label: '参数已冻结', tone: 'warning' },
  evaluating: { label: '样本外评估中', tone: 'info' },
  evaluated: { label: '已完成样本外评估', tone: 'success' },
  failed: { label: '失败', tone: 'danger' },
}

function pct(value: unknown) {
  return value == null ? '—' : `${number(Number(value))}%`
}

export default function ResearchPanel({
  strategies,
  selectedStrategyId,
  onSelectStrategy,
}: {
  strategies: Strategy[]
  selectedStrategyId?: string
  onSelectStrategy?: (id: string) => void
}) {
  const client = useQueryClient()
  const usable = strategies.filter(
    (item) => item.definition.instrument !== 'option',
  )
  const [localStrategyId, setLocalStrategyId] = useState('')
  const [trainStart, setTrainStart] = useState(shanghaiDateOffset(-365 * 3))
  const [trainEnd, setTrainEnd] = useState(shanghaiDateOffset(-365))
  const [oosEnd, setOosEnd] = useState(shanghaiDateOffset(-1))
  const [activeId, setActiveId] = useState('')
  const [confirmAction, setConfirmAction] = useState<
    | { kind: 'evaluate' }
    | { kind: 'freeze'; trialId: string; label: string }
    | null
  >(null)
  const [dialogError, setDialogError] = useState('')
  const synced = Boolean(
    selectedStrategyId && usable.some((item) => item.id === selectedStrategyId),
  )
  const strategyId = synced
    ? selectedStrategyId!
    : usable.some((item) => item.id === localStrategyId)
      ? localStrategyId
      : usable[0]?.id || ''
  const list = useQuery({
    queryKey: ['research'],
    queryFn: () => api<ResearchStudy[]>('/api/research/studies'),
    refetchInterval: (query) =>
      query.state.data?.some((item) =>
        ['preparing', 'training', 'evaluating'].includes(item.status),
      )
        ? 3000
        : false,
  })
  const effectiveActiveId = activeId || list.data?.[0]?.id || ''
  const study = useQuery({
    queryKey: ['research', effectiveActiveId],
    queryFn: () =>
      api<ResearchStudy>(`/api/research/studies/${effectiveActiveId}`),
    enabled: Boolean(effectiveActiveId),
    refetchInterval: (query) =>
      ['preparing', 'training', 'evaluating'].includes(
        query.state.data?.status || '',
      )
        ? 1500
        : false,
  })
  const refresh = () => {
    client.invalidateQueries({ queryKey: ['research'] })
  }
  const create = useMutation({
    mutationFn: () =>
      api<ResearchStudy>('/api/research/studies', {
        method: 'POST',
        body: JSON.stringify({
          strategy_id: strategyId,
          train_start: new Date(`${trainStart}T00:00:00Z`).toISOString(),
          train_end: new Date(`${trainEnd}T00:00:00Z`).toISOString(),
          oos_end: new Date(`${oosEnd}T23:59:59Z`).toISOString(),
        }),
      }),
    onSuccess: (created) => {
      setActiveId(created.id)
      refresh()
    },
  })
  const neighbors = useMutation({
    mutationFn: () =>
      api(`/api/research/studies/${effectiveActiveId}/trials`, {
        method: 'POST',
        body: JSON.stringify({ mode: 'neighbors' }),
      }),
    onSuccess: refresh,
  })
  const freeze = useMutation({
    mutationFn: (trialId: string) =>
      api(`/api/research/studies/${effectiveActiveId}/freeze`, {
        method: 'POST',
        body: JSON.stringify({ trial_id: trialId }),
      }),
    onSuccess: refresh,
  })
  const evaluate = useMutation({
    mutationFn: () =>
      api(`/api/research/studies/${effectiveActiveId}/evaluate`, {
        method: 'POST',
      }),
    onSuccess: refresh,
  })
  const data = study.data
  const error =
    create.error ||
    neighbors.error ||
    freeze.error ||
    evaluate.error ||
    list.error ||
    study.error
  const handleRetry = () => {
    if (create.error) create.reset()
    if (neighbors.error) neighbors.reset()
    if (freeze.error) freeze.reset()
    if (evaluate.error) evaluate.reset()
    if (list.error) void list.refetch()
    if (study.error) void study.refetch()
  }
  const names = new Map(strategies.map((item) => [item.id, item.name]))

  const activeStrategy = usable.find((item) => item.id === strategyId)

  return (
    <Card id="oos-section">
      <div className="card-header">
        <div>
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: 10,
              flexWrap: 'wrap',
            }}
          >
            <h2>样本外检验</h2>
            {synced && activeStrategy && (
              <Badge tone="info">
                <RefreshCw size={11} />
                已同步当前策略：{activeStrategy.name}
              </Badge>
            )}
          </div>
          <p>
            先只在训练期调参（所有试验都保留），冻结参数后才能对样本外区间运行一次
          </p>
        </div>
        <Microscope size={18} color="#a775ff" />
      </div>
      <div className="form-section">
        <div className="backtest-form-grid">
          <Field label="策略">
            <select
              aria-label="研究策略"
              value={strategyId}
              onChange={(e) => {
                setLocalStrategyId(e.target.value)
                onSelectStrategy?.(e.target.value)
              }}
            >
              {usable.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name}
                </option>
              ))}
            </select>
          </Field>
          <Field label="训练开始">
            <input
              type="date"
              aria-label="训练开始"
              value={trainStart}
              onChange={(e) => setTrainStart(e.target.value)}
            />
          </Field>
          <Field label="训练结束（样本外开始）">
            <input
              type="date"
              aria-label="训练结束"
              value={trainEnd}
              onChange={(e) => setTrainEnd(e.target.value)}
            />
          </Field>
          <Field label="样本外结束">
            <input
              type="date"
              aria-label="样本外结束"
              value={oosEnd}
              onChange={(e) => setOosEnd(e.target.value)}
            />
          </Field>
          <div className="backtest-submit">
            <Button
              disabled={
                !strategyId ||
                !(trainStart < trainEnd && trainEnd < oosEnd) ||
                create.isPending
              }
              onClick={() => create.mutate()}
            >
              <Play size={15} />
              新建研究
            </Button>
          </div>
        </div>
        {error && (
          <ErrorPanel
            error={error}
            onRetry={handleRetry}
            retrying={list.isFetching || study.isFetching}
          />
        )}
      </div>
      {list.data?.length ? (
        <div
          className="backtest-history-list"
          style={{ padding: '0 16px 12px' }}
        >
          {list.data.slice(0, 6).map((item) => (
            <button
              type="button"
              key={item.id}
              className={`backtest-history-item ${item.id === activeId ? 'active' : ''}`}
              onClick={() => setActiveId(item.id)}
            >
              <span>
                <Badge tone={STATUS[item.status].tone}>
                  {STATUS[item.status].label}
                </Badge>
              </span>
              <span>
                <strong>{names.get(item.strategy_id) || '策略'}</strong>
                <small>
                  训练 {item.train_start.slice(0, 10)} →{' '}
                  {item.train_end.slice(0, 10)} · 样本外至{' '}
                  {item.oos_end.slice(0, 10)} · {item.trial_count} 次试验
                </small>
              </span>
              <span />
            </button>
          ))}
        </div>
      ) : (
        <Empty
          title="还没有样本外研究"
          detail="选择策略和三个日期，系统会冻结整段行情快照，后续所有试验都基于同一份数据。"
        />
      )}
      {data && (
        <div className="card-pad stack">
          {data.error && <ErrorPanel error={data.error} />}
          <div
            style={{
              display: 'flex',
              gap: 8,
              flexWrap: 'wrap',
              alignItems: 'center',
            }}
          >
            <Badge tone={STATUS[data.status].tone}>
              {STATUS[data.status].label}
            </Badge>
            <span className="field-hint">
              快照{' '}
              {String(data.parameters.dataset_sha256 || '').slice(0, 12) ||
                '生成中'}{' '}
              · 策略版本 {data.strategy_version}
            </span>
            {data.status === 'exploring' && (
              <Button
                variant="secondary"
                disabled={neighbors.isPending}
                onClick={() => neighbors.mutate()}
              >
                <Sparkles size={14} />
                运行邻近参数（训练期）
              </Button>
            )}
            {data.status === 'frozen' && (
              <Button
                disabled={evaluate.isPending}
                onClick={() => {
                  setDialogError('')
                  setConfirmAction({ kind: 'evaluate' })
                }}
              >
                <Lock size={14} />
                运行样本外检验（仅一次）
              </Button>
            )}
            {data.status === 'evaluated' && data.parameters.dataset_sha256 ? (
              <a
                className="field-hint"
                href={`/api/research/studies/${data.id}/artifact`}
              >
                下载研究快照
              </a>
            ) : null}
          </div>
          {data.stability && data.stability.neighbors > 0 && (
            <div
              className={
                data.stability.fragile ? 'danger-callout' : 'warning-callout'
              }
            >
              邻近参数 {data.stability.neighbors} 组：训练期收益{' '}
              {pct(data.stability.neighbor_min_return_pct)} ~{' '}
              {pct(data.stability.neighbor_max_return_pct)}（原始参数{' '}
              {pct(data.stability.base_return_pct)}）， 盈利占比{' '}
              {data.stability.neighbor_profitable_share == null
                ? '—'
                : `${Math.round(data.stability.neighbor_profitable_share * 100)}%`}
              。
              {data.stability.fragile
                ? '参数稍有变化结果就明显变差，可能是过拟合。'
                : ''}
            </div>
          )}
          {data.trials?.length ? (
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>训练期试验</th>
                    <th>总收益</th>
                    <th>最大回撤</th>
                    <th>Sharpe</th>
                    <th>交易</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {data.trials.map((trial) => (
                    <tr
                      key={trial.id}
                      style={{
                        background:
                          trial.id === data.frozen_trial_id
                            ? 'rgba(61,246,222,.06)'
                            : undefined,
                      }}
                    >
                      <td>
                        {trial.label}
                        {trial.id === data.frozen_trial_id && (
                          <div className="field-hint">已冻结</div>
                        )}
                      </td>
                      <td
                        className={
                          Number(trial.metrics.total_return_pct) >= 0
                            ? 'positive'
                            : 'negative'
                        }
                      >
                        {pct(trial.metrics.total_return_pct)}
                      </td>
                      <td>{pct(trial.metrics.max_drawdown_pct)}</td>
                      <td>
                        {trial.metrics.sharpe == null
                          ? '—'
                          : number(trial.metrics.sharpe, 2)}
                      </td>
                      <td>{trial.metrics.trade_count ?? '—'}</td>
                      <td>
                        {data.status === 'exploring' && (
                          <Button
                            variant="ghost"
                            disabled={freeze.isPending}
                            onClick={() => {
                              setDialogError('')
                              setConfirmAction({
                                kind: 'freeze',
                                trialId: trial.id,
                                label: trial.label,
                              })
                            }}
                          >
                            冻结此参数
                          </Button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}
          {data.report && <ResearchReportView report={data.report} />}
        </div>
      )}
      <ConfirmDialog
        open={Boolean(confirmAction)}
        onClose={() => {
          if (!evaluate.isPending && !freeze.isPending) {
            setConfirmAction(null)
            setDialogError('')
          }
        }}
        onConfirm={() => {
          if (!confirmAction) return
          setDialogError('')
          if (confirmAction.kind === 'evaluate') {
            evaluate.mutate(undefined, {
              onSuccess: () => setConfirmAction(null),
              onError: (err) =>
                setDialogError(
                  (err as Error).message || '样本外检验提交失败，请稍后重试',
                ),
            })
          } else {
            freeze.mutate(confirmAction.trialId, {
              onSuccess: () => setConfirmAction(null),
              onError: (err) =>
                setDialogError(
                  (err as Error).message || '参数冻结失败，请稍后重试',
                ),
            })
          }
        }}
        tier="standard"
        tone="warning"
        title={
          confirmAction?.kind === 'evaluate'
            ? '确认运行样本外检验'
            : '确认冻结训练期参数'
        }
        description={
          confirmAction?.kind === 'evaluate'
            ? '样本外区间只能评估一次，运行后将无法再调整或探索训练期参数。确认立即运行吗？'
            : `冻结“${confirmAction?.kind === 'freeze' ? confirmAction.label : ''}”后将不能再在训练期新增试验，下一步只能执行一次性样本外检验。确认冻结这组参数吗？`
        }
        confirmLabel={
          confirmAction?.kind === 'evaluate'
            ? '确认运行样本外检验'
            : '确认冻结参数'
        }
        pendingLabel={
          confirmAction?.kind === 'evaluate' ? '正在提交评估...' : '正在冻结...'
        }
        pending={evaluate.isPending || freeze.isPending}
        error={dialogError}
      />
    </Card>
  )
}

function ResearchReportView({
  report,
}: {
  report: NonNullable<ResearchStudy['report']>
}) {
  const answers = report.breakdown.answers
  const kind = report.breakdown.concentration_basis === 'loss' ? '亏损' : '盈利'
  const questions: Array<[keyof typeof answers, string]> = [
    ['single_symbol', `${kind}是否主要来自一只股票？`],
    ['single_year', `${kind}是否主要来自一个年份？`],
    ['ambiguous_trades', '是否依赖成交顺序不明的交易？'],
  ]
  return (
    <div className="stack">
      <h3>样本外报告 · {formatTime(report.evaluated_at)}</h3>
      <p>
        训练期收益 {pct(report.train?.total_return_pct)} → 样本外收益{' '}
        {pct(report.out_of_sample.total_return_pct)}，样本外最大回撤{' '}
        {pct(report.out_of_sample.max_drawdown_pct)}，
        {report.out_of_sample.trade_count ?? 0} 笔交易。选参过程共{' '}
        {report.trial_count} 次试验。
      </p>
      <div className="answer-grid">
        {questions.map(([key, question]) => (
          <div className="answer-card" key={key}>
            <strong>{question}</strong>
            {answers[key].answer == null ? (
              <Badge tone="neutral">不足以判断</Badge>
            ) : (
              <Badge tone={answers[key].answer ? 'danger' : 'success'}>
                {answers[key].answer ? '是' : '否'}
              </Badge>
            )}
            <p className="field-hint">{answers[key].detail}</p>
          </div>
        ))}
      </div>
      {report.breakdown.top5_trades_share != null && (
        <p className="field-hint">
          {kind}最多的 {report.breakdown.top_trade_count ?? 5} 笔交易占
          {report.breakdown.concentration_basis
            ? `所有${kind}交易合计金额`
            : '总盈亏'}
          的 {Math.round(report.breakdown.top5_trades_share * 100)}%。
        </p>
      )}
      <div className="table-scroll">
        <table className="data-table">
          <thead>
            <tr>
              <th>成本压力</th>
              <th>滑点</th>
              <th>额外佣金</th>
              <th>总收益</th>
              <th>最大回撤</th>
            </tr>
          </thead>
          <tbody>
            {report.stress.map((row) => (
              <tr key={row.label}>
                <td>{row.label}</td>
                <td>{number(row.slippage_bps)} bps</td>
                <td>{money(row.extra_commission)}</td>
                <td
                  className={
                    Number(row.total_return_pct) >= 0 ? 'positive' : 'negative'
                  }
                >
                  {pct(row.total_return_pct)}
                </td>
                <td>{pct(row.max_drawdown_pct)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="two-column">
        <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                <th>年份</th>
                <th>策略</th>
                <th>基准</th>
                <th>超额</th>
              </tr>
            </thead>
            <tbody>
              {report.breakdown.years.map((row) => (
                <tr key={row.year}>
                  <td>{row.year}</td>
                  <td>{pct(row.return_pct)}</td>
                  <td>{pct(row.benchmark_pct)}</td>
                  <td
                    className={
                      Number(row.excess_pct) >= 0 ? 'positive' : 'negative'
                    }
                  >
                    {pct(row.excess_pct)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                <th>标的</th>
                <th>盈亏</th>
                <th>占比</th>
                <th>买入持有</th>
                <th>超额贡献</th>
              </tr>
            </thead>
            <tbody>
              {report.breakdown.symbols.map((row) => (
                <tr key={row.symbol}>
                  <td className="symbol-cell">{row.symbol}</td>
                  <td className={row.pnl >= 0 ? 'positive' : 'negative'}>
                    {money(row.pnl)}
                  </td>
                  <td>
                    {row.share_of_pnl == null
                      ? '—'
                      : `${Math.round(row.share_of_pnl * 100)}%`}
                  </td>
                  <td>{pct(row.buy_hold_pct)}</td>
                  <td>
                    {row.excess_contribution_pct == null
                      ? '—'
                      : `${number(row.excess_contribution_pct, 3)} 个百分点`}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
      <p className="field-hint">
        {report.breakdown.annual_basis === 'mark_to_market'
          ? '年度收益按年末盯市净值计算，含跨年浮动盈亏。超额贡献为标的盈亏占初始资金的比例减去该标的在等权买入持有组合中的收益贡献。'
          : '此历史报告按平仓年份统计已实现盈亏。'}{' '}
        缺少可比数据时显示“—”。
      </p>
    </div>
  )
}
