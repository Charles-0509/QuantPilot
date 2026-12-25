import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  CheckCircle2,
  Copy,
  Lock,
  Microscope,
  Play,
  RefreshCw,
  Sparkles,
} from 'lucide-react'
import { api, formatTime, money, number } from '../api'
import type { ResearchStudy, Strategy } from '../types'
import { shanghaiDateOffset } from '../time'
import { Badge, Button, Callout, Card, Empty, ErrorPanel, Field } from './UI'
import ConfirmDialog from './ConfirmDialog'

const STUDY_PAGE_SIZE = 6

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
  const [studyStrategyFilter, setStudyStrategyFilter] = useState('all')
  const [studyStatusFilter, setStudyStatusFilter] = useState('all')
  const [studyPage, setStudyPage] = useState(0)
  const [appliedStrategy, setAppliedStrategy] = useState<{
    id: string
    name: string
    cloned: boolean
  } | null>(null)
  const [confirmAction, setConfirmAction] = useState<
    | { kind: 'evaluate' }
    | { kind: 'freeze'; trialId: string; label: string }
    | { kind: 'apply_frozen' }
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
  const applyFrozen = useMutation({
    mutationFn: async () => {
      if (!data) {
        throw new Error('请先选择一项已评估的研究')
      }
      const frozenDefinition =
        data.frozen_definition ??
        (
          await api<ResearchStudy>(
            `/api/research/studies/${data.id}?include_frozen=1`,
          )
        ).frozen_definition
      if (!frozenDefinition) {
        throw new Error('该研究缺少可应用的冻结参数定义')
      }
      const target = strategies.find((item) => item.id === data.strategy_id)
      if (!target) {
        throw new Error('原策略已不存在，无法应用冻结参数')
      }
      if (target.is_template) {
        const cloned = await api<Strategy>(
          `/api/strategies/${target.id}/clone`,
          { method: 'POST' },
        )
        const updated = await api<Strategy>(`/api/strategies/${cloned.id}`, {
          method: 'PUT',
          body: JSON.stringify({
            definition: {
              ...frozenDefinition,
              name: cloned.name,
            },
          }),
        })
        return { strategy: updated, cloned: true }
      }
      const updated = await api<Strategy>(`/api/strategies/${target.id}`, {
        method: 'PUT',
        body: JSON.stringify({
          definition: {
            ...frozenDefinition,
            name: target.name,
          },
        }),
      })
      return { strategy: updated, cloned: false }
    },
    onSuccess: ({ strategy: updated, cloned }) => {
      client.invalidateQueries({ queryKey: ['strategies'] })
      client.invalidateQueries({ queryKey: ['strategy', updated.id] })
      setAppliedStrategy({ id: updated.id, name: updated.name, cloned })
      onSelectStrategy?.(updated.id)
    },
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
  const names = useMemo(
    () => new Map(strategies.map((item) => [item.id, item.name])),
    [strategies],
  )
  const allStudies = useMemo(() => list.data ?? [], [list.data])
  const studyStrategyOptions = useMemo(() => {
    const ids = Array.from(new Set(allStudies.map((item) => item.strategy_id)))
    return ids.map((id) => ({ id, name: names.get(id) || id }))
  }, [allStudies, names])
  const filteredStudies = useMemo(
    () =>
      allStudies.filter((item) => {
        if (
          studyStrategyFilter !== 'all' &&
          item.strategy_id !== studyStrategyFilter
        )
          return false
        if (studyStatusFilter !== 'all' && item.status !== studyStatusFilter)
          return false
        return true
      }),
    [allStudies, studyStatusFilter, studyStrategyFilter],
  )
  const studyPageCount = Math.max(
    1,
    Math.ceil(filteredStudies.length / STUDY_PAGE_SIZE),
  )
  const safeStudyPage = Math.min(studyPage, studyPageCount - 1)
  const visibleStudies = filteredStudies.slice(
    safeStudyPage * STUDY_PAGE_SIZE,
    (safeStudyPage + 1) * STUDY_PAGE_SIZE,
  )
  const dataTargetStrategy = data
    ? strategies.find((item) => item.id === data.strategy_id)
    : undefined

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
      {allStudies.length ? (
        <div style={{ padding: '0 16px 12px' }}>
          <div className="research-list-toolbar">
            <select
              aria-label="按策略筛选研究"
              className="table-toolbar-select"
              value={studyStrategyFilter}
              onChange={(event) => {
                setStudyStrategyFilter(event.target.value)
                setStudyPage(0)
              }}
            >
              <option value="all">全部策略</option>
              {studyStrategyOptions.map((option) => (
                <option key={option.id} value={option.id}>
                  {option.name}
                </option>
              ))}
            </select>
            <select
              aria-label="按状态筛选研究"
              className="table-toolbar-select"
              value={studyStatusFilter}
              onChange={(event) => {
                setStudyStatusFilter(event.target.value)
                setStudyPage(0)
              }}
            >
              <option value="all">全部状态</option>
              <option value="evaluated">已完成样本外评估</option>
              <option value="frozen">参数已冻结</option>
              <option value="exploring">训练期探索中</option>
              <option value="failed">失败</option>
            </select>
            <span className="table-toolbar-summary">
              共 {filteredStudies.length} 项研究
            </span>
          </div>
          {visibleStudies.length ? (
            <>
              <div className="backtest-history-list" style={{ padding: 0 }}>
                {visibleStudies.map((item) => (
                  <button
                    type="button"
                    key={item.id}
                    className={`backtest-history-item research-study-item ${item.id === effectiveActiveId ? 'active' : ''}`}
                    onClick={() => {
                      setActiveId(item.id)
                      setAppliedStrategy(null)
                    }}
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
              {studyPageCount > 1 && (
                <div className="table-pagination">
                  <Button
                    variant="ghost"
                    disabled={safeStudyPage === 0}
                    onClick={() =>
                      setStudyPage((page) => Math.max(0, page - 1))
                    }
                  >
                    上一页
                  </Button>
                  <span>
                    第 {safeStudyPage + 1} / {studyPageCount} 页 · 共{' '}
                    {filteredStudies.length} 项
                  </span>
                  <Button
                    variant="ghost"
                    disabled={safeStudyPage + 1 >= studyPageCount}
                    onClick={() =>
                      setStudyPage((page) =>
                        Math.min(studyPageCount - 1, page + 1),
                      )
                    }
                  >
                    下一页
                  </Button>
                </div>
              )}
            </>
          ) : (
            <Empty
              title="没有符合筛选条件的研究"
              detail="请调整策略或状态筛选。"
            />
          )}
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
            {data.status === 'evaluated' &&
              (data.frozen_trial_id || data.frozen_definition) && (
                <Button
                  variant="primary"
                  disabled={applyFrozen.isPending || !dataTargetStrategy}
                  onClick={() => {
                    setDialogError('')
                    setConfirmAction({ kind: 'apply_frozen' })
                  }}
                >
                  {dataTargetStrategy?.is_template ? (
                    <Copy size={14} />
                  ) : (
                    <CheckCircle2 size={14} />
                  )}
                  {dataTargetStrategy?.is_template
                    ? '复制模板并应用冻结参数'
                    : '应用冻结参数'}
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
          {appliedStrategy && (
            <Callout variant="success">
              {appliedStrategy.cloned
                ? `已从模板复制并应用冻结参数到新策略「${appliedStrategy.name}」。`
                : `已将冻结参数应用到策略「${appliedStrategy.name}」。`}{' '}
              <Link
                className="strategy-inline-link"
                to={`/strategies/${appliedStrategy.id}`}
              >
                打开策略编辑器 →
              </Link>
            </Callout>
          )}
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
          if (
            !evaluate.isPending &&
            !freeze.isPending &&
            !applyFrozen.isPending
          ) {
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
          } else if (confirmAction.kind === 'freeze') {
            freeze.mutate(confirmAction.trialId, {
              onSuccess: () => setConfirmAction(null),
              onError: (err) =>
                setDialogError(
                  (err as Error).message || '参数冻结失败，请稍后重试',
                ),
            })
          } else {
            applyFrozen.mutate(undefined, {
              onSuccess: () => setConfirmAction(null),
              onError: (err) =>
                setDialogError(
                  (err as Error).message || '应用冻结参数失败，请稍后重试',
                ),
            })
          }
        }}
        tier="standard"
        tone="warning"
        title={
          confirmAction?.kind === 'evaluate'
            ? '确认运行样本外检验'
            : confirmAction?.kind === 'apply_frozen'
              ? dataTargetStrategy?.is_template
                ? '内置模板不可直接修改 · 复制并应用参数'
                : '确认应用冻结研究参数'
              : '确认冻结训练期参数'
        }
        description={
          confirmAction?.kind === 'evaluate'
            ? '样本外区间只能评估一次，运行后将无法再调整或探索训练期参数。确认立即运行吗？'
            : confirmAction?.kind === 'apply_frozen'
              ? dataTargetStrategy?.is_template
                ? `策略「${dataTargetStrategy.name}」为内置模板，系统拒绝直接覆盖模板。确认后将先复制一份新的自定义策略，再把本次研究的冻结参数写入该副本。`
                : `确认将本次样本外评估通过的冻结参数写入策略「${dataTargetStrategy?.name || '目标策略'}」？系统将创建新版本并保留历史版本记录。`
              : `冻结“${confirmAction?.kind === 'freeze' ? confirmAction.label : ''}”后将不能再在训练期新增试验，下一步只能执行一次性样本外检验。确认冻结这组参数吗？`
        }
        scopeItems={
          confirmAction?.kind === 'apply_frozen' && dataTargetStrategy
            ? [
                {
                  label: '目标策略',
                  value: `${dataTargetStrategy.name}${dataTargetStrategy.is_template ? '（内置模板）' : ''}`,
                },
                {
                  label: '执行方式',
                  value: dataTargetStrategy.is_template
                    ? '先复制模板，再写入冻结参数'
                    : `覆盖更新至 v${dataTargetStrategy.version + 1}`,
                },
              ]
            : undefined
        }
        confirmLabel={
          confirmAction?.kind === 'evaluate'
            ? '确认运行样本外检验'
            : confirmAction?.kind === 'apply_frozen'
              ? dataTargetStrategy?.is_template
                ? '复制模板并应用参数'
                : '确认应用冻结参数'
              : '确认冻结参数'
        }
        pendingLabel={
          confirmAction?.kind === 'evaluate'
            ? '正在提交评估...'
            : confirmAction?.kind === 'apply_frozen'
              ? '正在应用参数...'
              : '正在冻结...'
        }
        pending={
          evaluate.isPending || freeze.isPending || applyFrozen.isPending
        }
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
