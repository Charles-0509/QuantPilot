import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api, formatTime, money, number } from '../api'
import type { BacktestDecision, FeedComparison, PaperComparison, ScenarioSummary } from '../types'
import { Badge, Button, Card, Empty, ErrorPanel, Loading } from './UI'

const STATUS_LABELS: Record<string, string> = {
  filled: '已成交', rejected: '风控拒绝', expired: '限价单到期', cancelled: '已撤销', unfilled: '未执行', pending: '等待执行',
}
const ACTION_LABELS: Record<string, string> = { buy: '买入', sell: '卖出', short: '开空', cover: '平空' }
const PAGE = 50

export function DecisionsTable({ decisions }: { decisions: BacktestDecision[] }) {
  const [page, setPage] = useState(0)
  const [onlyRejected, setOnlyRejected] = useState(false)
  const rows = onlyRejected ? decisions.filter((item) => item.status !== 'filled') : decisions
  const pages = Math.max(1, Math.ceil(rows.length / PAGE))
  const visible = rows.slice(page * PAGE, (page + 1) * PAGE)
  const rejected = decisions.filter((item) => item.status === 'rejected').length
  return <Card>
    <div className="card-header"><div><h2>逐笔决策</h2><p>每个信号的申请数量、风控结论和成交；超限的入场整单拒绝，与模拟盘规则相同</p></div>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}><Badge tone={rejected ? 'warning' : 'neutral'}>{rejected} 笔被拒</Badge>
        <Button variant="ghost" onClick={() => { setOnlyRejected(!onlyRejected); setPage(0) }}>{onlyRejected ? '显示全部' : '只看未成交'}</Button></div></div>
    {rows.length ? <><div className="table-scroll"><table className="data-table">
      <thead><tr><th>信号K线</th><th>代码</th><th>动作</th><th>申请</th><th>批准</th><th>结论</th><th>成交</th><th>原因</th></tr></thead>
      <tbody>{visible.map((item, index) => <tr key={`${item.symbol}-${item.signal_time}-${item.action}-${index}`}>
        <td>{formatTime(item.signal_time)}</td><td className="symbol-cell">{item.symbol}{item.priority_rank ? <div className="field-hint">优先级 #{item.priority_rank}</div> : null}</td>
        <td>{ACTION_LABELS[item.action] || item.action}</td>
        <td>{item.requested_notional == null ? '—' : <>{money(item.requested_notional)}<div className="field-hint">{number(item.requested_qty, 4)} 股</div></>}</td>
        <td>{item.approved_notional == null ? '—' : <>{money(item.approved_notional)}<div className="field-hint">{number(item.approved_qty, 4)} 股</div></>}</td>
        <td><Badge tone={item.status === 'filled' ? 'success' : item.status === 'rejected' ? 'danger' : 'neutral'}>{STATUS_LABELS[item.status] || item.status}</Badge></td>
        <td>{item.fill_time ? <>{money(item.fill_price)}<div className="field-hint">{formatTime(item.fill_time)}</div></> : '—'}</td>
        <td>{item.reason || '—'}</td></tr>)}</tbody></table></div>
      {pages > 1 && <div className="table-pagination"><Button variant="ghost" disabled={page === 0} onClick={() => setPage(page - 1)}>上一页</Button><span>第 {page + 1} / {pages} 页</span><Button variant="ghost" disabled={page + 1 >= pages} onClick={() => setPage(page + 1)}>下一页</Button></div>}
    </> : <Empty title="没有符合条件的决策" />}
  </Card>
}

export function IntrabarScenarios({ scenarios, ambiguous, resolved }: { scenarios?: { conservative: ScenarioSummary; optimistic: ScenarioSummary }; ambiguous?: number; resolved?: number }) {
  if (!ambiguous) return null
  return <Card>
    <div className="card-header"><div><h2>K线内成交顺序</h2><p>{ambiguous} 根K线内止损/止盈的先后无法从K线判断；{resolved || 0} 根已用 1 分钟线确认真实顺序</p></div>
      <Badge tone={scenarios ? 'warning' : 'success'}>{scenarios ? '存在未确认' : '已全部确认'}</Badge></div>
    {scenarios && <div className="table-scroll"><table className="data-table">
      <thead><tr><th>情景</th><th>最终净值</th><th>总收益</th><th>最大回撤</th><th>交易次数</th></tr></thead>
      <tbody>{(['conservative', 'optimistic'] as const).map((key) => <tr key={key}>
        <td>{key === 'conservative' ? '保守（主结果）：先止损、入场K线内不止盈' : '乐观：先止盈'}</td>
        <td>{money(scenarios[key].final_equity)}</td><td>{number(scenarios[key].total_return_pct)}%</td>
        <td>{number(scenarios[key].max_drawdown_pct)}%</td><td>{scenarios[key].trade_count ?? '—'}</td></tr>)}</tbody></table></div>}
  </Card>
}

