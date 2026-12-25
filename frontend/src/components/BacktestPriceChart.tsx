import { useEffect, useMemo, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  ColorType,
  CrosshairMode,
  LineStyle,
  createChart,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type Time,
  type UTCTimestamp,
} from 'lightweight-charts'
import { Eye, EyeOff, X } from 'lucide-react'
import { api, ApiError } from '../api'
import {
  formatShanghaiChartTick,
  formatShanghaiDateTime,
  formatTradingDate,
} from '../time'
import type { BacktestDecision } from '../types'
import type { Bar } from './market/indicators'
import { Card, Empty, ErrorPanel, Loading } from './UI'
import { useTablist } from './useTablist'
import {
  buildChartMarkers,
  computeFocusRange,
  formatFocusSummary,
  normalizeBars,
  type ChartFocus,
} from './backtestChartUtils'

const UP = '#10b981'
const DOWN = '#f43f5e'

function compactVolume(value: number) {
  if (value >= 1e9) return `${(value / 1e9).toFixed(2)}B`
  if (value >= 1e6) return `${(value / 1e6).toFixed(2)}M`
  if (value >= 1e3) return `${(value / 1e3).toFixed(1)}K`
  return value.toFixed(0)
}

type Props = {
  runId: string
  symbols: string[]
  activeSymbol: string
  onSelectSymbol: (symbol: string) => void
  hasSnapshot: boolean
  isOptionRun?: boolean
  timeframe?: string
  trades: Array<Record<string, string | number>>
  decisions?: BacktestDecision[] | null
  selectedFocus: ChartFocus | null
  onClearFocus?: () => void
  showSignalMarkers: boolean
  onToggleSignalMarkers: () => void
}

