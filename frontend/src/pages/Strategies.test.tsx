import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Strategies from './Strategies'
import { ToastProvider } from '../components/Toast'
import {
  TradingModeContext,
  createTradingModeValue,
  type TradingModeContextValue,
} from '../components/shellContext'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({ api }))

const makeStrategy = (overrides: Record<string, unknown> = {}) => ({
  id: 'strat-1',
  name: '自定义趋势策略',
  description: '测试策略说明',
  template_key: null,
  is_template: false,
  enabled: false,
  version: 1,
  created_at: '2026-07-10T00:00:00Z',
  updated_at: '2026-07-10T00:00:00Z',
  definition: {
    version: 1,
    name: '自定义趋势策略',
    description: '测试策略说明',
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
  ...overrides,
})

function renderPage(
  tradingMode: TradingModeContextValue = createTradingModeValue({
    broker: 'alpaca',
    configured: true,
    connected: true,
    paper: true,
  }),
) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <ToastProvider>
      <MemoryRouter>
        <QueryClientProvider client={client}>
          <TradingModeContext.Provider value={tradingMode}>
            <Strategies />
          </TradingModeContext.Provider>
        </QueryClientProvider>
      </MemoryRouter>
    </ToastProvider>,
  )
}

describe('Strategies reliability and mutation guards', () => {
  beforeEach(() => {
    api.mockReset()
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('renders a retryable ErrorPanel on /api/strategies failure and recovers on retry', async () => {
    let calls = 0
    api.mockImplementation((path: string) => {
      if (path === '/api/strategies') {
        calls += 1
        if (calls === 1) return Promise.reject(new Error('后端返回 500'))
        return Promise.resolve([makeStrategy()])
      }
      return Promise.resolve({})
    })

    renderPage()
    expect(await screen.findByText('暂时无法加载策略库')).toBeInTheDocument()
    expect(screen.getByText('后端返回 500')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '重试' }))
    expect(await screen.findByText('自定义趋势策略')).toBeInTheDocument()
  })

  it('locks only the active card on rapid clicks and fires only one mutation request', async () => {
    let resolveEnable: ((value: unknown) => void) | undefined
    const s1 = makeStrategy({ id: 'strat-1', name: '策略一' })
    const s2 = makeStrategy({ id: 'strat-2', name: '策略二' })

    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/strategies') return Promise.resolve([s1, s2])
      if (
        path === '/api/strategies/strat-1/enable' &&
        init?.method === 'POST'
      ) {
        return new Promise((resolve) => {
          resolveEnable = resolve
        })
      }
      return Promise.resolve({})
    })

    renderPage()
    await screen.findByText('策略一')

    const enableButtons = screen.getAllByRole('button', { name: '启用' })
    fireEvent.click(enableButtons[0])
    fireEvent.click(enableButtons[0])

    expect(
      await screen.findByRole('button', { name: '正在启用...' }),
    ).toBeDisabled()
    // Second card remains enabled
    expect(screen.getByRole('button', { name: '启用' })).not.toBeDisabled()

    const enableCalls = api.mock.calls.filter(
      ([path]) => path === '/api/strategies/strat-1/enable',
    )
    expect(enableCalls).toHaveLength(1)

    resolveEnable?.({ ...s1, enabled: true })
    expect(await screen.findByText('策略已启用')).toBeInTheDocument()
  })

  it('surfaces mutation errors as a floating toast', async () => {
    const tpl = makeStrategy({
      id: 'tpl-1',
      name: '突破模板',
      is_template: true,
    })
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/strategies') return Promise.resolve([tpl])
      if (path === '/api/strategies/tpl-1/clone' && init?.method === 'POST') {
        return Promise.reject(new Error('复制策略失败：配额已满'))
      }
      return Promise.resolve({})
    })

    renderPage()
    await screen.findByText('突破模板')
    fireEvent.click(screen.getByRole('button', { name: '复制并编辑' }))

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent(
        '复制策略失败：配额已满',
      )
    })
  })

  it('shows live copy and StrategyActivationDialog before enabling in live mode', async () => {
    const strat = makeStrategy({ id: 'live-1', name: '趋势实盘策略' })
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/strategies') return Promise.resolve([strat])
      if (path === '/api/strategies/live-1/enable' && init?.method === 'POST') {
        return Promise.resolve({ ...strat, enabled: true })
      }
      return Promise.resolve({})
    })

    const liveMode = createTradingModeValue({
      broker: 'ibkr',
      configured: true,
      connected: true,
      paper: false,
      account_id: 'U998877',
    })
    renderPage(liveMode)

    expect(await screen.findByText('趋势实盘策略')).toBeInTheDocument()
    expect(
      screen.getByText('自定义策略支持一键快速回测、编辑与实盘启停'),
    ).toBeInTheDocument()
    expect(screen.queryByText(/模拟盘|模拟交易/)).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '启用实盘交易' }))
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(screen.getByText('确认启用实盘策略')).toBeInTheDocument()
    expect(
      screen.getAllByText('IBKR 真实账户 (U998877)').length,
    ).toBeGreaterThanOrEqual(1)
    expect(api).not.toHaveBeenCalledWith(
      '/api/strategies/live-1/enable',
      expect.anything(),
    )

    fireEvent.click(screen.getByRole('button', { name: '确认启用实盘交易' }))
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/strategies/live-1/enable',
        expect.objectContaining({ method: 'POST' }),
      ),
    )
  })

  it('uses neutral account wording in empty state when connection mode is unknown', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/strategies') return Promise.resolve([])
      return Promise.resolve({})
    })

    renderPage(createTradingModeValue(null))

    expect(
      await screen.findByText(
        '复制内置模板或创建空白策略，完成回测后再启用当前账户交易。',
      ),
    ).toBeInTheDocument()
    expect(screen.queryByText(/模拟盘|模拟交易/)).not.toBeInTheDocument()
  })
})
