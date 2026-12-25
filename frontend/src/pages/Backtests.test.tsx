import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Backtests from './Backtests'
import { MemoryRouter, useLocation } from 'react-router-dom'
import {
  TradingModeContext,
  createTradingModeValue,
  type TradingModeContextValue,
} from '../components/shellContext'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({
  api,
  ApiError: class ApiError extends Error {},
  formatTime: () => '2026/7/10 12:00:00',
  money: (value: unknown) => `$${value}`,
  number: (value: unknown) => String(value ?? 0),
}))
vi.mock('../components/EquityChart', () => ({
  default: () => <div>equity-chart</div>,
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
    position: {
      mode: 'percent_equity',
      value: 10,
      allow_pyramiding: false,
      max_additions: 1,
    },
    order: {
      type: 'market',
      limit_offset_bps: 10,
      time_in_force: 'day',
      stop_loss: null,
      take_profit: null,
      trailing_stop: null,
    },
    risk: { max_symbol_pct: 10, max_positions: 8, cooldown_bars: 1 },
  },
}

function LocationSpy() {
  const location = useLocation()
  return <div data-testid="location-search">{location.search}</div>
}

const PAPER_MODE = createTradingModeValue({
  broker: 'alpaca',
  configured: true,
  connected: true,
  paper: true,
})

const LIVE_MODE = createTradingModeValue({
  broker: 'ibkr',
  configured: true,
  connected: true,
  paper: false,
})

const UNKNOWN_MODE = createTradingModeValue(null)

function renderPage(
  url = '/backtests',
  tradingMode: TradingModeContextValue = PAPER_MODE,
) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <MemoryRouter initialEntries={[url]}>
      <QueryClientProvider client={client}>
        <TradingModeContext.Provider value={tradingMode}>
          <Backtests />
          <LocationSpy />
        </TradingModeContext.Provider>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

const completedRun = {
  id: 'run-done',
  strategy_id: 'strategy-1',
  status: 'completed',
  parameters: {
    symbols: ['SPY'],
    benchmark: 'SPY',
    data_feed: 'sip',
    strategy_version: 1,
    dataset_sha256: 'abc123',
  },
  metrics: {
    total_return_pct: 18.42,
    max_drawdown_pct: -6.15,
    sharpe: 1.64,
    win_rate_pct: 62.5,
    cagr_pct: 18.42,
  },
  equity_curve: [{ timestamp: '2026-01-01T00:00:00Z', equity: 100000 }],
  benchmark_curve: [{ timestamp: '2026-01-01T00:00:00Z', equity: 100000 }],
  trades: [
    {
      symbol: 'SPY',
      entry_time: '2026-01-02T00:00:00Z',
      exit_time: '2026-01-05T00:00:00Z',
      qty: 10,
      entry_price: 500,
      exit_price: 510,
      pnl: 100,
      reason: 'signal',
    },
  ],
  decisions: [],
  error: null,
  created_at: '2026-07-10T00:00:00Z',
  completed_at: '2026-07-10T00:01:00Z',
}

describe('Backtests', () => {
  beforeEach(() => {
    api.mockReset()
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/strategies') return Promise.resolve([strategy])
      if (path === '/api/backtests' && !init) return Promise.resolve([])
      if (path === '/api/research/studies') return Promise.resolve([])
      if (path === '/api/backtests' && init?.method === 'POST') {
        return Promise.resolve({
          id: 'run-1',
          strategy_id: 'strategy-1',
          status: 'queued',
          parameters: JSON.parse(String(init.body)),
          metrics: {},
          error: null,
          created_at: '2026-07-10T00:00:00Z',
          completed_at: null,
        })
      }
      if (path === '/api/backtests/run-1') {
        return Promise.resolve({
          id: 'run-1',
          strategy_id: 'strategy-1',
          status: 'queued',
          parameters: { symbols: ['GOOGL'], benchmark: 'QQQ' },
          metrics: {},
          equity_curve: [],
          benchmark_curve: [],
          trades: [],
          error: null,
          created_at: '2026-07-10T00:00:00Z',
          completed_at: null,
        })
      }
      if (path === '/api/backtests/run-done') {
        return Promise.resolve(completedRun)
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
    expect(
      await screen.findByRole('heading', { name: '回测实验室' }),
    ).toBeInTheDocument()
    await waitFor(() =>
      expect(screen.getByLabelText('回测标的')).toHaveValue('SPY'),
    )
    fireEvent.change(screen.getByLabelText('回测标的'), {
      target: { value: 'GOOGL' },
    })
    fireEvent.change(screen.getByLabelText('对比基准'), {
      target: { value: 'QQQ' },
    })
    fireEvent.click(screen.getByRole('button', { name: '运行回测' }))

    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/backtests',
        expect.objectContaining({ method: 'POST' }),
      ),
    )
    const call = api.mock.calls.find(
      ([path, init]) => path === '/api/backtests' && init?.method === 'POST',
    )
    const payload = JSON.parse(call?.[1]?.body as string)
    expect(payload.symbols).toEqual(['GOOGL'])
    expect(payload.benchmark).toBe('QQQ')
  })

  it('quick backtest selects the linked strategy instead of the first strategy', async () => {
    const original = api.getMockImplementation()!
    api.mockImplementation((path: string, init?: RequestInit) =>
      path === '/api/strategies'
        ? Promise.resolve([
            strategy,
            {
              ...strategy,
              id: 'strategy-2',
              name: '第二策略',
              definition: { ...strategy.definition, symbols: ['AAPL', 'MSFT'] },
            },
          ])
        : original(path, init),
    )
    renderPage('/backtests?strategy=strategy-2')
    await waitFor(() =>
      expect(screen.getByLabelText('选择策略')).toHaveValue('strategy-2'),
    )
    expect(screen.getByLabelText('回测标的')).toHaveValue('AAPL, MSFT')
  })

  it('accepts an explicit quick-backtest symbol override', async () => {
    renderPage('/backtests?strategy=strategy-1&symbol=QQQ')
    await waitFor(() =>
      expect(screen.getByLabelText('回测标的')).toHaveValue('QQQ'),
    )
  })

  it('displays retryable ErrorPanel when backtest detail query fails instead of Empty', async () => {
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    )
    let detailCalls = 0
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/strategies') return Promise.resolve([strategy])
      if (path === '/api/backtests' && !init) {
        return Promise.resolve([
          {
            id: 'run-err',
            strategy_id: 'strategy-1',
            status: 'completed',
            parameters: { symbols: ['SPY'], benchmark: 'SPY' },
            metrics: { total_return_pct: 5 },
            error: null,
            created_at: '2026-07-10T00:00:00Z',
            completed_at: '2026-07-10T00:01:00Z',
          },
        ])
      }
      if (path === '/api/backtests/run-err') {
        detailCalls += 1
        if (detailCalls === 1)
          return Promise.reject(new Error('回测详情接口 500'))
        return Promise.resolve({
          id: 'run-err',
          strategy_id: 'strategy-1',
          status: 'completed',
          parameters: { symbols: ['SPY'], benchmark: 'SPY' },
          metrics: {
            total_return_pct: 5,
            max_drawdown_pct: -2,
            win_rate_pct: 60,
          },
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
    expect(await screen.findByText('策略净值与 SPY 基准')).toBeInTheDocument()
  })

  it('mounts only single backtest by default, collapses advanced params, and preserves query params across tab switches', async () => {
    renderPage('/backtests?strategy=strategy-1&symbol=QQQ')
    expect(
      await screen.findByRole('tab', { name: '单次回测' }),
    ).toHaveAttribute('aria-selected', 'true')
    expect(
      screen.queryByRole('heading', { name: '样本外检验' }),
    ).not.toBeInTheDocument()
    expect(
      screen.queryByRole('heading', { name: '最近回测' }),
    ).not.toBeInTheDocument()
    expect(screen.queryByLabelText('行情数据')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /高级参数/ }))
    expect(screen.getByLabelText('行情数据')).toBeInTheDocument()
    expect(screen.getByLabelText('初始资金')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('tab', { name: '样本外研究' }))
    expect(
      await screen.findByRole('heading', { name: '样本外检验' }),
    ).toBeInTheDocument()
    expect(screen.getByTestId('location-search').textContent).toContain(
      'strategy=strategy-1',
    )
    expect(screen.getByTestId('location-search').textContent).toContain(
      'symbol=QQQ',
    )
    expect(screen.getByTestId('location-search').textContent).toContain(
      'tab=research',
    )
  })

  it('selects a run from history tab, switches to run tab, and switches inner result tabs', async () => {
    const original = api.getMockImplementation()!
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/backtests' && !init)
        return Promise.resolve([completedRun])
      return original(path, init)
    })

    renderPage('/backtests?tab=history')
    expect(
      await screen.findByRole('heading', { name: '最近回测' }),
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('heading', { name: '配置回测任务' }),
    ).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /双均线趋势/ }))
    expect(
      await screen.findByRole('heading', { name: '配置回测任务' }),
    ).toBeInTheDocument()
    expect(screen.getByTestId('location-search').textContent).toBe('?tab=run')
    expect(await screen.findByText('equity-chart')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('tab', { name: '绩效与情景' }))
    expect(
      await screen.findByRole('heading', { name: '完整绩效指标' }),
    ).toBeInTheDocument()
    expect(screen.queryByText('equity-chart')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('tab', { name: /交易与决策/ }))
    expect(
      await screen.findByRole('heading', { name: '交易明细' }),
    ).toBeInTheDocument()
  })

  it('falls back cleanly to run tab on unknown tab query value', async () => {
    renderPage('/backtests?tab=unknown-tab')
    expect(
      await screen.findByRole('tab', { name: '单次回测' }),
    ).toHaveAttribute('aria-selected', 'true')
    expect(
      screen.getByRole('heading', { name: '配置回测任务' }),
    ).toBeInTheDocument()
  })

  it('pre-fills symbol from ?symbol= even when ?strategy= is absent', async () => {
    renderPage('/backtests?symbol=nvda')
    await waitFor(() =>
      expect(screen.getByLabelText('回测标的')).toHaveValue('NVDA'),
    )
  })

  it('syncs the active strategy selector with ResearchPanel', async () => {
    const second = {
      ...strategy,
      id: 'strategy-2',
      name: '第二策略',
      definition: { ...strategy.definition, symbols: ['AAPL'] },
    }
    api.mockImplementation((path: string) => {
      if (path === '/api/strategies') return Promise.resolve([strategy, second])
      if (path === '/api/backtests') return Promise.resolve([])
      if (path === '/api/research/studies') return Promise.resolve([])
      return Promise.resolve([])
    })
    renderPage('/backtests')
    await waitFor(() =>
      expect(screen.getByLabelText('选择策略')).toHaveValue('strategy-1'),
    )
    fireEvent.change(screen.getByLabelText('选择策略'), {
      target: { value: 'strategy-2' },
    })
    fireEvent.click(screen.getByRole('tab', { name: '样本外研究' }))
    await waitFor(() =>
      expect(screen.getByLabelText('研究策略')).toHaveValue('strategy-2'),
    )
    expect(screen.getByText(/已同步当前策略：第二策略/)).toBeInTheDocument()
  })

  it('shows completed backtest handoff bar with edit, inline enable, trading, and research links for custom strategies', async () => {
    let enabled = false
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/strategies')
        return Promise.resolve([{ ...strategy, enabled }])
      if (path === '/api/backtests')
        return Promise.resolve([
          {
            id: 'run-done',
            strategy_id: 'strategy-1',
            status: 'completed',
            parameters: { symbols: ['SPY'], benchmark: 'SPY' },
            metrics: {
              total_return_pct: 18.42,
              max_drawdown_pct: -5.18,
              sharpe: 1.84,
              win_rate_pct: 61.5,
            },
            error: null,
            created_at: '2026-07-10T00:00:00Z',
            completed_at: '2026-07-10T00:01:00Z',
          },
        ])
      if (path === '/api/backtests/run-done')
        return Promise.resolve({
          id: 'run-done',
          strategy_id: 'strategy-1',
          status: 'completed',
          parameters: { symbols: ['SPY'], benchmark: 'SPY' },
          metrics: {
            total_return_pct: 18.42,
            max_drawdown_pct: -5.18,
            sharpe: 1.84,
            win_rate_pct: 61.5,
          },
          equity_curve: [],
          benchmark_curve: [],
          trades: [],
          error: null,
          created_at: '2026-07-10T00:00:00Z',
          completed_at: '2026-07-10T00:01:00Z',
        })
      if (
        path === '/api/strategies/strategy-1/enable' &&
        init?.method === 'POST'
      ) {
        enabled = true
        return Promise.resolve({ ...strategy, enabled: true })
      }
      if (path === '/api/research/studies') return Promise.resolve([])
      return Promise.resolve([])
    })

    renderPage('/backtests')
    expect(
      await screen.findByText('下一步操作 · 双均线趋势'),
    ).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /编辑策略/ })).toHaveAttribute(
      'href',
      '/strategies/strategy-1',
    )
    expect(screen.getByRole('link', { name: /前往自动交易/ })).toHaveAttribute(
      'href',
      '/trading?strategy=strategy-1',
    )
    expect(
      screen.getByRole('link', { name: /跳到样本外检验/ }),
    ).toHaveAttribute('href', '#oos-section')

    fireEvent.click(screen.getByRole('button', { name: /启用模拟交易/ }))
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/strategies/strategy-1/enable',
        expect.objectContaining({ method: 'POST' }),
      ),
    )
    expect(
      await screen.findByRole('button', { name: /停止模拟交易/ }),
    ).toBeInTheDocument()
  })

  it('uses live labels and requires ConfirmDialog before enabling a strategy in live mode', async () => {
    let enabled = false
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/strategies')
        return Promise.resolve([{ ...strategy, enabled }])
      if (path === '/api/backtests')
        return Promise.resolve([
          {
            id: 'run-done',
            strategy_id: 'strategy-1',
            status: 'completed',
            parameters: { symbols: ['SPY'], benchmark: 'SPY' },
            metrics: { total_return_pct: 18.42 },
            error: null,
            created_at: '2026-07-10T00:00:00Z',
            completed_at: '2026-07-10T00:01:00Z',
          },
        ])
      if (path === '/api/backtests/run-done')
        return Promise.resolve({
          ...completedRun,
          trades: [],
          decisions: [],
        })
      if (
        path === '/api/strategies/strategy-1/enable' &&
        init?.method === 'POST'
      ) {
        enabled = true
        return Promise.resolve({ ...strategy, enabled: true })
      }
      if (path === '/api/research/studies') return Promise.resolve([])
      return Promise.resolve([])
    })

    renderPage('/backtests', LIVE_MODE)
    const enableBtn = await screen.findByRole('button', {
      name: /启用实盘交易/,
    })
    expect(screen.queryByText(/模拟交易|模拟盘/)).not.toBeInTheDocument()

    fireEvent.click(enableBtn)
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(screen.getByText('确认启用实盘策略')).toBeInTheDocument()
    expect(api).not.toHaveBeenCalledWith(
      '/api/strategies/strategy-1/enable',
      expect.anything(),
    )

    fireEvent.click(screen.getByRole('button', { name: '确认启用实盘交易' }))
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/strategies/strategy-1/enable',
        expect.objectContaining({ method: 'POST' }),
      ),
    )
    expect(
      await screen.findByRole('button', { name: /停止实盘交易/ }),
    ).toBeInTheDocument()
  })

  it('falls back to neutral account copy when connection mode is unknown', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/strategies') return Promise.resolve([strategy])
      if (path === '/api/backtests')
        return Promise.resolve([
          {
            id: 'run-done',
            strategy_id: 'strategy-1',
            status: 'completed',
            parameters: { symbols: ['SPY'], benchmark: 'SPY' },
            metrics: { total_return_pct: 18.42 },
            error: null,
            created_at: '2026-07-10T00:00:00Z',
            completed_at: '2026-07-10T00:01:00Z',
          },
        ])
      if (path === '/api/backtests/run-done')
        return Promise.resolve({ ...completedRun, trades: [], decisions: [] })
      if (path === '/api/research/studies') return Promise.resolve([])
      return Promise.resolve([])
    })

    renderPage('/backtests', UNKNOWN_MODE)
    expect(
      await screen.findByRole('button', { name: /启用当前账户交易/ }),
    ).toBeInTheDocument()
    expect(screen.queryByText(/模拟交易|模拟盘/)).not.toBeInTheDocument()
  })
  it('shows inline errors, marks .advanced-toggle, and re-expands collapsed advanced drawer on invalid submit', async () => {
    renderPage('/backtests')
    expect(
      await screen.findByRole('heading', { name: '回测实验室' }),
    ).toBeInTheDocument()

    const toggle = screen.getByRole('button', { name: /高级参数/ })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')

    // Open drawer and set invalid capital, slippage, and commission
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')

    fireEvent.change(screen.getByLabelText('初始资金'), {
      target: { value: '0' },
    })
    fireEvent.change(screen.getByLabelText('滑点（基点）'), {
      target: { value: '-5' },
    })
    fireEvent.change(screen.getByLabelText('每笔佣金（美元）'), {
      target: { value: '-1' },
    })

    expect(toggle).toHaveClass('has-error')
    expect(screen.getByText('参数有误')).toBeInTheDocument()
    const alerts = screen.getAllByRole('alert').map((el) => el.textContent)
    expect(alerts.some((msg) => msg?.includes('初始资金'))).toBe(true)
    expect(alerts.some((msg) => msg?.includes('滑点'))).toBe(true)
    expect(alerts.some((msg) => msg?.includes('每笔佣金'))).toBe(true)

    // Collapse drawer while invalid, then click submit -> should re-expand instead of silently blocking or posting
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'false')

    const submitBtn = screen.getByRole('button', { name: '运行回测' })
    expect(submitBtn).not.toBeDisabled()
    fireEvent.click(submitBtn)

    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(
      api.mock.calls.filter(
        ([path, init]) => path === '/api/backtests' && init?.method === 'POST',
      ),
    ).toHaveLength(0)
  })
  it('shows BrokerSetupGate and disables 运行回测 when broker is unconfigured', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/connection')
        return Promise.resolve({
          configured: false,
          connected: false,
          state: 'unconfigured',
          paper: true,
          feed: 'iex',
          message: '请在设置页填写 Alpaca Paper API 密钥',
        })
      if (path === '/api/strategies') return Promise.resolve([strategy])
      if (path === '/api/backtests') return Promise.resolve([])
      return Promise.resolve([])
    })

    renderPage('/backtests')

    expect(
      await screen.findByText('连接券商模拟账户，解锁历史行情与回测计算'),
    ).toBeInTheDocument()
    expect(
      screen.getByRole('link', { name: '配置券商连接 →' }),
    ).toHaveAttribute('href', '/settings#broker-credentials')
    expect(screen.getByRole('button', { name: /运行回测/ })).toBeDisabled()
    expect(screen.getByLabelText('选择策略')).not.toBeDisabled()
  })
  it('paginates, filters, and compares two completed backtest runs side by side', async () => {
    const strategies = [
      {
        id: 'strat-a',
        name: '趋势突破 A',
        enabled: false,
        is_template: false,
        definition: {
          name: '趋势突破 A',
          description: '',
          symbols: ['SPY'],
          timeframe: '1Day',
          entry: [],
          exit: [],
          position_size_pct: 20,
          stop_loss_pct: 5,
          take_profit_pct: 10,
          max_positions: 2,
          short_enabled: false,
        },
      },
      {
        id: 'strat-b',
        name: '均值回归 B',
        enabled: false,
        is_template: false,
        definition: {
          name: '均值回归 B',
          description: '',
          symbols: ['QQQ'],
          timeframe: '1Day',
          entry: [],
          exit: [],
          position_size_pct: 20,
          stop_loss_pct: 5,
          take_profit_pct: 10,
          max_positions: 2,
          short_enabled: false,
        },
      },
    ]

    const runs = Array.from({ length: 14 }, (_, idx) => ({
      id: `run-${idx + 1}`,
      strategy_id: idx % 2 === 0 ? 'strat-a' : 'strat-b',
      status: idx === 13 ? 'failed' : 'completed',
      parameters: { symbols: [idx % 2 === 0 ? 'SPY' : 'QQQ'] },
      metrics: {
        total_return_pct: 20 - idx,
        max_drawdown_pct: -4 - idx * 0.5,
        sharpe: 1.9 - idx * 0.05,
        win_rate_pct: 60,
        trades: 12,
      },
      equity_curve: [
        { time: '2026-01-01', equity: 100000 },
        { time: '2026-06-01', equity: 100000 * (1 + (20 - idx) / 100) },
      ],
      benchmark_curve: [],
      trades: [],
      error: idx === 13 ? '数据不足' : null,
      created_at: `2026-07-${String(20 - idx).padStart(2, '0')}T00:00:00Z`,
      completed_at: `2026-07-${String(20 - idx).padStart(2, '0')}T00:01:00Z`,
    }))

    api.mockImplementation((path: string) => {
      if (path === '/api/strategies') return Promise.resolve(strategies)
      if (path === '/api/backtests') return Promise.resolve(runs)
      const detailMatch = path.match(/^\/api\/backtests\/(run-\d+)$/)
      if (detailMatch) {
        const found = runs.find((item) => item.id === detailMatch[1])
        return Promise.resolve(found || runs[0])
      }
      if (path === '/api/research/studies') return Promise.resolve([])
      return Promise.resolve([])
    })

    renderPage('/backtests?tab=history')
    expect(
      await screen.findByText('第 1 / 2 页 · 共 14 条'),
    ).toBeInTheDocument()

    // Navigate to page 2 and verify run 14 is visible (beyond old 12-item slice)
    fireEvent.click(screen.getByRole('button', { name: '下一页' }))
    expect(
      await screen.findByText('第 2 / 2 页 · 共 14 条'),
    ).toBeInTheDocument()
    expect(screen.getAllByText('失败').length).toBeGreaterThanOrEqual(2)

    // Filter back to completed and search QQQ
    fireEvent.change(screen.getByLabelText('按回测状态筛选'), {
      target: { value: 'completed' },
    })
    fireEvent.change(screen.getByLabelText('搜索回测历史'), {
      target: { value: 'QQQ' },
    })
    expect(screen.getByText('第 1 / 1 页 · 共 6 条')).toBeInTheDocument()

    // Clear search and select two completed runs to compare side by side
    fireEvent.change(screen.getByLabelText('搜索回测历史'), {
      target: { value: '' },
    })
    const checkboxes = screen.getAllByRole('checkbox')
    fireEvent.click(checkboxes[0])
    fireEvent.click(checkboxes[1])
    expect(await screen.findByText('收益差 (A - B)')).toBeInTheDocument()
  })

  it('offers template clone and confirms syncing override symbols on the handoff card', async () => {
    const templateStrategy = {
      id: 'tpl-1',
      name: '内置均线模板',
      enabled: false,
      is_template: true,
      definition: {
        name: '内置均线模板',
        description: '',
        symbols: ['SPY'],
        timeframe: '1Day',
        entry: [],
        exit: [],
        position_size_pct: 20,
        stop_loss_pct: 5,
        take_profit_pct: 10,
        max_positions: 2,
        short_enabled: false,
      },
    }
    const customStrategy = {
      id: 'custom-1',
      name: '自定义动量',
      enabled: false,
      is_template: false,
      definition: {
        ...templateStrategy.definition,
        name: '自定义动量',
        symbols: ['SPY'],
      },
    }
    const runOverride = {
      id: 'run-override',
      strategy_id: 'custom-1',
      status: 'completed',
      parameters: { symbols: ['NVDA', 'AAPL'], benchmark: 'SPY' },
      metrics: {
        total_return_pct: 15,
        max_drawdown_pct: -4,
        sharpe: 1.5,
        win_rate_pct: 60,
      },
      equity_curve: [],
      benchmark_curve: [],
      trades: [],
      error: null,
      created_at: '2026-07-11T00:00:00Z',
      completed_at: '2026-07-11T00:01:00Z',
    }
    const runTemplate = {
      ...runOverride,
      id: 'run-tpl',
      strategy_id: 'tpl-1',
      parameters: { symbols: ['SPY'], benchmark: 'SPY' },
    }

    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/strategies')
        return Promise.resolve([templateStrategy, customStrategy])
      if (path === '/api/backtests')
        return Promise.resolve([runOverride, runTemplate])
      if (path === '/api/backtests/run-override')
        return Promise.resolve(runOverride)
      if (path === '/api/backtests/run-tpl') return Promise.resolve(runTemplate)
      if (path === '/api/strategies/custom-1' && init?.method === 'PUT')
        return Promise.resolve(customStrategy)
      if (path === '/api/strategies/custom-1/enable' && init?.method === 'POST')
        return Promise.resolve({ ...customStrategy, enabled: true })
      if (path === '/api/strategies/tpl-1/clone' && init?.method === 'POST')
        return Promise.resolve({
          ...templateStrategy,
          id: 'cloned-1',
          is_template: false,
        })
      if (path === '/api/research/studies') return Promise.resolve([])
      return Promise.resolve([])
    })

    renderPage('/backtests')
    expect(
      await screen.findByText(/覆盖标的与策略股票池不一致/),
    ).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '同步覆盖标的到策略' }))
    fireEvent.click(
      await screen.findByRole('button', { name: '确认同步股票池' }),
    )
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/strategies/custom-1',
        expect.objectContaining({ method: 'PUT' }),
      ),
    )
  })
})
