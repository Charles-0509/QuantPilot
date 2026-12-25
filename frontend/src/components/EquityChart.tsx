import { useMemo } from 'react'
import {
  Area,
  AreaChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { formatShanghaiDate } from '../time'

const EMPTY_BENCHMARK: Array<{ timestamp: string; equity: number }> = []

export default function EquityChart({
  equity,
  benchmark = EMPTY_BENCHMARK,
  benchmarkLabel = '基准',
  primaryLabel = '策略净值',
  compareEquity = EMPTY_BENCHMARK,
  compareLabel = '对比策略',
  height = 310,
}: {
  equity: Array<{ timestamp: string; equity: number }>
  benchmark?: Array<{ timestamp: string; equity: number }>
  benchmarkLabel?: string
  primaryLabel?: string
  compareEquity?: Array<{ timestamp: string; equity: number }>
  compareLabel?: string
  height?: number
}) {
  const data = useMemo(() => {
    const benchmarkMap = new Map(
      benchmark.map((item) => [item.timestamp, item.equity]),
    )
    if (compareEquity.length === 0) {
      return equity.map((item) => ({
        ...item,
        label: formatShanghaiDate(item.timestamp),
        benchmark: benchmarkMap.get(item.timestamp),
        compare: undefined as number | undefined,
      }))
    }
    const primaryMap = new Map(
      equity.map((item) => [item.timestamp, item.equity]),
    )
    const compareMap = new Map(
      compareEquity.map((item) => [item.timestamp, item.equity]),
    )
    const timestamps = Array.from(
      new Set([
        ...equity.map((item) => item.timestamp),
        ...compareEquity.map((item) => item.timestamp),
      ]),
    ).sort()
    return timestamps.map((timestamp) => ({
      timestamp,
      label: formatShanghaiDate(timestamp),
      equity: primaryMap.get(timestamp),
      benchmark: benchmarkMap.get(timestamp),
      compare: compareMap.get(timestamp),
    }))
  }, [benchmark, compareEquity, equity])
  return (
    <div className="chart-frame">
      <ResponsiveContainer width="100%" height={height}>
        <AreaChart
          data={data}
          margin={{ top: 12, right: 8, left: 8, bottom: 0 }}
        >
          <defs>
            <linearGradient id="equityFill" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="#3df6de" stopOpacity={0.35} />
              <stop offset="100%" stopColor="#3df6de" stopOpacity={0} />
            </linearGradient>
          </defs>
          <CartesianGrid
            stroke="#172437"
            strokeDasharray="3 7"
            vertical={false}
          />
          <XAxis
            dataKey="label"
            stroke="#60748f"
            tickLine={false}
            axisLine={false}
            minTickGap={40}
          />
          <YAxis
            stroke="#60748f"
            tickLine={false}
            axisLine={false}
            width={70}
          />
          <Tooltip
            contentStyle={{
              background: '#0b1320',
              border: '1px solid #24354d',
              borderRadius: 12,
            }}
          />
          <Area
            name={primaryLabel}
            type="monotone"
            dataKey="equity"
            stroke="#3df6de"
            strokeWidth={2}
            fill="url(#equityFill)"
            connectNulls
            isAnimationActive={false}
          />
          {compareEquity.length > 0 && (
            <Area
              name={compareLabel}
              type="monotone"
              dataKey="compare"
              stroke="#f2bd5c"
              fill="transparent"
              strokeWidth={2}
              connectNulls
              isAnimationActive={false}
            />
          )}
          {benchmark.length > 0 && (
            <Area
              name={`${benchmarkLabel} 基准`}
              type="monotone"
              dataKey="benchmark"
              stroke="#a775ff"
              fill="transparent"
              strokeWidth={1.5}
              connectNulls
              isAnimationActive={false}
            />
          )}
        </AreaChart>
      </ResponsiveContainer>
    </div>
  )
}
