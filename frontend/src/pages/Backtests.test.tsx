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
vi.mock('../components/EquityChart', () => ({ default: () => <div>curve</div> }))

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

  it('pre-fills symbol from ?symbol= even when ?strategy= is absent', async () => {
    renderPage('/backtests?symbol=nvda')
    await waitFor(() => expect(screen.getByLabelText('回测标的')).toHaveValue('NVDA'))
  })

  it('syncs the active strategy selector with ResearchPanel', async () => {
    const second = { ...strategy, id: 'strategy-2', name: '第二策略', definition: { ...strategy.definition, symbols: ['AAPL'] } }
    api.mockImplementation((path: string) => {
      if (path === '/api/strategies') return Promise.resolve([strategy, second])
      if (path === '/api/backtests') return Promise.resolve([])
      if (path === '/api/research/studies') return Promise.resolve([])
      return Promise.resolve([])
    })
    renderPage('/backtests')
    await waitFor(() => expect(screen.getByLabelText('选择策略')).toHaveValue('strategy-1'))
    expect(screen.getByLabelText('研究策略')).toHaveValue('strategy-1')

    fireEvent.change(screen.getByLabelText('选择策略'), { target: { value: 'strategy-2' } })
    await waitFor(() => expect(screen.getByLabelText('研究策略')).toHaveValue('strategy-2'))
    expect(screen.getByText(/已同步当前策略：第二策略/)).toBeInTheDocument()
  })

  it('shows completed backtest handoff bar with edit, inline enable, trading, and research links for custom strategies', async () => {
    let enabled = false
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/strategies') return Promise.resolve([{ ...strategy, enabled }])
      if (path === '/api/backtests') return Promise.resolve([{
        id: 'run-done', strategy_id: 'strategy-1', status: 'completed',
        parameters: { symbols: ['SPY'], benchmark: 'SPY' },
        metrics: { total_return_pct: 18.42, max_drawdown_pct: -5.18, sharpe: 1.84, win_rate_pct: 61.5 },
        error: null, created_at: '2026-07-10T00:00:00Z', completed_at: '2026-07-10T00:01:00Z',
      }])
      if (path === '/api/backtests/run-done') return Promise.resolve({
        id: 'run-done', strategy_id: 'strategy-1', status: 'completed',
        parameters: { symbols: ['SPY'], benchmark: 'SPY' },
        metrics: { total_return_pct: 18.42, max_drawdown_pct: -5.18, sharpe: 1.84, win_rate_pct: 61.5 },
        equity_curve: [], benchmark_curve: [], trades: [], error: null,
        created_at: '2026-07-10T00:00:00Z', completed_at: '2026-07-10T00:01:00Z',
      })
      if (path === '/api/strategies/strategy-1/enable' && init?.method === 'POST') {
        enabled = true
        return Promise.resolve({ ...strategy, enabled: true })
      }
      if (path === '/api/research/studies') return Promise.resolve([])
      return Promise.resolve([])
    })

    renderPage('/backtests')
    expect(await screen.findByText('下一步操作 · 双均线趋势')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /编辑策略/ })).toHaveAttribute('href', '/strategies/strategy-1')
    expect(screen.getByRole('link', { name: /前往自动交易/ })).toHaveAttribute('href', '/trading?strategy=strategy-1')
    expect(screen.getByRole('link', { name: /跳到样本外检验/ })).toHaveAttribute('href', '#oos-section')

    fireEvent.click(screen.getByRole('button', { name: /启用模拟交易/ }))
    await waitFor(() => expect(api).toHaveBeenCalledWith('/api/strategies/strategy-1/enable', expect.objectContaining({ method: 'POST' })))
    expect(await screen.findByRole('button', { name: /停止模拟交易/ })).toBeInTheDocument()
  })

  it('hides inline enable button in completed handoff bar for built-in templates', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/strategies') return Promise.resolve([{ ...strategy, id: 'tpl-1', is_template: true, name: '内置模板策略' }])
      if (path === '/api/backtests') return Promise.resolve([{
        id: 'run-tpl', strategy_id: 'tpl-1', status: 'completed',
        parameters: { symbols: ['SPY'], benchmark: 'SPY' }, metrics: {}, error: null,
        created_at: '2026-07-10T00:00:00Z', completed_at: '2026-07-10T00:01:00Z',
      }])
      if (path === '/api/backtests/run-tpl') return Promise.resolve({
        id: 'run-tpl', strategy_id: 'tpl-1', status: 'completed',
        parameters: { symbols: ['SPY'], benchmark: 'SPY' }, metrics: {},
        equity_curve: [], benchmark_curve: [], trades: [], error: null,
        created_at: '2026-07-10T00:00:00Z', completed_at: '2026-07-10T00:01:00Z',
      })
      if (path === '/api/research/studies') return Promise.resolve([])
      return Promise.resolve([])
    })

    renderPage('/backtests')
    expect(await screen.findByText('下一步操作 · 内置模板策略')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /启用模拟交易/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /停止模拟交易/ })).not.toBeInTheDocument()
  })
})
