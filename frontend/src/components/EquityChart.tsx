import { useEffect, useMemo, useRef, useState } from 'react'
import {
  AreaSeries,
  ColorType,
  CrosshairMode,
  LineSeries,
  LineStyle,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type LineWidth,
  type Time,
  type UTCTimestamp,
} from 'lightweight-charts'
import { formatShanghaiDate, parseUtcDate } from '../time'

type EquityPoint = { timestamp: string; equity: number }

type NormalizedEquityPoint = {
  time: UTCTimestamp
  value: number
  label: string
}

type HoverPoint = {
  label: string
  equity?: number
  compare?: number
  benchmark?: number
}

type HoverState = {
  time: UTCTimestamp
  x: number
  containerWidth: number
}

const EMPTY_BENCHMARK: EquityPoint[] = []
const BENCHMARK_LINE_WIDTH = 1.5 as unknown as LineWidth
const TOOLTIP_WIDTH = 196

function normalizeEquitySeries(points: EquityPoint[]): NormalizedEquityPoint[] {
  const byTime = new Map<number, { value: number; timestamp: string }>()
  for (const item of points) {
    if (!Number.isFinite(item.equity)) continue
    const ms = parseUtcDate(item.timestamp).getTime()
    if (Number.isNaN(ms)) continue
    const unix = Math.floor(ms / 1000)
    byTime.set(unix, { value: item.equity, timestamp: item.timestamp })
  }
  return Array.from(byTime.entries())
    .sort(([a], [b]) => a - b)
    .map(([unix, entry]) => ({
      time: unix as UTCTimestamp,
      value: entry.value,
      label: formatShanghaiDate(entry.timestamp),
    }))
}

function formatEquityValue(value: number): string {
  return value.toLocaleString('en-US', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })
}