export default function BacktestPriceChart({
  runId,
  symbols,
  activeSymbol,
  onSelectSymbol,
  hasSnapshot,
  isOptionRun = false,
  timeframe,
  trades,
  decisions,
  selectedFocus,
  onClearFocus,
  showSignalMarkers,
  onToggleSignalMarkers,
}: Props) {
  const containerRef = useRef<HTMLDivElement | null>(null)
  const chartRef = useRef<IChartApi | null>(null)
  const seriesRef = useRef<{
    candles: ISeriesApi<'Candlestick'>
    volume: ISeriesApi<'Histogram'>
  } | null>(null)
  const priceLinesRef = useRef<IPriceLine[]>([])
  const fittedViewKeyRef = useRef('')
  const appliedFocusKeyRef = useRef('')
  const [hoverIndex, setHoverIndex] = useState<number | null>(null)

  const barsQuery = useQuery({
    queryKey: ['backtest-bars', runId, activeSymbol],
    queryFn: () =>
      api<Bar[]>(
        `/api/backtests/${runId}/bars?symbol=${encodeURIComponent(activeSymbol)}`,
      ),
    enabled: Boolean(runId && activeSymbol && hasSnapshot && !isOptionRun),
    retry: false,
    staleTime: Infinity,
  })

  const normalizedBars = useMemo(
    () => normalizeBars(barsQuery.data || []),
    [barsQuery.data],
  )
  const barTimes = useMemo(
    () => normalizedBars.map((bar) => Number(bar.unix)),
    [normalizedBars],
  )
  const indexByTime = useMemo(
    () => new Map(normalizedBars.map((bar, idx) => [bar.unix, idx])),
    [normalizedBars],
  )
  const indexRef = useRef(indexByTime)

  const effectiveTimeframe = timeframe || normalizedBars[0]?.timeframe || '1Day'
  const daily = effectiveTimeframe === '1Day'
  const dailyRef = useRef(daily)

  useEffect(() => {
    indexRef.current = indexByTime
    dailyRef.current = daily
  }, [indexByTime, daily])

  const markers = useMemo(
    () =>
      buildChartMarkers(
        normalizedBars,
        trades,
        decisions,
        activeSymbol,
        showSignalMarkers,
      ),
    [normalizedBars, trades, decisions, activeSymbol, showSignalMarkers],
  )

  const nonFilledCount = useMemo(
    () =>
      (decisions || []).filter(
        (d) =>
          d.symbol.trim().toUpperCase() === activeSymbol.trim().toUpperCase() &&
          d.status !== 'filled',
      ).length,
    [decisions, activeSymbol],
  )

  const missingSnapshot =
    !hasSnapshot ||
    (barsQuery.error instanceof ApiError && barsQuery.error.status === 404)

  const chartReady =
    !isOptionRun &&
    !missingSnapshot &&
    !barsQuery.isLoading &&
    !barsQuery.error &&
    normalizedBars.length > 0

  // Create and destroy lightweight-charts instance when chart canvas mounts/unmounts.
  useEffect(() => {
    if (!chartReady || !containerRef.current) return
    const chart = createChart(containerRef.current, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: 'transparent' },
        textColor: '#849396',
        fontSize: 11,
      },
      grid: {
        vertLines: { color: 'rgba(148, 163, 184, 0.06)' },
        horzLines: { color: 'rgba(148, 163, 184, 0.08)' },
      },
      rightPriceScale: {
        borderColor: 'rgba(119, 150, 190, 0.2)',
        scaleMargins: { top: 0.1, bottom: 0.24 },
      },
      timeScale: {
        borderColor: 'rgba(119, 150, 190, 0.2)',
        timeVisible: !dailyRef.current,
        rightOffset: 6,
        tickMarkFormatter: (time: Time, type: number) =>
          dailyRef.current
            ? type === 0
              ? formatTradingDate(Number(time)).slice(0, 4)
              : formatTradingDate(Number(time), false)
            : formatShanghaiChartTick(Number(time)),
      },
      localization: {
        timeFormatter: (time: Time) =>
          dailyRef.current
            ? formatTradingDate(Number(time))
            : formatShanghaiDateTime(Number(time) * 1000),
      },
      crosshair: { mode: CrosshairMode.Normal },
    })

    const candles = chart.addCandlestickSeries({
      upColor: UP,
      downColor: DOWN,
      borderVisible: false,
      wickUpColor: UP,
      wickDownColor: DOWN,
    })
    const volume = chart.addHistogramSeries({
      priceFormat: { type: 'volume' },
      priceScaleId: 'volume',
      lastValueVisible: false,
      priceLineVisible: false,
    })
    chart
      .priceScale('volume')
      .applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } })

    chart.subscribeCrosshairMove((param) => {
      const idx =
        param.time === undefined
          ? undefined
          : indexRef.current.get(param.time as UTCTimestamp)
      setHoverIndex(idx ?? null)
    })

    chartRef.current = chart
    seriesRef.current = { candles, volume }
    fittedViewKeyRef.current = ''
    appliedFocusKeyRef.current = ''

    return () => {
      priceLinesRef.current = []
      chart.remove()
      chartRef.current = null
      seriesRef.current = null
      fittedViewKeyRef.current = ''
      appliedFocusKeyRef.current = ''
    }
  }, [chartReady])

  // Update candlestick & volume data when symbol or bars change.
  const viewKey = `${runId}:${activeSymbol}`
  useEffect(() => {
    const series = seriesRef.current
    if (!series || !normalizedBars.length) return

    series.candles.setData(
      normalizedBars.map((bar) => ({
        time: bar.unix,
        open: bar.open,
        high: bar.high,
        low: bar.low,
        close: bar.close,
      })),
    )
    series.volume.setData(
      normalizedBars.map((bar) => ({
        time: bar.unix,
        value: bar.volume,
        color:
          bar.close >= bar.open
            ? 'rgba(16, 185, 129, 0.35)'
            : 'rgba(244, 63, 94, 0.35)',
      })),
    )
    setHoverIndex(null)

    if (fittedViewKeyRef.current !== viewKey) {
      const focusMatchesSymbol =
        selectedFocus &&
        selectedFocus.symbol.trim().toUpperCase() ===
          activeSymbol.trim().toUpperCase()
      if (!focusMatchesSymbol) {
        const range =
          normalizedBars.length > 150
            ? {
                from: normalizedBars.length - 150,
                to: normalizedBars.length + 4,
              }
            : { from: 0, to: Math.max(normalizedBars.length - 1, 1) + 4 }
        chartRef.current?.timeScale().setVisibleLogicalRange(range)
      }
      fittedViewKeyRef.current = viewKey
    }
  }, [normalizedBars, viewKey, activeSymbol, selectedFocus])

  // Update timeVisible option when timeframe changes.
  useEffect(() => {
    chartRef.current?.applyOptions({ timeScale: { timeVisible: !daily } })
  }, [daily])

  // Update markers in isolation so toggling rejected/unfilled signal markers never resets zoom.
  useEffect(() => {
    seriesRef.current?.candles.setMarkers(markers)
  }, [markers])

  // Draw horizontal entry/exit price lines and center the visible range on selectedFocus.
  useEffect(() => {
    const series = seriesRef.current
    const chart = chartRef.current
    if (!series || !chart) return

    // Clear previous price lines
    for (const line of priceLinesRef.current) {
      try {
        series.candles.removePriceLine(line)
      } catch {
        // Ignore already-removed lines
      }
    }
    priceLinesRef.current = []

    if (
      !selectedFocus ||
      selectedFocus.symbol.trim().toUpperCase() !==
        activeSymbol.trim().toUpperCase() ||
      !barTimes.length
    ) {
      return
    }

    if (selectedFocus.kind === 'trade') {
      if (Number.isFinite(selectedFocus.entryPrice)) {
        priceLinesRef.current.push(
          series.candles.createPriceLine({
            price: selectedFocus.entryPrice,
            color: selectedFocus.side === 'short' ? '#f59e0b' : '#10b981',
            lineWidth: 1,
            lineStyle: LineStyle.Dashed,
            axisLabelVisible: true,
            title: selectedFocus.side === 'short' ? '开空' : '买入',
          }),
        )
      }
      if (Number.isFinite(selectedFocus.exitPrice)) {
        const isStop = Boolean(selectedFocus.reason?.includes('止损'))
        priceLinesRef.current.push(
          series.candles.createPriceLine({
            price: selectedFocus.exitPrice,
            color: isStop ? '#f43f5e' : '#00e5ff',
            lineWidth: 1,
            lineStyle: LineStyle.Dashed,
            axisLabelVisible: true,
            title:
              selectedFocus.reason ||
              (selectedFocus.side === 'short' ? '平空' : '离场'),
          }),
        )
      }
    } else {
      const price = selectedFocus.fillPrice ?? selectedFocus.signalPrice
      if (price != null && Number.isFinite(price)) {
        priceLinesRef.current.push(
          series.candles.createPriceLine({
            price,
            color: selectedFocus.status === 'rejected' ? '#f43f5e' : '#00e5ff',
            lineWidth: 1,
            lineStyle: LineStyle.Dashed,
            axisLabelVisible: true,
            title: selectedFocus.status === 'rejected' ? '风控拒绝' : '信号价',
          }),
        )
      }
    }

    const focusKey = `${selectedFocus.id}:${activeSymbol}:${barTimes.length}`
    if (appliedFocusKeyRef.current !== focusKey) {
      const range = computeFocusRange(barTimes, selectedFocus)
      if (range) {
        chart.timeScale().setVisibleLogicalRange(range)
      }
      appliedFocusKeyRef.current = focusKey
    }
  }, [selectedFocus, activeSymbol, barTimes])

  const displayBar = normalizedBars[hoverIndex ?? normalizedBars.length - 1]
  const { getTabProps, getPanelProps } = useTablist({
    ids: symbols,
    activeId: activeSymbol,
    onSelect: onSelectSymbol,
  })
  const chartPanelProps =
    symbols.length > 0 && activeSymbol ? getPanelProps(activeSymbol) : {}

  return (
    <Card className="backtest-chart-card">
      <div className="backtest-chart-header">
        <div className="backtest-chart-title-group">
          <h2>K线与交易标记</h2>
          {symbols.length > 0 && (
            <div
              className="segmented backtest-symbol-tabs"
              role="tablist"
              aria-label="回测标的K线切换"
            >
              {symbols.map((sym) => (
                <button
                  key={sym}
                  type="button"
                  className={sym === activeSymbol ? 'active' : ''}
                  {...getTabProps(sym)}
                >
                  {sym}
                </button>
              ))}
            </div>
          )}
        </div>
        <div className="backtest-chart-controls">
          {selectedFocus && (
            <div
              className="selected-focus-pill"
              data-testid="selected-focus-pill"
            >
              <span>{formatFocusSummary(selectedFocus)}</span>
              {onClearFocus && (
                <button
                  type="button"
                  className="selected-focus-clear"
                  aria-label="清除当前定位"
                  onClick={onClearFocus}
                >
                  <X size={13} />
                </button>
              )}
            </div>
          )}
          {!isOptionRun && !missingSnapshot && (
            <button
              type="button"
              className={`backtest-signal-toggle ${showSignalMarkers ? 'active' : ''}`}
              aria-pressed={showSignalMarkers}
              onClick={onToggleSignalMarkers}
            >
              {showSignalMarkers ? <Eye size={14} /> : <EyeOff size={14} />}
              <span>
                显示风控拒绝信号
                {nonFilledCount > 0 ? ` (${nonFilledCount})` : ''}
              </span>
            </button>
          )}
        </div>
      </div>

      <div className="backtest-chart-body" {...chartPanelProps}>
        {isOptionRun ? (
          <Empty
            title="期权回测暂不支持合约 K 线图表"
            detail="当前仅支持股票与 ETF 回测的冻结快照 K 线展示，净值曲线与交易明细仍可正常查看。"
          />
        ) : missingSnapshot ? (
          <Empty
            title="此历史回测未保存行情快照"
            detail="该记录为旧版本回测或缺少冻结的 BacktestArtifact 快照，无法加载历史 K 线。请重新运行回测以启用 K 线与交易定位功能。"
          />
        ) : barsQuery.isLoading ? (
          <Loading label={`正在加载 ${activeSymbol} 冻结快照 K 线...`} />
        ) : barsQuery.error ? (
          <ErrorPanel
            message={
              barsQuery.error instanceof ApiError
                ? barsQuery.error.message
                : (barsQuery.error as Error).message
            }
          />
        ) : !normalizedBars.length ? (
          <Empty title={`${activeSymbol} 快照中没有可用的 K 线数据`} />
        ) : (
          <div className="backtest-chart-stage">
            {displayBar && (
              <div className="market-legend backtest-ohlc-legend">
                <div className="market-legend-row">
                  <span>
                    开{' '}
                    <b
                      className={
                        displayBar.close >= displayBar.open
                          ? 'positive'
                          : 'negative'
                      }
                    >
                      {displayBar.open.toFixed(2)}
                    </b>
                  </span>
                  <span>
                    高 <b className="positive">{displayBar.high.toFixed(2)}</b>
                  </span>
                  <span>
                    低 <b className="negative">{displayBar.low.toFixed(2)}</b>
                  </span>
                  <span>
                    收{' '}
                    <b
                      className={
                        displayBar.close >= displayBar.open
                          ? 'positive'
                          : 'negative'
                      }
                    >
                      {displayBar.close.toFixed(2)}
                    </b>
                  </span>
                  <span>
                    成交量 <b>{compactVolume(displayBar.volume)}</b>
                  </span>
                </div>
              </div>
            )}
            <div
              ref={containerRef}
              className="backtest-chart-canvas"
              data-testid="backtest-chart-canvas"
            />
          </div>
        )}
      </div>
    </Card>
  )
}
