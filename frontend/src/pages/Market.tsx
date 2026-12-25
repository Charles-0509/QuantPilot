import {
  useCallback,
  useEffect,
  useMemo,
  useState,
  type SubmitEvent,
} from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { PlugZap, RefreshCw, Search } from 'lucide-react'
import { Link, useSearchParams } from 'react-router-dom'
import { api, formatTime } from '../api'
import { connectionPresentation } from '../status'
import type {
  ConnectionStatus,
  SymbolDetail,
  Timeframe,
  WatchlistGroup,
  WatchQuote,
} from '../types'
import MarketChart from '../components/market/MarketChart'
import WatchlistPanel from '../components/market/WatchlistPanel'
import SymbolDetailPanel from '../components/market/SymbolDetailPanel'
import {
  MA_LINES,
  type MarketBarsResponse,
} from '../components/market/indicators'
import { useMarketDataInfo } from '../components/marketDataHooks'
import { Empty, ErrorPanel, Loading } from '../components/UI'
import { readJson, writeJson } from '../storage'
import { formatTradingDate, parseUtcDate } from '../time'

const TIMEFRAMES: Array<[Timeframe, string]> = [
  ['5Min', '5分'],
  ['15Min', '15分'],
  ['30Min', '30分'],
  ['1Hour', '1小时'],
  ['1Day', '日'],
]
const STORE = 'qp-market-view'
const EMPTY_GROUPS: WatchlistGroup[] = []

const SYMBOL_PATTERN = /^[A-Z][A-Z0-9.-]{0,14}$/

function isUnconfiguredError(error: unknown): boolean {
  if (!error || typeof error !== 'object') return false
  const status =
    'status' in error ? (error as { status?: unknown }).status : undefined
  const message =
    'message' in error
      ? String((error as { message?: unknown }).message || '')
      : ''
  return status === 409 || message.includes('券商未配置')
}

function loadView() {
  const defaults = {
    symbol: 'SPY',
    timeframe: '15Min' as Timeframe,
    ma: { 20: true, 50: true, 100: true } as Record<number, boolean>,
  }
  return { ...defaults, ...readJson<Partial<typeof defaults>>(STORE, {}) }
}