export function FeedComparisonCard({ report }: { report?: FeedComparison }) {
  if (!report) return null
  return <Card>
    <div className="card-header"><div><h2>{report.primary_feed.toUpperCase()} / {report.other_feed.toUpperCase()} 行情对照</h2><p>同一策略、同一区间分别用两种行情回测</p></div>
      <Badge tone={report.valid ? 'success' : 'warning'}>{report.valid ? '有效对照' : '不是有效对照'}</Badge></div>
    <div className="card-pad stack">
      {!report.valid && <div className="warning-callout">{report.note}</div>}
      <p>共同信号 {report.common_signals} 个；仅 {report.primary_feed.toUpperCase()} 有 {report.primary_only} 个，仅 {report.other_feed.toUpperCase()} 有 {report.other_only} 个。</p>
      <p>交易数 {report.primary_trades} vs {report.other_trades}；总收益 {number(report.primary_return_pct)}% vs {number(report.other_return_pct)}%（差 {number(report.return_diff_pct)} 个百分点）。</p>
      <p className="field-hint">实际行情源：{Object.entries(report.primary_actual).map(([s, f]) => `${s}=${String(f).toUpperCase()}`).join('、')} ／ {Object.entries(report.other_actual).map(([s, f]) => `${s}=${String(f).toUpperCase()}`).join('、')}</p>
    </div>
  </Card>
}

export function PaperComparisonPanel({ runId }: { runId: string }) {
  const [enabled, setEnabled] = useState(false)
  const query = useQuery({ queryKey: ['paper-comparison', runId], queryFn: () => api<PaperComparison>(`/api/backtests/${runId}/paper-comparison`), enabled, retry: false })
  const report = query.data
  return <Card>
    <div className="card-header"><div><h2>与模拟盘逐笔对照</h2><p>按“行情 → 信号 → 风控 → 委托 → 成交”找出回测与模拟盘第一次不一致的环节</p></div>
      {!enabled && <Button onClick={() => setEnabled(true)}>生成对照</Button>}</div>
    {query.isLoading && <Loading label="正在匹配模拟盘信号与成交" />}
    {query.error && <div className="card-pad"><ErrorPanel message={(query.error as Error).message} /></div>}
    {report && <div className="card-pad stack">
      <p>{report.summary.total} 个信号：一致 {report.summary.matched}，仅回测 {report.summary.backtest_only}，仅模拟盘 {report.summary.paper_only}；
        差异环节：信号 {report.summary.by_stage.signal}、风控 {report.summary.by_stage.risk}、数量 {report.summary.by_stage.quantity}、成交 {report.summary.by_stage.fill}。</p>
      {report.first_divergence && <div className="warning-callout">第一次差异：{formatTime(report.first_divergence.signal_time)} {report.first_divergence.symbol}，出现在“{report.first_divergence.stage_label}”环节。</div>}
      <p className="field-hint">{report.note}</p>
      {report.rows.length ? <div className="table-scroll"><table className="data-table">
        <thead><tr><th>信号K线</th><th>代码</th><th>动作</th><th>回测</th><th>模拟盘</th><th>差异环节</th></tr></thead>
        <tbody>{report.rows.map((row) => <tr key={`${row.symbol}-${row.signal_time}-${row.action}`}>
          <td>{formatTime(row.signal_time)}</td><td className="symbol-cell">{row.symbol}</td><td>{ACTION_LABELS[row.action] || row.action}</td>
          <td>{row.backtest ? <>{STATUS_LABELS[row.backtest.status] || row.backtest.status}{row.backtest.fill_price ? ` @ ${money(row.backtest.fill_price)}` : ''}{row.backtest.reason ? <div className="field-hint">{row.backtest.reason}</div> : null}</> : '—'}</td>
          <td>{row.paper ? <>{row.paper.status}{row.paper.fill_price ? ` @ ${money(row.paper.fill_price)}` : ''}{row.paper.reason ? <div className="field-hint">{row.paper.reason}</div> : null}{row.version_mismatch ? <div className="field-hint">策略版本与回测不同</div> : null}</> : '—'}</td>
          <td><span className={`stage-chip ${row.stage}`}>{row.stage_label}</span></td></tr>)}</tbody></table></div>
        : <Empty title="回测区间内没有可对照的信号" detail="请用覆盖策略启用期间的日期范围重新回测。" />}
    </div>}
  </Card>
}
