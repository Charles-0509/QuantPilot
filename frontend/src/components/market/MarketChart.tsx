import { memo, useEffect, useMemo, useRef } from 'react'
import {
  LineSeries,
  type ISeriesApi,
  type UTCTimestamp,
} from 'lightweight-charts'
import { formatCompactVolume } from '../../format'
import { parseUtcDate } from '../../time'
import {
  useCandlestickChart,
  type CandlestickBar,
} from '../useCandlestickChart'
import { MA_LINES, sma, type Bar } from './indicators'

const UP = '#26c6a2'
const DOWN = '#f2566f'

function toTime(bar: Bar) {
  return Math.floor(
    parseUtcDate(bar.timestamp).getTime() / 1000,
  ) as UTCTimestamp
}

function MarketChart({
  bars,
  viewKey,
  visibleMa,
  daily = false,
}: {
  bars: Bar[]
  viewKey: string
  visibleMa: Record<number, boolean>
  daily?: boolean
}) {
  const maRef = useRef<Record<number, ISeriesApi<'Line'>> | null>(null)
  const fittedKey = useRef('')
  const averages = useMemo(
    () =>
      Object.fromEntries(
        MA_LINES.map(({ period }) => [
          period,
          sma(
            bars.map((bar) => bar.close),
            period,
          ),
        ]),
      ),
    [bars],
  )
  const chartBars = useMemo<CandlestickBar[]>(
    () =>
      bars.map((bar) => ({
        time: toTime(bar),
        open: bar.open,
        high: bar.high,
        low: bar.low,
        close: bar.close,
        volume: bar.volume,
      })),
    [bars],
  )

  const { containerRef, chartRef, hoverIndex } = useCandlestickChart({
    bars: chartBars,
    daily,
    initialTimeVisible: true,
    upColor: UP,
    downColor: DOWN,
    volumeUpColor: `${UP}66`,
    volumeDownColor: `${DOWN}66`,
    textColor: '#8a9ab0',
    vertGridColor: 'rgba(120,140,170,.07)',
    horzGridColor: 'rgba(120,140,170,.07)',
    borderColor: 'rgba(120,140,170,.2)',
    rightPriceScaleMargins: { top: 0.08, bottom: 0.24 },
    onChartCreated: (chart) => {
      maRef.current = Object.fromEntries(
        MA_LINES.map(({ period, color }) => [
          period,
          chart.addSeries(LineSeries, {
            color,
            lineWidth: 2,
            priceLineVisible: false,
            crosshairMarkerVisible: false,
            lastValueVisible: true,
          }),
        ]),
      ) as Record<number, ISeriesApi<'Line'>>
    },
    onChartCleanup: () => {
      maRef.current = null
      fittedKey.current = ''
    },
  })

  useEffect(() => {
    const ma = maRef.current
    if (!ma) return
    MA_LINES.forEach(({ period }) =>
      ma[period].setData(
        chartBars.flatMap((bar, index) => {
          const value = averages[period][index]
          return value == null ? [] : [{ time: bar.time, value }]
        }),
      ),
    )
    if (chartBars.length && fittedKey.current !== viewKey) {
      // New symbol/timeframe: show the latest ~150 bars; refreshes keep the user's zoom.
      chartRef.current?.timeScale().setVisibleLogicalRange({
        from: Math.max(0, chartBars.length - 150),
        to: chartBars.length + 5,
      })
      fittedKey.current = viewKey
    }
  }, [chartBars, averages, viewKey, chartRef])

  useEffect(() => {
    MA_LINES.forEach(({ period }) =>
      maRef.current?.[period].applyOptions({
        visible: visibleMa[period],
      }),
    )
  }, [visibleMa])

  const index = hoverIndex ?? bars.length - 1
  const bar = bars[index]
  const previous = bars[index - 1]
  const change = bar && previous ? bar.close - previous.close : null
  return (
    <div className="market-chart">
      <div ref={containerRef} className="market-chart-canvas" />
      {bar && (
        <div className="market-legend">
          <div className="market-legend-row">
            <span>
              开{' '}
              <b className={bar.close >= bar.open ? 'positive' : 'negative'}>
                {bar.open.toFixed(2)}
              </b>
            </span>
            <span>
              高{' '}
              <b className={bar.close >= bar.open ? 'positive' : 'negative'}>
                {bar.high.toFixed(2)}
              </b>
            </span>
            <span>
              低{' '}
              <b className={bar.close >= bar.open ? 'positive' : 'negative'}>
                {bar.low.toFixed(2)}
              </b>
            </span>
            <span>
              收{' '}
              <b className={bar.close >= bar.open ? 'positive' : 'negative'}>
                {bar.close.toFixed(2)}
              </b>
            </span>
            {change != null && (
              <b className={change >= 0 ? 'positive' : 'negative'}>
                {change >= 0 ? '+' : ''}
                {change.toFixed(2)} (
                {((change / previous.close) * 100).toFixed(2)}%)
              </b>
            )}
          </div>
          <div className="market-legend-row">
            <span>
              成交量 <b>{formatCompactVolume(bar.volume)}</b>
            </span>
            {MA_LINES.filter(({ period }) => visibleMa[period]).map(
              ({ period, color }) => (
                <span key={period}>
                  MA{period}{' '}
                  <b style={{ color }}>
                    {averages[period][index]?.toFixed(2) ?? '—'}
                  </b>
                </span>
              ),
            )}
          </div>
        </div>
      )}
    </div>
  )
}

export default memo(MarketChart)