export default function Market() {
  const client = useQueryClient()
  const [searchParams, setSearchParams] = useSearchParams()
  const initial = useMemo(() => loadView(), [])
  const rawQuerySymbol = (searchParams.get('symbol') || '').trim().toUpperCase()
  const querySymbol = SYMBOL_PATTERN.test(rawQuerySymbol) ? rawQuerySymbol : ''
  const [symbol, setSymbol] = useState<string>(querySymbol || initial.symbol)
  const [prevQuerySymbol, setPrevQuerySymbol] = useState(querySymbol)
  if (querySymbol !== prevQuerySymbol) {
    setPrevQuerySymbol(querySymbol)
    if (querySymbol) {
      setSymbol(querySymbol)
    }
  }
  const [timeframe, setTimeframe] = useState<Timeframe>(initial.timeframe)
  const [visibleMa, setVisibleMa] = useState<Record<number, boolean>>(
    initial.ma,
  )
  const selectSymbol = (next: string) => {
    const normalized = next.trim().toUpperCase()
    if (!SYMBOL_PATTERN.test(normalized)) return
    setSymbol(normalized)
    setSearchParams(
      (prev) => {
        const updated = new URLSearchParams(prev)
        updated.set('symbol', normalized)
        return updated
      },
      { replace: true },
    )
  }
  useEffect(() => {
    writeJson(STORE, { symbol, timeframe, ma: visibleMa })
  }, [symbol, timeframe, visibleMa])

  const connection = useQuery({
    queryKey: ['connection'],
    queryFn: () => api<ConnectionStatus>('/api/connection'),
    retry: false,
  })
  const connectionView = connectionPresentation(connection.data ?? undefined)
  const brokerUnconfigured = connectionView.state === 'unconfigured'

  const marketData = useMarketDataInfo()
  const groups = useQuery({
    queryKey: ['watchlist-groups'],
    queryFn: () => api<WatchlistGroup[]>('/api/watchlist/groups'),
  })
  const allSymbols = useMemo(
    () => (groups.data || []).flatMap((group) => group.symbols),
    [groups.data],
  )
  const quoteSymbols = useMemo(
    () => [...new Set([...allSymbols, symbol])],
    [allSymbols, symbol],
  )
  const quotes = useQuery({
    queryKey: ['watch-quotes', quoteSymbols.join(','), marketData.data?.source],
    queryFn: () =>
      api<{ as_of: string; errors?: string[]; quotes: WatchQuote[] }>(
        `/api/market/watch-quotes?symbols=${encodeURIComponent(quoteSymbols.join(','))}`,
      ),
    enabled: !brokerUnconfigured && quoteSymbols.length > 0,
    refetchInterval: (query) => {
      const list = query.state.data?.quotes || []
      const closed =
        list.length > 0 && list.every((quote) => quote.session === 'closed')
      return closed ? 60_000 : 20_000
    },
  })
  const quoteList = quotes.data?.quotes || []
  const marketClosed =
    quoteList.length > 0 &&
    quoteList.every((quote) => quote.session === 'closed')
  const quoteMap = useMemo(
    () =>
      Object.fromEntries(
        (quotes.data?.quotes || []).map((quote) => [quote.symbol, quote]),
      ),
    [quotes.data],
  )
  const detail = useQuery({
    queryKey: ['market-detail', symbol, marketData.data?.source],
    queryFn: () =>
      api<SymbolDetail>(
        `/api/market/detail?symbol=${encodeURIComponent(symbol)}`,
      ),
    enabled: !brokerUnconfigured,
    refetchInterval: false,
    retry: false,
  })
  const barsRefetchInterval =
    timeframe === '1Day' ? 900_000 : marketClosed ? 300_000 : 15_000
  const bars = useQuery({
    queryKey: ['bars', symbol, timeframe, marketData.data?.source],
    queryFn: () =>
      api<MarketBarsResponse>(
        `/api/market/bars?symbol=${encodeURIComponent(symbol)}&timeframe=${timeframe}&limit=${timeframe === '1Day' ? 500 : 600}`,
      ),
    enabled: !brokerUnconfigured,
    retry: false,
    refetchInterval: barsRefetchInterval,
  })
  const addCurrent = useMutation({
    mutationFn: () =>
      api<WatchlistGroup[]>('/api/watchlist/items', {
        method: 'POST',
        body: JSON.stringify({ symbol, group_id: groups.data?.[0]?.id }),
      }),
    onSuccess: (next) => client.setQueryData(['watchlist-groups'], next),
  })
  const { mutate: addCurrentSymbol } = addCurrent
  const handleAddCurrent = useCallback(
    () => addCurrentSymbol(),
    [addCurrentSymbol],
  )

  const barsUnconfigured = brokerUnconfigured || isUnconfiguredError(bars.error)
  const detailUnconfigured =
    brokerUnconfigured || isUnconfiguredError(detail.error)
  const barsResponse = bars.data
  const barItems = barsResponse?.bars
  const last = barItems?.[barItems.length - 1]
  const selectedDetail =
    detail.data?.symbol === symbol ? detail.data : undefined
  const current = quoteMap[symbol] || selectedDetail
  const mergedDetail = useMemo(
    () => (selectedDetail ? { ...selectedDetail, ...current } : undefined),
    [selectedDetail, current],
  )
  return (
    <div className="market-workspace">
      <section className="market-main" aria-label="K线图">
        <div className="market-toolbar">
          <SymbolSearchForm
            key={symbol}
            symbol={symbol}
            selectSymbol={selectSymbol}
          />
          <div className="market-title">
            <h1>{symbol}</h1>
            {current?.price != null && (
              <span
                className={(current.change ?? 0) >= 0 ? 'positive' : 'negative'}
              >
                {current.price.toFixed(2)}{' '}
                {current.change_pct != null &&
                  `${current.change_pct >= 0 ? '+' : ''}${current.change_pct.toFixed(2)}%`}
              </span>
            )}
          </div>
          <div className="market-segment" role="group" aria-label="K线周期">
            {TIMEFRAMES.map(([value, label]) => (
              <button
                key={value}
                className={value === timeframe ? 'active' : ''}
                aria-pressed={value === timeframe}
                onClick={() => setTimeframe(value)}
              >
                {label}
              </button>
            ))}
          </div>
          <div className="market-segment" role="group" aria-label="均线">
            {MA_LINES.map(({ period, color }) => (
              <button
                key={period}
                className={visibleMa[period] ? 'active' : ''}
                aria-pressed={visibleMa[period]}
                onClick={() =>
                  setVisibleMa((value) => ({
                    ...value,
                    [period]: !value[period],
                  }))
                }
              >
                <i style={{ background: color }} />
                MA{period}
              </button>
            ))}
          </div>
          <button
            className="icon-button"
            title="刷新"
            aria-label="刷新行情"
            onClick={() => {
              connection.refetch()
              if (!brokerUnconfigured) {
                bars.refetch()
                quotes.refetch()
                detail.refetch()
              }
            }}
          >
            <RefreshCw size={15} className={bars.isFetching ? 'spin' : ''} />
          </button>
        </div>
        <div className="market-chart-area">
          {barsUnconfigured && !bars.data ? (
            <div className="market-setup-prompt">
              <div className="market-setup-icon">
                <PlugZap size={24} />
              </div>
              <span className="onboarding-badge">需要券商连接</span>
              <h2>连接券商账户后即可查看实时行情与 K 线</h2>
              <p>
                当前尚未配置 Alpaca Paper 或 IBKR
                连接。完成模拟盘凭据配置后，即可查看 {symbol} 等美股 / ETF 的 K
                线图表、实时报价与历史回测数据。
              </p>
              <div className="onboarding-actions">
                <Link
                  to="/settings#broker-credentials"
                  className="button button-primary"
                >
                  配置券商连接 →
                </Link>
                <Link to="/strategies" className="button button-ghost">
                  先浏览策略库
                </Link>
              </div>
            </div>
          ) : bars.isLoading ? (
            <Loading
              label={
                timeframe === '1Day'
                  ? '正在获取日线（该股票首次加载约需半分钟，之后由服务器缓存直接返回）'
                  : '正在获取K线'
              }
            />
          ) : bars.error && !bars.data ? (
            <div style={{ padding: 20 }}>
              <ErrorPanel
                error={bars.error}
                onRetry={() => bars.refetch()}
                retrying={bars.isFetching}
              />
            </div>
          ) : barItems?.length ? (
            <MarketChart
              bars={barItems}
              viewKey={`${symbol}-${timeframe}`}
              visibleMa={visibleMa}
              daily={timeframe === '1Day'}
            />
          ) : (
            <Empty
              title="没有行情数据"
              detail="该代码在当前周期没有已完成的 K 线。"
            />
          )}
        </div>
        <p className="market-footnote">
          数据：
          {barsResponse?.feed === 'sip'
            ? 'SIP 全市场（15 分钟前）'
            : barsResponse?.feed === 'iex'
              ? 'IEX 实时（成交量只含 IEX）'
              : barsResponse?.feed || '—'}{' '}
          ·{' '}
          {timeframe === '1Day' ? (
            <>
              最新日线：
              {last
                ? formatTradingDate(
                    Math.floor(parseUtcDate(last.timestamp).getTime() / 1000),
                  )
                : '—'}
            </>
          ) : (
            <>最新已完成K线起始时间：{formatTime(last?.timestamp)}</>
          )}{' '}
          · 最近采集{' '}
          {barsResponse?.fetched_at
            ? formatTime(barsResponse.fetched_at)
            : '时间未知'}
          {barsUnconfigured
            ? ' · 等待配置券商连接'
            : bars.error || barsResponse?.stale
              ? ' · 刷新未成功，当前为缓存'
              : barsRefetchInterval >= 60_000
                ? ` · 每${Math.round(barsRefetchInterval / 60_000)}分钟刷新`
                : ` · 每${Math.round(barsRefetchInterval / 1000)}秒刷新`}
          {marketData.data ? ` · ${marketData.data.label}` : ''}
        </p>
      </section>
      <aside className="market-side">
        {groups.isLoading ? (
          <Loading label="正在读取自选" />
        ) : groups.error ? (
          <ErrorPanel
            error={groups.error}
            onRetry={() => groups.refetch()}
            retrying={groups.isFetching}
          />
        ) : (
          <WatchlistPanel
            groups={groups.data ?? EMPTY_GROUPS}
            quotes={quoteMap}
            selected={symbol}
            onSelect={selectSymbol}
            error={
              brokerUnconfigured
                ? undefined
                : quotes.error
                  ? (quotes.error as Error).message
                  : quotes.data?.errors
                      ?.filter((item) => !item.includes('券商未配置'))
                      .join('；') || undefined
            }
          />
        )}
        <SymbolDetailPanel
          detail={mergedDetail}
          loading={!brokerUnconfigured && detail.isLoading}
          error={
            detailUnconfigured
              ? '配置券商连接后可查看实时报价与标的详情'
              : detail.error
                ? (detail.error as Error).message
                : undefined
          }
          inWatchlist={allSymbols.includes(symbol)}
          onAdd={handleAddCurrent}
        />
      </aside>
    </div>
  )
}

