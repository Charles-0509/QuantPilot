import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api, formatTime, money, number } from '../api'
import { actionLabel, backtestStatusLabel, signalStatusLabel } from '../labels'
import type {
  BacktestDecision,
  FeedComparison,
  PaperComparison,
  ScenarioSummary,
} from '../types'
import { Badge, Button, Card, Empty, ErrorPanel, Loading } from './UI'
import { useTradingMode } from './shellContext'

const PAGE = 50

export function DecisionsTable({
  decisions,
  selectedDecisionKey,
  onSelectDecision,
}: {
  decisions: BacktestDecision[]
  selectedDecisionKey?: string | null
  onSelectDecision?: (decision: BacktestDecision, key: string) => void
}) {
  const tradingMode = useTradingMode()
  const [page, setPage] = useState(0)
  const [onlyRejected, setOnlyRejected] = useState(false)
  const rows = onlyRejected
    ? decisions.filter((item) => item.status !== 'filled')
    : decisions
  const pages = Math.max(1, Math.ceil(rows.length / PAGE))
  const currentPage = Math.min(pages - 1, page)
  const visible = rows.slice(currentPage * PAGE, (currentPage + 1) * PAGE)
  const rejected = decisions.filter((item) => item.status === 'rejected').length
  return (
    <Card>
      <div className="card-header">
        <div>
          <h2>逐笔决策</h2>
          <p>
            {tradingMode.copy.backtestDecisionsHint}
            {onSelectDecision ? ' · 点击任意行同步定位上方 K 线图表' : ''}
          </p>
        </div>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
          <Badge tone={rejected ? 'warning' : 'neutral'}>
            {rejected} 笔被拒
          </Badge>
          <Button
            variant="ghost"
            onClick={() => {
              setOnlyRejected(!onlyRejected)
              setPage(0)
            }}
          >
            {onlyRejected ? '显示全部' : '只看未成交'}
          </Button>
        </div>
      </div>
      {rows.length ? (
        <>
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th>信号K线</th>
                  <th>代码</th>
                  <th>动作</th>
                  <th>申请</th>
                  <th>批准</th>
                  <th>结论</th>
                  <th>成交</th>
                  <th>原因</th>
                </tr>
              </thead>
              <tbody>
                {visible.map((item, index) => {
                  const rowKey = `${item.symbol}-${item.signal_time}-${item.action}-${currentPage * PAGE + index}`
                  const isSelected = Boolean(
                    selectedDecisionKey && selectedDecisionKey === rowKey,
                  )
                  const clickable = Boolean(onSelectDecision)
                  return (
                    <tr
                      key={rowKey}
                      className={
                        clickable
                          ? `clickable-row${isSelected ? ' selected-row' : ''}`
                          : undefined
                      }
                      tabIndex={clickable ? 0 : undefined}
                      aria-selected={clickable ? isSelected : undefined}
                      onClick={
                        clickable
                          ? () => onSelectDecision?.(item, rowKey)
                          : undefined
                      }
                      onKeyDown={
                        clickable
                          ? (event) => {
                              if (event.key === 'Enter' || event.key === ' ') {
                                event.preventDefault()
                                onSelectDecision?.(item, rowKey)
                              }
                            }
                          : undefined
                      }
                    >
                      <td>{formatTime(item.signal_time)}</td>
                      <td className="symbol-cell">
                        {item.symbol}
                        {item.priority_rank ? (
                          <div className="field-hint">
                            优先级 #{item.priority_rank}
                          </div>
                        ) : null}
                      </td>
                      <td>{actionLabel(item.action)}</td>
                      <td>
                        {item.requested_notional == null ? (
                          '—'
                        ) : (
                          <>
                            {money(item.requested_notional)}
                            <div className="field-hint">
                              {number(item.requested_qty, 4)} 股
                            </div>
                          </>
                        )}
                      </td>
                      <td>
                        {item.approved_notional == null ? (
                          '—'
                        ) : (
                          <>
                            {money(item.approved_notional)}
                            <div className="field-hint">
                              {number(item.approved_qty, 4)} 股
                            </div>
                          </>
                        )}
                      </td>
                      <td>
                        <Badge
                          tone={
                            item.status === 'filled'
                              ? 'success'
                              : item.status === 'rejected'
                                ? 'danger'
                                : 'neutral'
                          }
                        >
                          {backtestStatusLabel(item.status)}
                        </Badge>
                      </td>
                      <td>
                        {item.fill_time ? (
                          <>
                            {money(item.fill_price)}
                            <div className="field-hint">
                              {formatTime(item.fill_time)}
                            </div>
                          </>
                        ) : (
                          '—'
                        )}
                      </td>
                      <td>{item.reason || '—'}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
          {pages > 1 && (
            <div className="table-pagination">
              <Button
                variant="ghost"
                disabled={currentPage === 0}
                onClick={() => setPage(currentPage - 1)}
              >
                上一页
              </Button>
              <span>
                第 {currentPage + 1} / {pages} 页
              </span>
              <Button
                variant="ghost"
                disabled={currentPage + 1 >= pages}
                onClick={() => setPage(currentPage + 1)}
              >
                下一页
              </Button>
            </div>
          )}
        </>
      ) : (
        <Empty title="没有符合条件的决策" />
      )}
    </Card>
  )
}

export function IntrabarScenarios({
  scenarios,
  ambiguous,
  resolved,
}: {
  scenarios?: { conservative: ScenarioSummary; optimistic: ScenarioSummary }
  ambiguous?: number
  resolved?: number
}) {
  if (!ambiguous) return null
  return (
    <Card>
      <div className="card-header">
        <div>
          <h2>K线内成交顺序</h2>
          <p>
            {ambiguous} 根K线内止损/止盈的先后无法从K线判断；{resolved || 0}{' '}
            根已用 1 分钟线确认真实顺序
          </p>
        </div>
        <Badge tone={scenarios ? 'warning' : 'success'}>
          {scenarios ? '存在未确认' : '已全部确认'}
        </Badge>
      </div>
      {scenarios && (
        <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                <th>情景</th>
                <th>最终净值</th>
                <th>总收益</th>
                <th>最大回撤</th>
                <th>交易次数</th>
              </tr>
            </thead>
            <tbody>
              {(['conservative', 'optimistic'] as const).map((key) => (
                <tr key={key}>
                  <td>
                    {key === 'conservative'
                      ? '保守（主结果）：先止损、入场K线内不止盈'
                      : '乐观：先止盈'}
                  </td>
                  <td>{money(scenarios[key].final_equity)}</td>
                  <td>{number(scenarios[key].total_return_pct)}%</td>
                  <td>{number(scenarios[key].max_drawdown_pct)}%</td>
                  <td>{scenarios[key].trade_count ?? '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}

export function FeedComparisonCard({ report }: { report?: FeedComparison }) {
  if (!report) return null
  return (
    <Card>
      <div className="card-header">
        <div>
          <h2>
            {report.primary_feed.toUpperCase()} /{' '}
            {report.other_feed.toUpperCase()} 行情对照
          </h2>
          <p>同一策略、同一区间分别用两种行情回测</p>
        </div>
        <Badge tone={report.valid ? 'success' : 'warning'}>
          {report.valid ? '有效对照' : '不是有效对照'}
        </Badge>
      </div>
      <div className="card-pad stack">
        {!report.valid && <div className="warning-callout">{report.note}</div>}
        <p>
          共同信号 {report.common_signals} 个；仅{' '}
          {report.primary_feed.toUpperCase()} 有 {report.primary_only} 个，仅{' '}
          {report.other_feed.toUpperCase()} 有 {report.other_only} 个。
        </p>
        <p>
          交易数 {report.primary_trades} vs {report.other_trades}；总收益{' '}
          {number(report.primary_return_pct)}% vs{' '}
          {number(report.other_return_pct)}%（差{' '}
          {number(report.return_diff_pct)} 个百分点）。
        </p>
        <p className="field-hint">
          实际行情源：
          {Object.entries(report.primary_actual)
            .map(([s, f]) => `${s}=${String(f).toUpperCase()}`)
            .join('、')}{' '}
          ／{' '}
          {Object.entries(report.other_actual)
            .map(([s, f]) => `${s}=${String(f).toUpperCase()}`)
            .join('、')}
        </p>
      </div>
    </Card>
  )
}

export function PaperComparisonPanel({
  runId,
  strategyId,
  backtestVersion,
}: {
  runId: string
  strategyId?: string
  backtestVersion?: number
}) {
  const tradingMode = useTradingMode()
  const [enabled, setEnabled] = useState(false)
  const [filter, setFilter] = useState<'all' | 'different' | 'pending'>('all')
  const [page, setPage] = useState(0)
  const query = useQuery({
    queryKey: ['paper-comparison', runId],
    queryFn: () =>
      api<PaperComparison>(`/api/backtests/${runId}/paper-comparison`),
    enabled,
    retry: false,
  })
  const report = query.data
  const rows = (report?.rows || []).filter(
    (row) =>
      filter === 'all' ||
      (filter === 'pending'
        ? row.stage === 'pending'
        : !['pending', 'match'].includes(row.stage)),
  )
  const pageSize = 50
  const pages = Math.max(1, Math.ceil(rows.length / pageSize))
  const currentPage = Math.min(pages - 1, page)
  return (
    <Card>
      <div className="card-header">
        <div>
          <h2>{tradingMode.copy.comparisonTitle}</h2>
          <p>{tradingMode.copy.comparisonSubtitle}</p>
        </div>
        {!enabled && <Button onClick={() => setEnabled(true)}>生成对照</Button>}
      </div>
      {query.isLoading && (
        <Loading label={tradingMode.copy.comparisonLoadingLabel} />
      )}
      {query.error && (
        <div className="card-pad">
          <ErrorPanel
            error={query.error}
            onRetry={() => query.refetch()}
            retrying={query.isFetching}
          />
        </div>
      )}
      {report && (
        <div className="card-pad stack">
          <p>
            {report.summary.total} 个信号：一致 {report.summary.matched}，仅回测{' '}
            {report.summary.backtest_only}，
            {tradingMode.copy.comparisonOnlyLabel} {report.summary.paper_only}；
            差异环节：信号 {report.summary.by_stage.signal}、版本{' '}
            {report.summary.by_stage.version ?? 0}、风控{' '}
            {report.summary.by_stage.risk}、数量{' '}
            {report.summary.by_stage.quantity}、成交{' '}
            {report.summary.by_stage.fill}、费用{' '}
            {report.summary.by_stage.fees ?? 0}。待核实{' '}
            {report.summary.by_stage.pending ?? 0}。
          </p>
          {report.first_divergence && (
            <div className="warning-callout">
              第一次差异：{formatTime(report.first_divergence.signal_time)}{' '}
              {report.first_divergence.symbol}，出现在“
              {report.first_divergence.stage_label}”环节。
            </div>
          )}
          <p className="field-hint">{report.note}</p>
          <div className="inline-actions">
            <select
              aria-label="筛选对照结果"
              value={filter}
              onChange={(event) => {
                setPage(0)
                setFilter(event.target.value as typeof filter)
              }}
            >
              <option value="all">全部记录</option>
              <option value="different">仅差异</option>
              <option value="pending">仅待核实</option>
            </select>
            <Button
              variant="secondary"
              disabled={query.isFetching}
              onClick={() => query.refetch()}
            >
              刷新对照
            </Button>
            {pages > 1 && (
              <>
                <Button
                  variant="ghost"
                  disabled={!currentPage}
                  onClick={() => setPage(currentPage - 1)}
                >
                  上一页
                </Button>
                <span>
                  {currentPage + 1} / {pages}
                </span>
                <Button
                  variant="ghost"
                  disabled={currentPage + 1 >= pages}
                  onClick={() => setPage(currentPage + 1)}
                >
                  下一页
                </Button>
              </>
            )}
          </div>
          {rows.length ? (
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>信号K线</th>
                    <th>代码</th>
                    <th>动作</th>
                    <th>回测</th>
                    <th>{tradingMode.copy.comparisonColumnLabel}</th>
                    <th>差异环节</th>
                  </tr>
                </thead>
                <tbody>
                  {rows
                    .slice(currentPage * pageSize, (currentPage + 1) * pageSize)
                    .map((row) => (
                      <tr
                        key={`${row.symbol}-${row.signal_time}-${row.action}`}
                      >
                        <td>{formatTime(row.signal_time)}</td>
                        <td className="symbol-cell">{row.symbol}</td>
                        <td>{actionLabel(row.action)}</td>
                        <td>
                          {row.backtest ? (
                            <>
                              {backtestStatusLabel(row.backtest.status)}
                              {row.backtest.fill_price
                                ? ` @ ${money(row.backtest.fill_price)}`
                                : ''}
                              <div className="field-hint">
                                成交 / 批准 {row.backtest.qty ?? '—'} /{' '}
                                {row.backtest.approved_qty ?? '—'} · 费用{' '}
                                {row.backtest.fees == null
                                  ? '—'
                                  : money(row.backtest.fees)}
                              </div>
                              {row.backtest.reason && (
                                <div className="field-hint">
                                  {row.backtest.reason}
                                </div>
                              )}
                            </>
                          ) : (
                            '—'
                          )}
                        </td>
                        <td>
                          {row.paper ? (
                            <>
                              {signalStatusLabel(row.paper.status)}
                              {row.paper.fill_price
                                ? ` @ ${money(row.paper.fill_price)}`
                                : ''}
                              <div className="field-hint">
                                成交 / 批准 {row.paper.filled_qty ?? '—'} /{' '}
                                {row.paper.approved_qty ?? '—'} · 费用{' '}
                                {row.paper.fees == null
                                  ? '—'
                                  : money(row.paper.fees)}
                              </div>
                              {row.paper.order_id && (
                                <details>
                                  <summary>
                                    订单 #{row.paper.order_id.slice(0, 8)}
                                  </summary>
                                  <div>
                                    决策 {formatTime(row.paper.decision_time)} ·{' '}
                                    {row.paper.data_feed?.toUpperCase() ||
                                      '行情源未知'}
                                  </div>
                                  <div>
                                    提交 {formatTime(row.paper.submitted_at)} ·
                                    参考价{' '}
                                    {row.paper.reference_price == null
                                      ? '—'
                                      : money(row.paper.reference_price)}
                                  </div>
                                  <div>
                                    成交 {formatTime(row.paper.fill_time)}
                                  </div>
                                </details>
                              )}
                              {row.paper.reason && (
                                <div className="field-hint">
                                  {row.paper.reason}
                                </div>
                              )}
                              {row.version_mismatch && (
                                <div className="field-hint">
                                  {strategyId ? (
                                    <Link
                                      className="symbol-link"
                                      to={
                                        backtestVersion != null
                                          ? `/strategies/${strategyId}?history=1&version=${backtestVersion}`
                                          : `/strategies/${strategyId}?history=1`
                                      }
                                    >
                                      策略版本与回测不同（查看版本历史）
                                    </Link>
                                  ) : (
                                    '策略版本与回测不同'
                                  )}
                                </div>
                              )}
                            </>
                          ) : (
                            '—'
                          )}
                        </td>
                        <td>
                          <span className={`stage-chip ${row.stage}`}>
                            {row.stage_label}
                          </span>
                          {row.missing_fields?.length && (
                            <p className="field-hint">
                              缺少{row.missing_fields.join('、')}
                            </p>
                          )}
                        </td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </div>
          ) : report.rows.length ? (
            <Empty title="当前筛选没有记录" />
          ) : (
            <Empty
              title="回测区间内没有可对照的信号"
              detail="请用覆盖策略启用期间的日期范围重新回测。"
            />
          )}
        </div>
      )}
    </Card>
  )
}
