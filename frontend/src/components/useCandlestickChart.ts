import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type Dispatch,
  type RefObject,
  type SetStateAction,
} from 'react'
import {
  CandlestickSeries,
  ColorType,
  CrosshairMode,
  HistogramSeries,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type Time,
  type UTCTimestamp,
} from 'lightweight-charts'
import {
  formatShanghaiChartTick,
  formatShanghaiDateTime,
  formatTradingDate,
} from '../time'

export type CandlestickBar = {
  time: UTCTimestamp
  open: number
  high: number
  low: number
  close: number
  volume: number
}

export type UseCandlestickChartOptions = {
  bars: readonly CandlestickBar[]
  daily: boolean
  ready?: boolean
  initialTimeVisible?: boolean
  upColor: string
  downColor: string
  volumeUpColor: string
  volumeDownColor: string
  textColor: string
  vertGridColor: string
  horzGridColor: string
  borderColor: string
  rightPriceScaleMargins?: { top: number; bottom: number }
  onChartCreated?: (chart: IChartApi) => void
  onChartCleanup?: () => void
}

export type UseCandlestickChartResult = {
  containerRef: RefObject<HTMLDivElement | null>
  chartRef: RefObject<IChartApi | null>
  candlesRef: RefObject<ISeriesApi<'Candlestick'> | null>
  volumeRef: RefObject<ISeriesApi<'Histogram'> | null>
  hoverIndex: number | null
  setHoverIndex: Dispatch<SetStateAction<number | null>>
}

const DEFAULT_RIGHT_PRICE_SCALE_MARGINS = { top: 0.1, bottom: 0.24 }

export function useCandlestickChart(
  options: UseCandlestickChartOptions,
): UseCandlestickChartResult {
  const {
    bars,
    daily,
    ready = true,
    initialTimeVisible,
    upColor,
    downColor,
    volumeUpColor,
    volumeDownColor,
    textColor,
    vertGridColor,
    horzGridColor,
    borderColor,
    rightPriceScaleMargins = DEFAULT_RIGHT_PRICE_SCALE_MARGINS,
    onChartCreated,
    onChartCleanup,
  } = options

  const containerRef = useRef<HTMLDivElement | null>(null)
  const chartRef = useRef<IChartApi | null>(null)
  const candlesRef = useRef<ISeriesApi<'Candlestick'> | null>(null)
  const volumeRef = useRef<ISeriesApi<'Histogram'> | null>(null)
  const [hoverIndex, setHoverIndex] = useState<number | null>(null)

  const indexByTime = useMemo(
    () => new Map(bars.map((bar, idx) => [bar.time, idx])),
    [bars],
  )
  const indexRef = useRef(indexByTime)
  const dailyRef = useRef(daily)
  const configRef = useRef({
    initialTimeVisible,
    upColor,
    downColor,
    textColor,
    vertGridColor,
    horzGridColor,
    borderColor,
    rightPriceScaleMargins,
    onChartCreated,
    onChartCleanup,
  })

  useEffect(() => {
    indexRef.current = indexByTime
    dailyRef.current = daily
  }, [indexByTime, daily])

  useEffect(() => {
    configRef.current = {
      initialTimeVisible,
      upColor,
      downColor,
      textColor,
      vertGridColor,
      horzGridColor,
      borderColor,
      rightPriceScaleMargins,
      onChartCreated,
      onChartCleanup,
    }
  })

  // Create and destroy lightweight-charts instance when ready/container mounts/unmounts.
  useEffect(() => {
    if (!ready || !containerRef.current) return
    const cfg = configRef.current
    const chart = createChart(containerRef.current, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: 'transparent' },
        textColor: cfg.textColor,
        fontSize: 11,
      },
      grid: {
        vertLines: { color: cfg.vertGridColor },
        horzLines: { color: cfg.horzGridColor },
      },
      rightPriceScale: {
        borderColor: cfg.borderColor,
        scaleMargins: cfg.rightPriceScaleMargins,
      },
      timeScale: {
        borderColor: cfg.borderColor,
        timeVisible:
          cfg.initialTimeVisible !== undefined
            ? cfg.initialTimeVisible
            : !dailyRef.current,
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

    const candles = chart.addSeries(CandlestickSeries, {
      upColor: cfg.upColor,
      downColor: cfg.downColor,
      borderVisible: false,
      wickUpColor: cfg.upColor,
      wickDownColor: cfg.downColor,
    })
    const volume = chart.addSeries(HistogramSeries, {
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
    candlesRef.current = candles
    volumeRef.current = volume
    cfg.onChartCreated?.(chart)

    return () => {
      configRef.current.onChartCleanup?.()
      chart.remove()
      chartRef.current = null
      candlesRef.current = null
      volumeRef.current = null
    }
  }, [ready])

  // Populate candlestick and volume histogram series when bars change.
  useEffect(() => {
    const candles = candlesRef.current
    const volume = volumeRef.current
    if (!candles || !volume) return

    candles.setData(
      bars.map((bar) => ({
        time: bar.time,
        open: bar.open,
        high: bar.high,
        low: bar.low,
        close: bar.close,
      })),
    )
    volume.setData(
      bars.map((bar) => ({
        time: bar.time,
        value: bar.volume,
        color: bar.close >= bar.open ? volumeUpColor : volumeDownColor,
      })),
    )
  }, [bars, ready, volumeUpColor, volumeDownColor])

  // Update timeVisible option when timeframe changes.
  useEffect(() => {
    chartRef.current?.applyOptions({ timeScale: { timeVisible: !daily } })
  }, [daily, ready])

  return {
    containerRef,
    chartRef,
    candlesRef,
    volumeRef,
    hoverIndex,
    setHoverIndex,
  }
}