function SymbolSearchForm({
  symbol,
  selectSymbol,
}: {
  symbol: string
  selectSymbol: (next: string) => void
}) {
  const [search, setSearch] = useState('')
  const [searchError, setSearchError] = useState('')
  const showSymbol = (event: SubmitEvent<HTMLFormElement>) => {
    event.preventDefault()
    const next = search.trim().toUpperCase()
    if (!next) {
      setSearchError('请输入股票或 ETF 代码，例如 SPY、AAPL')
      return
    }
    if (SYMBOL_PATTERN.test(next)) {
      selectSymbol(next)
      setSearch('')
    } else {
      setSearchError(
        `代码“${next}”格式无效，请输入字母开头的 1–15 位美股/ETF 代码（如 SPY、BRK.B）`,
      )
    }
  }

  return (
    <>
      {' '}
      <form className="market-search" onSubmit={showSymbol}>
        <Search size={14} />
        <input
          aria-label="查看股票"
          aria-invalid={Boolean(searchError)}
          placeholder={symbol}
          value={search}
          onChange={(event) => {
            setSearch(event.target.value.toUpperCase())
            if (searchError) setSearchError('')
          }}
        />
      </form>
      {searchError && (
        <div className="form-error market-search-error" role="alert">
          {searchError}
        </div>
      )}
    </>
  )
}
