import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Backtests from './Backtests'
import { MemoryRouter } from 'react-router-dom'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({
  api,
  ApiError: class ApiError extends Error {},
  formatTime: () => '2026/7/10 12:00:00',
  money: (value: unknown) => `$${value}`,
  number: (value: unknown) => String(value ?? 0),
}))

const strategy = {
  id: 'strategy-1',
  name: '双均线趋势',
  description: '',
  template_key: null,
  is_template: false,
  enabled: false,
  version: 1,
  created_at: '2026-07-10T00:00:00Z',
  updated_at: '2026-07-10T00:00:00Z',
  definition: {
    version: 1,
    name: '双均线趋势',
    description: '',
    symbols: ['SPY'],
    timeframe: '1Day',
    warmup_bars: 220,
    schedule: { session: 'regular', weekdays: [0, 1, 2, 3, 4] },
    entry: { type: 'group', op: 'AND', children: [] },
    exit: { type: 'group', op: 'AND', children: [] },
    position: { mode: 'percent_equity', value: 10, allow_pyramiding: false, max_additions: 1 },
    order: { type: 'market', limit_offset_bps: 10, time_in_force: 'day', stop_loss: null, take_profit: null, trailing_stop: null },
    risk: { max_symbol_pct: 10, max_positions: 8, cooldown_bars: 1 },
  },
}

function renderPage(url = '/backtests') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<MemoryRouter initialEntries={[url]}><QueryClientProvider client={client}><Backtests /></QueryClientProvider></MemoryRouter>)
}

describe('Backtests', () => {
  beforeEach(() => {
    api.mockReset()
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/strategies') return Promise.resolve([strategy])
      if (path === '/api/backtests' && !init) return Promise.resolve([])
      if (path === '/api/backtests' && init?.method === 'POST') {
        return Promise.resolve({
          id: 'run-1', strategy_id: 'strategy-1', status: 'queued', parameters: JSON.parse(String(init.body)), metrics: {}, error: null,
          created_at: '2026-07-10T00:00:00Z', completed_at: null,
        })
      }
      if (path === '/api/backtests/run-1') {
        return Promise.resolve({ id: 'run-1', strategy_id: 'strategy-1', status: 'queued', parameters: { symbols: ['GOOGL'], benchmark: 'QQQ' }, metrics: {}, equity_curve: [], benchmark_curve: [], trades: [], error: null, created_at: '2026-07-10T00:00:00Z', completed_at: null })
      }
      return Promise.reject(new Error(`unexpected request ${path}`))
    })
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('submits an overridden stock and selectable ETF benchmark', async () => {
    renderPage()
    expect(await screen.findByRole('heading', { name: '回测实验室' })).toBeInTheDocument()
    await waitFor(() => expect(screen.getByLabelText('回测标的')).toHaveValue('SPY'))
    fireEvent.change(screen.getByLabelText('回测标的'), { target: { value: 'GOOGL' } })
    fireEvent.change(screen.getByLabelText('对比基准'), { target: { value: 'QQQ' } })
    fireEvent.click(screen.getByRole('button', { name: '运行回测' }))

    await waitFor(() => expect(api).toHaveBeenCalledWith('/api/backtests', expect.objectContaining({ method: 'POST' })))
    const call = api.mock.calls.find(([path, init]) => path === '/api/backtests' && init?.method === 'POST')
    const payload = JSON.parse(call?.[1]?.body as string)
    expect(payload.symbols).toEqual(['GOOGL'])
    expect(payload.benchmark).toBe('QQQ')
  })

  it('quick backtest selects the linked strategy instead of the first strategy', async () => {
    const original = api.getMockImplementation()!
    api.mockImplementation((path: string, init?: RequestInit) => path === '/api/strategies'
      ? Promise.resolve([strategy, { ...strategy, id: 'strategy-2', name: '第二策略', definition: { ...strategy.definition, symbols: ['AAPL', 'MSFT'] } }])
      : original(path, init))
    renderPage('/backtests?strategy=strategy-2')
    await waitFor(() => expect(screen.getByLabelText('选择策略')).toHaveValue('strategy-2'))
    expect(screen.getByLabelText('回测标的')).toHaveValue('AAPL, MSFT')
  })

  it('accepts an explicit quick-backtest symbol override', async () => {
    renderPage('/backtests?strategy=strategy-1&symbol=QQQ')
    await waitFor(() => expect(screen.getByLabelText('回测标的')).toHaveValue('QQQ'))
  })

  it('displays retryable ErrorPanel when backtest detail query fails instead of Empty', async () => {
    vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
    let detailCalls = 0
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/strategies') return Promise.resolve([strategy])
      if (path === '/api/backtests' && !init) {
        return Promise.resolve([{
          id: 'run-err',
          strategy_id: 'strategy-1',
          status: 'completed',
          parameters: { symbols: ['SPY'], benchmark: 'SPY' },
          metrics: { total_return_pct: 5 },
          error: null,
          created_at: '2026-07-10T00:00:00Z',
          completed_at: '2026-07-10T00:01:00Z',
        }])
      }
      if (path === '/api/backtests/run-err') {
        detailCalls += 1
        if (detailCalls === 1) return Promise.reject(new Error('回测详情接口 500'))
        return Promise.resolve({
          id: 'run-err',
          strategy_id: 'strategy-1',
          status: 'completed',
          parameters: { symbols: ['SPY'], benchmark: 'SPY' },
          metrics: { total_return_pct: 5, max_drawdown_pct: -2, win_rate_pct: 60 },
          equity_curve: [],
          benchmark_curve: [],
          trades: [],
          error: null,
          created_at: '2026-07-10T00:00:00Z',
          completed_at: '2026-07-10T00:01:00Z',
        })
      }
      if (path.startsWith('/api/research')) return Promise.resolve([])
      return Promise.resolve({})
    })

    renderPage()
    expect(await screen.findByText('暂时无法加载回测详情')).toBeInTheDocument()
    expect(screen.getByText('回测详情接口 500')).toBeInTheDocument()
    expect(screen.queryByText('还没有回测结果')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '重试' }))
    expect(await screen.findByText('完整绩效指标')).toBeInTheDocument()
  })
})
