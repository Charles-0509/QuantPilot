import { useEffect, useMemo, useRef } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  LineStyle,
  createSeriesMarkers,
  type IPriceLine,
  type ISeriesMarkersPluginApi,
  type Time,
} from 'lightweight-charts'
import { Eye, EyeOff, X } from 'lucide-react'
import { api, ApiError } from '../api'
import { formatCompactVolume } from '../format'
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
import { useCandlestickChart, type CandlestickBar } from './useCandlestickChart'

const UP = '#10b981'
const DOWN = '#f43f5e'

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
  const priceLinesRef = useRef<IPriceLine[]>([])
  const markersPluginRef = useRef<ISeriesMarkersPluginApi<Time> | null>(null)
  const fittedViewKeyRef = useRef('')
  const appliedFocusKeyRef = useRef('')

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
  const chartBars = useMemo<CandlestickBar[]>(
    () =>
      normalizedBars.map((bar) => ({
        time: bar.unix,
        open: bar.open,
        high: bar.high,
        low: bar.low,
        close: bar.close,
        volume: bar.volume,
      })),
    [normalizedBars],
  )

  const effectiveTimeframe = timeframe || normalizedBars[0]?.timeframe || '1Day'
  const daily = effectiveTimeframe === '1Day'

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

  const { containerRef, chartRef, candlesRef, hoverIndex, setHoverIndex } =
    useCandlestickChart({
      bars: chartBars,
      daily,
      ready: chartReady,
      upColor: UP,
      downColor: DOWN,
      volumeUpColor: 'rgba(16, 185, 129, 0.35)',
      volumeDownColor: 'rgba(244, 63, 94, 0.35)',
      textColor: '#849396',
      vertGridColor: 'rgba(148, 163, 184, 0.06)',
      horzGridColor: 'rgba(148, 163, 184, 0.08)',
      borderColor: 'rgba(119, 150, 190, 0.2)',
      rightPriceScaleMargins: { top: 0.1, bottom: 0.24 },
      onChartCreated: () => {
        fittedViewKeyRef.current = ''
        appliedFocusKeyRef.current = ''
      },
      onChartCleanup: () => {
        markersPluginRef.current?.detach()
        markersPluginRef.current = null
        priceLinesRef.current = []
        fittedViewKeyRef.current = ''
        appliedFocusKeyRef.current = ''
      },
    })

  // Fit initial visible range when symbol or bars change.
  const viewKey = `${runId}:${activeSymbol}`
  useEffect(() => {
    if (!candlesRef.current || !normalizedBars.length) return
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
  }, [
    normalizedBars,
    viewKey,
    activeSymbol,
    selectedFocus,
    candlesRef,
    chartRef,
    setHoverIndex,
  ])

  // Update markers in isolation so toggling rejected/unfilled signal markers never resets zoom.
  useEffect(() => {
    const candles = candlesRef.current
    if (!candles) return
    if (!markersPluginRef.current) {
      markersPluginRef.current = createSeriesMarkers(candles, markers)
    } else {
      markersPluginRef.current.setMarkers(markers)
    }
  }, [markers, candlesRef, chartReady])

  // Draw horizontal entry/exit price lines and center the visible range on selectedFocus.
  useEffect(() => {
    const candles = candlesRef.current
    const chart = chartRef.current
    if (!candles || !chart) return

    // Clear previous price lines
    for (const line of priceLinesRef.current) {
      try {
        candles.removePriceLine(line)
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
          candles.createPriceLine({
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
          candles.createPriceLine({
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
          candles.createPriceLine({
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
  }, [selectedFocus, activeSymbol, barTimes, candlesRef, chartRef])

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
            error={barsQuery.error}
            onRetry={() => barsQuery.refetch()}
            retrying={barsQuery.isFetching}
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
                    成交量 <b>{formatCompactVolume(displayBar.volume)}</b>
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