export default function EquityChart({
  equity,
  benchmark = EMPTY_BENCHMARK,
  benchmarkLabel = '基准',
  primaryLabel = '策略净值',
  compareEquity = EMPTY_BENCHMARK,
  compareLabel = '对比策略',
  height = 310,
}: {
  equity: EquityPoint[]
  benchmark?: EquityPoint[]
  benchmarkLabel?: string
  primaryLabel?: string
  compareEquity?: Array<{ timestamp: string; equity: number }>
  compareLabel?: string
  height?: number
}) {
  const containerRef = useRef<HTMLDivElement | null>(null)
  const chartRef = useRef<IChartApi | null>(null)
  const seriesRef = useRef<{
    equity: ISeriesApi<'Area'>
    compare?: ISeriesApi<'Line'>
    benchmark: ISeriesApi<'Line'>
  } | null>(null)
  const [hover, setHover] = useState<HoverState | null>(null)

  const { equityData, benchmarkData, compareData, pointsByTime } =
    useMemo(() => {
      const normalizedEquity = normalizeEquitySeries(equity)
      const normalizedBenchmark = normalizeEquitySeries(benchmark)
      const lookup = new Map<UTCTimestamp, HoverPoint>()

      for (const point of normalizedEquity) {
        lookup.set(point.time, {
          label: point.label,
          equity: point.value,
        })
      }
      for (const point of normalizedBenchmark) {
        const existing = lookup.get(point.time)
        if (existing) {
          existing.benchmark = point.value
        } else {
          lookup.set(point.time, {
            label: point.label,
            benchmark: point.value,
          })
        }
      }

      const compareData = normalizeEquitySeries(compareEquity).map(
        ({ time, value, label }) => {
          lookup.set(time, { label, ...lookup.get(time), compare: value })
          return { time, value }
        },
      )
      return {
        compareData,
        equityData: normalizedEquity.map(({ time, value }) => ({
          time,
          value,
        })),
        benchmarkData: normalizedBenchmark.map(({ time, value }) => ({
          time,
          value,
        })),
        pointsByTime: lookup,
      }
    }, [benchmark, equity, compareEquity])

  useEffect(() => {
    const container = containerRef.current
    if (!container) return

    const chart = createChart(container, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: 'transparent' },
        textColor: '#60748f',
        fontSize: 11,
      },
      grid: {
        vertLines: { visible: false },
        horzLines: { color: '#172437', style: LineStyle.Dashed },
      },
      rightPriceScale: {
        borderVisible: false,
        ticksVisible: false,
        scaleMargins: { top: 0.12, bottom: 0.08 },
      },
      timeScale: {
        borderVisible: false,
        ticksVisible: false,
        fixLeftEdge: true,
        fixRightEdge: true,
        tickMarkFormatter: (time: Time) =>
          formatShanghaiDate(Number(time) * 1000),
      },
      localization: {
        timeFormatter: (time: Time) => formatShanghaiDate(Number(time) * 1000),
      },
      crosshair: {
        mode: CrosshairMode.Normal,
      },
      handleScroll: false,
      handleScale: false,
      kineticScroll: { mouse: false, touch: false },
    })

    const equitySeries = chart.addSeries(AreaSeries, {
      lineColor: '#3df6de',
      lineWidth: 2,
      topColor: 'rgba(61, 246, 222, 0.35)',
      bottomColor: 'rgba(61, 246, 222, 0)',
      lastValueVisible: false,
      priceLineVisible: false,
      crosshairMarkerVisible: true,
      crosshairMarkerRadius: 4,
    })

    const benchmarkSeries = chart.addSeries(LineSeries, {
      color: '#a775ff',
      lineWidth: BENCHMARK_LINE_WIDTH,
      lastValueVisible: false,
      priceLineVisible: false,
      crosshairMarkerVisible: true,
      crosshairMarkerRadius: 3,
      visible: false,
    })

    chart.subscribeCrosshairMove((param) => {
      if (
        param.time === undefined ||
        (param.point !== undefined && (param.point.x < 0 || param.point.y < 0))
      ) {
        setHover(null)
        return
      }
      setHover({
        time: param.time as UTCTimestamp,
        x: param.point?.x ?? 0,
        containerWidth: containerRef.current?.clientWidth ?? 0,
      })
    })

    chartRef.current = chart
    seriesRef.current = {
      equity: equitySeries,
      benchmark: benchmarkSeries,
    }

    return () => {
      chart.remove()
      chartRef.current = null
      seriesRef.current = null
    }
  }, [])

  useEffect(() => {
    const series = seriesRef.current
    const chart = chartRef.current
    if (!series || !chart) return

    if (compareData.length && !series.compare)
      series.compare = chart.addSeries(LineSeries, {
        color: '#ffac42',
        lineWidth: 2,
        priceLineVisible: false,
        lastValueVisible: false,
      })
    series.compare?.setData(compareData)
    series.equity.setData(equityData)
    series.benchmark.applyOptions({ visible: benchmarkData.length > 0 })
    series.benchmark.setData(benchmarkData)

    if (equityData.length > 0 || benchmarkData.length > 0) {
      chart.timeScale().fitContent()
    }
  }, [equityData, benchmarkData, compareData])

  const hoveredPoint = hover ? pointsByTime.get(hover.time) : undefined
  const tooltipLeft =
    hover && hover.containerWidth > 0
      ? hover.x + 14 + TOOLTIP_WIDTH > hover.containerWidth
        ? Math.max(8, hover.x - TOOLTIP_WIDTH - 14)
        : Math.max(8, hover.x + 14)
      : 12

  return (
    <div className="chart-frame" style={{ height, minHeight: height }}>
      <div
        ref={containerRef}
        className="equity-chart-canvas"
        style={{ height, minHeight: height }}
        data-testid="equity-chart-canvas"
      />
      {hoveredPoint && (
        <div
          className="equity-chart-tooltip"
          data-testid="equity-chart-tooltip"
          style={{ left: tooltipLeft }}
        >
          <div className="equity-chart-tooltip-date">{hoveredPoint.label}</div>
          {hoveredPoint.equity !== undefined && (
            <div className="equity-chart-tooltip-row">
              <span
                className="equity-chart-tooltip-dot"
                style={{ background: '#3df6de' }}
              />
              <span className="equity-chart-tooltip-label">{primaryLabel}</span>
              <span className="equity-chart-tooltip-value">
                {formatEquityValue(hoveredPoint.equity)}
              </span>
            </div>
          )}
          {hoveredPoint.compare !== undefined && (
            <div className="equity-chart-tooltip-row">
              {compareLabel} {formatEquityValue(hoveredPoint.compare)}
            </div>
          )}
          {benchmarkData.length > 0 && hoveredPoint.benchmark !== undefined && (
            <div className="equity-chart-tooltip-row">
              <span
                className="equity-chart-tooltip-dot"
                style={{ background: '#a775ff' }}
              />
              <span className="equity-chart-tooltip-label">
                {benchmarkLabel} 基准
              </span>
              <span className="equity-chart-tooltip-value">
                {formatEquityValue(hoveredPoint.benchmark)}
              </span>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
