import { useMemo, useState } from 'react'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import { api, formatTime, money } from '../api'
import EquityChart from '../components/EquityChart'
import TableToolbar from '../components/TableToolbar'
import {
  Badge,
  Button,
  Card,
  Empty,
  ErrorPanel,
  Loading,
  PageHeader,
} from '../components/UI'
import {
  resolveEffectiveTradingMode,
  useLiveBannerOverride,
  useTradingMode,
} from '../components/shellContext'
import type {
  StrategyPerformanceDetail,
  StrategyPerformanceSummary,
} from '../types'
import { downloadCsv } from '../utils/csv'

const TRADE_PAGE_SIZE = 25
const OCC = /^[A-Z]{1,6}\d{6}[CP]\d{8}$/
function unit(symbol: string) {
  return OCC.test(symbol) ? '张' : '股'
}

function pnlClass(value: number | null | undefined) {
  return (value ?? 0) >= 0 ? 'positive' : 'negative'
}

function minutes(value: number | null) {
  if (value == null) return '—'
  return value >= 1440
    ? `${(value / 1440).toFixed(1)} 天`
    : value >= 60
      ? `${(value / 60).toFixed(1)} 小时`
      : `${value.toFixed(0)} 分钟`
}

export default function Performance() {
  const [searchParams] = useSearchParams()
  const linkedStrategy = searchParams.get('strategy') || ''
  const tradingMode = useTradingMode()
  const query = useQuery({
    queryKey: ['performance'],
    queryFn: () =>
      api<{
        as_of: string
        prices_status: string
        closes_status?: string
        strategies: StrategyPerformanceSummary[]
        paper?: boolean
        broker?: string
      }>('/api/performance/strategies'),
    refetchInterval: 60000,
  })
  const [selected, setSelected] = useState<string | null>(
    linkedStrategy || null,
  )
  const [prevLinked, setPrevLinked] = useState(linkedStrategy)
  const [tradePage, setTradePage] = useState(1)
  if (linkedStrategy !== prevLinked) {
    setPrevLinked(linkedStrategy)
    if (linkedStrategy) setSelected(linkedStrategy)
  }
  const rows = query.data?.strategies ?? []
  const current = rows.find((row) => row.strategy_id === selected) || rows[0]
  const currentId = current?.strategy_id ?? null
  const [prevCurrentId, setPrevCurrentId] = useState(currentId)
  if (currentId !== prevCurrentId) {
    setPrevCurrentId(currentId)
    setTradePage(1)
  }

  const detailQuery = useQuery({
    queryKey: ['performance-detail', currentId, tradePage, TRADE_PAGE_SIZE],
    queryFn: () =>
      api<StrategyPerformanceDetail>(
        `/api/performance/strategies/${encodeURIComponent(currentId!)}?page=${tradePage}&page_size=${TRADE_PAGE_SIZE}`,
      ),
    enabled: Boolean(currentId),
    placeholderData: keepPreviousData,
  })
  const effectiveMode = resolveEffectiveTradingMode(
    tradingMode,
    query.data?.paper,
    query.data?.broker,
  )
  useLiveBannerOverride(
    query.data?.paper === false
      ? {
          isLive: true,
          broker: effectiveMode.broker,
          accountId: effectiveMode.accountId,
        }
      : null,
  )
  if (query.isLoading)
    return <Loading label={effectiveMode.copy.performanceLoadingLabel} />
  if (query.error) {
    return (
      <>
        <PageHeader
          eyebrow={effectiveMode.copy.performanceEyebrow}
          title="策略绩效"
          description="按当前账户的策略成交计算盈亏，扣除已回报的佣金。保护单优先匹配原开仓批次，普通离场按先进先出计算。手动持仓和现金管理单独核对。"
        />
        <ErrorPanel
          error={query.error}
          onRetry={() => query.refetch()}
          retrying={query.isFetching}
          secondaryAction={{ label: '返回总览', to: '/' }}
        />
      </>
    )
  }
  const total = rows.some((row) => row.total_pnl == null)
    ? null
    : rows.reduce((sum, row) => sum + (row.total_pnl ?? 0), 0)

  return (
    <>
      <PageHeader
        eyebrow={effectiveMode.copy.performanceEyebrow}
        title="策略绩效"
        description="按当前账户的策略成交计算盈亏，扣除已回报的佣金。保护单优先匹配原开仓批次，普通离场按先进先出计算。手动持仓和现金管理单独核对。"
      />
      {query.data!.prices_status !== 'ok' && (
        <div className="warning-callout" style={{ marginBottom: 16 }}>
          当前持仓价格暂不可用，未实现盈亏可能缺失；已平仓盈亏不受影响。
        </div>
      )}
      {query.data!.closes_status === 'partial' && (
        <div className="warning-callout" style={{ marginBottom: 16 }}>
          历史收盘价暂时读取失败，盯市净值可能不完整；已平仓盈亏不受影响。
        </div>
      )}
      {query.data!.closes_status === 'options_unavailable' && (
        <p className="field-hint" style={{ marginBottom: 12 }}>
          期权历史价格需要在 Alpaca 签署 OPRA
          协议，当前账户读取不到；期权持仓期间的盯市净值按开仓价估值并标记为不完整。
        </p>
      )}
      <Card>
        <div className="card-header">
          <div>
            <h2>策略排行榜</h2>
            <p>
              按总盈亏排序；点击一行查看明细 · 更新于{' '}
              {formatTime(query.data!.as_of)}
            </p>
          </div>
          <Badge
            tone={total == null ? 'warning' : total >= 0 ? 'success' : 'danger'}
          >
            {total == null ? '合计待估值' : `合计 ${money(total)}`}
          </Badge>
        </div>
        {rows.length ? (
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th>策略</th>
                  <th>总盈亏</th>
                  <th>已实现</th>
                  <th>未实现</th>
                  <th>交易</th>
                  <th>胜率</th>
                  <th>盈亏比</th>
                  <th title="按每日收盘价盯市的策略净值最大回撤，含未实现盈亏">
                    盯市最大回撤
                  </th>
                  <th title="只看已平仓交易的累计盈亏，不含持仓浮亏">
                    已实现盈亏回撤
                  </th>
                  <th>状态</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <tr
                    key={row.strategy_id}
                    onClick={() => {
                      if (row.strategy_id !== current?.strategy_id) {
                        setSelected(row.strategy_id)
                        setTradePage(1)
                      }
                    }}
                    style={{
                      cursor: 'pointer',
                      background:
                        row.strategy_id === current?.strategy_id
                          ? 'rgba(61,246,222,.06)'
                          : undefined,
                    }}
                  >
                    <td>
                      <strong>{row.name}</strong>
                      <div className="field-hint">
                        {row.symbols.join(' · ')}
                      </div>
                    </td>
                    <td className={pnlClass(row.total_pnl)}>
                      {row.total_pnl == null ? '待估值' : money(row.total_pnl)}
                    </td>
                    <td className={pnlClass(row.realized_pnl)}>
                      {money(row.realized_pnl)}
                    </td>
                    <td className={pnlClass(row.unrealized_pnl)}>
                      {row.open_lot_count > 0 && row.unrealized_pnl != null
                        ? money(row.unrealized_pnl)
                        : '—'}
                    </td>
                    <td>{row.trades}</td>
                    <td>
                      {row.win_rate == null
                        ? '—'
                        : `${row.win_rate.toFixed(0)}%`}
                    </td>
                    <td>
                      {row.profit_factor == null
                        ? row.trades && !row.losses
                          ? '无亏损'
                          : '—'
                        : row.profit_factor.toFixed(2)}
                    </td>
                    <td className="negative">
                      {row.mtm_max_drawdown_pct == null
                        ? '—'
                        : `${row.mtm_max_drawdown_pct.toFixed(2)}%`}
                      {row.valuation_complete === false && (
                        <div className="field-hint">估值不完整</div>
                      )}
                    </td>
                    <td className="negative">
                      {row.trades
                        ? money(row.realized_max_drawdown ?? row.max_drawdown)
                        : '—'}
                    </td>
                    <td>
                      <Badge tone={row.enabled ? 'success' : 'neutral'}>
                        {row.enabled ? '已启用' : '已停用'}
                      </Badge>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty
            title="还没有策略成交"
            detail={effectiveMode.copy.performanceEmptyDetail}
          />
        )}
      </Card>
      {current &&
        (detailQuery.error ? (
          <div style={{ marginTop: 16 }}>
            <ErrorPanel
              title="暂时无法加载策略明细"
              error={detailQuery.error}
              onRetry={() => detailQuery.refetch()}
              retrying={detailQuery.isFetching}
            />
          </div>
        ) : detailQuery.data ? (
          <StrategyDetail
            row={detailQuery.data}
            page={tradePage}
            pageSize={TRADE_PAGE_SIZE}
            onPageChange={setTradePage}
          />
        ) : (
          <div style={{ marginTop: 16 }}>
            <Loading label="正在加载策略明细" />
          </div>
        ))}
    </>
  )
}

function StrategyDetail({
  row,
  page,
  pageSize,
  onPageChange,
}: {
  row: StrategyPerformanceDetail
  page: number
  pageSize: number
  onPageChange: (nextPage: number) => void
}) {
  const [tradeSearch, setTradeSearch] = useState('')
  const [outcomeFilter, setOutcomeFilter] = useState<'all' | 'win' | 'loss'>(
    'all',
  )
  const [sortBy, setSortBy] = useState<
    'exit_time' | 'entry_time' | 'pnl' | 'pnl_pct' | 'holding_minutes' | 'qty'
  >('exit_time')
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>('desc')
  const equitySeries = useMemo(
    () =>
      (row.mtm_curve ?? []).map((point) => ({
        timestamp: point.date,
        equity: point.equity,
      })),
    [row.mtm_curve],
  )
  const filteredTrades = useMemo(() => {
    const q = tradeSearch.trim().toLowerCase()
    const list = row.trade_list.filter((trade) => {
      if (outcomeFilter === 'win' && trade.pnl <= 0) return false
      if (outcomeFilter === 'loss' && trade.pnl >= 0) return false
      if (q) {
        const hay =
          `${trade.symbol} ${trade.exit_label} ${trade.exit_reason} ${trade.entry_reason}`.toLowerCase()
        if (!hay.includes(q)) return false
      }
      return true
    })
    const factor = sortDir === 'asc' ? 1 : -1
    return [...list].sort((a, b) => {
      if (sortBy === 'exit_time') {
        return a.exit_time.localeCompare(b.exit_time) * factor
      }
      if (sortBy === 'entry_time') {
        return a.entry_time.localeCompare(b.entry_time) * factor
      }
      return (Number(a[sortBy] ?? 0) - Number(b[sortBy] ?? 0)) * factor
    })
  }, [outcomeFilter, row.trade_list, sortBy, sortDir, tradeSearch])
  const exportTradesCsv = () => {
    downloadCsv(
      `performance-trades-${row.strategy_id}.csv`,
      [
        '代码',
        '方向',
        '入场时间',
        '入场价',
        '离场时间',
        '离场价',
        '数量',
        '盈亏',
        '盈亏%',
        '持仓(分钟)',
        '离场方式',
        '入场理由',
      ],
      filteredTrades.map((trade) => [
        trade.symbol,
        trade.side === 'short' ? '做空' : '做多',
        formatTime(trade.entry_time),
        trade.entry_price,
        formatTime(trade.exit_time),
        trade.exit_price,
        trade.qty,
        trade.pnl,
        trade.pnl_pct.toFixed(2),
        trade.holding_minutes,
        `${trade.exit_label}${trade.exit_reason ? `：${trade.exit_reason}` : ''}`,
        trade.entry_reason || '',
      ]),
    )
  }
  const totalTrades = row.total_trades ?? row.trade_list.length
  const totalPages = Math.max(
    1,
    row.total_pages ?? Math.ceil(totalTrades / pageSize),
  )

  return (
    <>
      <div className="two-column" style={{ marginTop: 16 }}>
        <Card>
          <div className="card-header">
            <div>
              <h2>{row.name}：为什么赚 / 亏</h2>
              <p>只根据本策略成交得出的观察</p>
            </div>
            <Link
              className="button button-ghost"
              to={`/strategies/${row.strategy_id}`}
            >
              编辑策略
            </Link>
          </div>
          <div className="card-pad stack">
            {row.diagnosis.map((note) => (
              <p key={note}>• {note}</p>
            ))}
            {row.ownership_cleared_qty > 0 && (
              <p className="field-hint">
                历史开仓有 {row.ownership_cleared_qty}{' '}
                个单位无法匹配离场或现有归属，总盈亏待核。
              </p>
            )}
            {!!row.unmatched_sell_qty && (
              <p className="field-hint">
                有 {row.unmatched_sell_qty} 个离场单位无法匹配开仓批次。
              </p>
            )}
            {!!row.unpriced_owned_qty && (
              <p className="field-hint">
                有 {row.unpriced_owned_qty} 个持仓单位缺少可核实的开仓成本。
              </p>
            )}
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>离场方式</th>
                    <th>次数</th>
                    <th>合计盈亏</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(row.exit_breakdown).map(([label, item]) => (
                    <tr key={label}>
                      <td>{label}</td>
                      <td>{item.count}</td>
                      <td className={pnlClass(item.pnl)}>{money(item.pnl)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="field-hint">
              平均盈利 {row.avg_win == null ? '—' : money(row.avg_win)} ·
              平均亏损 {row.avg_loss == null ? '—' : money(row.avg_loss)} ·
              平均持仓 {minutes(row.avg_holding_minutes)}
            </p>
          </div>
        </Card>
        <Card>
          <div className="card-header">
            <div>
              <h2>策略盯市净值</h2>
              <p>
                资本基准 = 历史最大占用资金
                {row.capital_base ? `（${money(row.capital_base)}）` : ''}
                ；每日收盘价估值，含未实现盈亏与佣金
              </p>
            </div>
            {row.mtm_max_drawdown_pct != null && (
              <Badge tone="danger">
                最大回撤 {row.mtm_max_drawdown_pct.toFixed(2)}%
              </Badge>
            )}
          </div>
          {row.valuation_complete === false && (
            <div className="warning-callout" style={{ margin: '0 16px 12px' }}>
              估值不完整。
              {row.valuation_missing?.length
                ? `${row.valuation_missing.join('、')} 部分交易日缺价，沿用最近收盘价或开仓价。`
                : '暂时无法核对当前持仓价格。'}
            </div>
          )}
          {equitySeries.length ? (
            <EquityChart equity={equitySeries} />
          ) : (
            <Empty title="尚无可估值的持仓或交易" />
          )}
          <p className="field-hint" style={{ padding: '0 16px 14px' }}>
            已实现盈亏最大回撤：
            {row.trades
              ? money(row.realized_max_drawdown ?? row.max_drawdown)
              : '—'}
            （只看已平仓交易，持仓浮亏不计入）
            {row.fees ? ` · 佣金合计 ${money(row.fees)}` : ''}
          </p>
        </Card>
      </div>
      <Card style={{ marginTop: 16 }}>
        <div className="card-header">
          <div>
            <h2>逐笔交易</h2>
            <p>
              入场理由来自开仓信号，离场方式来自成交订单类型；期权盈亏按每张 100
              股计算
            </p>
          </div>
        </div>
        {row.open_lots.length > 0 && (
          <div className="warning-callout" style={{ margin: '0 16px 12px' }}>
            未平仓：
            {row.open_lots
              .map(
                (lot) =>
                  `${lot.symbol}${lot.side === 'short' ? '（空头）' : ''} ${lot.qty} ${unit(lot.symbol)} @ ${money(lot.entry_price)}`,
              )
              .join('；')}
          </div>
        )}
        {row.trade_list.length ? (
          <>
            <div style={{ padding: '12px 22px 0' }}>
              <TableToolbar
                searchValue={tradeSearch}
                onSearchChange={setTradeSearch}
                searchPlaceholder="搜索代码、离场方式或入场理由"
                searchAriaLabel="搜索绩效交易"
                filters={[
                  {
                    id: 'outcome',
                    label: '按盈亏筛选',
                    value: outcomeFilter,
                    onChange: (value) =>
                      setOutcomeFilter(value as 'all' | 'win' | 'loss'),
                    options: [
                      { value: 'all', label: '全部交易' },
                      { value: 'win', label: '仅盈利' },
                      { value: 'loss', label: '仅亏损' },
                    ],
                  },
                ]}
                sort={{
                  label: '绩效交易排序',
                  value: sortBy,
                  direction: sortDir,
                  onChange: (value) =>
                    setSortBy(
                      value as
                        | 'exit_time'
                        | 'entry_time'
                        | 'pnl'
                        | 'pnl_pct'
                        | 'holding_minutes'
                        | 'qty',
                    ),
                  onToggleDirection: () =>
                    setSortDir((dir) => (dir === 'asc' ? 'desc' : 'asc')),
                  options: [
                    { value: 'exit_time', label: '按离场时间' },
                    { value: 'entry_time', label: '按入场时间' },
                    { value: 'pnl', label: '按盈亏金额' },
                    { value: 'pnl_pct', label: '按盈亏比例' },
                    { value: 'holding_minutes', label: '按持仓时长' },
                    { value: 'qty', label: '按数量' },
                  ],
                }}
                onExportCsv={exportTradesCsv}
                exportDisabled={filteredTrades.length === 0}
                summary={`显示 ${filteredTrades.length} / ${row.trade_list.length} 笔`}
              />
            </div>
            {filteredTrades.length ? (
              <div className="table-scroll">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>代码</th>
                      <th>入场</th>
                      <th>离场</th>
                      <th>数量</th>
                      <th>盈亏</th>
                      <th>持仓</th>
                      <th>离场方式</th>
                      <th>入场理由</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredTrades.map((trade) => (
                      <tr key={`${trade.exit_order_id}-${trade.entry_time}`}>
                        <td className="symbol-cell">
                          <Link
                            className="symbol-link"
                            to={`/market?symbol=${encodeURIComponent(trade.symbol)}`}
                          >
                            {trade.symbol}
                          </Link>
                          {trade.side === 'short' && (
                            <div className="field-hint">做空</div>
                          )}
                        </td>
                        <td>
                          {formatTime(trade.entry_time)}
                          <div className="field-hint">
                            {money(trade.entry_price)}
                          </div>
                        </td>
                        <td>
                          {formatTime(trade.exit_time)}
                          <div className="field-hint">
                            {money(trade.exit_price)}
                          </div>
                        </td>
                        <td>
                          {trade.qty} {unit(trade.symbol)}
                        </td>
                        <td className={pnlClass(trade.pnl)}>
                          {money(trade.pnl)}
                          <div className="field-hint">
                            {trade.pnl_pct.toFixed(2)}%
                          </div>
                        </td>
                        <td>{minutes(trade.holding_minutes)}</td>
                        <td>
                          {trade.exit_label}
                          {trade.exit_reason ? `：${trade.exit_reason}` : ''}
                        </td>
                        <td>{trade.entry_reason || '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <Empty
                title="没有符合筛选条件的交易"
                detail="请调整代码搜索或盈亏筛选条件。"
              />
            )}
            {totalPages > 1 && (
              <div className="table-pagination">
                <Button
                  variant="ghost"
                  disabled={page <= 1}
                  onClick={() => onPageChange(page - 1)}
                >
                  上一页
                </Button>
                <span>
                  第 {page} / {totalPages} 页（共 {totalTrades} 笔）
                </span>
                <Button
                  variant="ghost"
                  disabled={page >= totalPages}
                  onClick={() => onPageChange(page + 1)}
                >
                  下一页
                </Button>
              </div>
            )}
          </>
        ) : (
          <Empty title="尚无已平仓交易" />
        )}
      </Card>
    </>
  )
}
