import { cleanup, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Performance from './Performance'
import Risk from './Risk'
import StrategyEditor from './StrategyEditor'
import {
  DecisionsTable,
  PaperComparisonPanel,
} from '../components/BacktestInsights'
import { ToastProvider } from '../components/Toast'
import {
  LiveBannerOverrideContext,
  TradingModeContext,
  createTradingModeValue,
  type TradingModeContextValue,
} from '../components/shellContext'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({
  api,
  formatTime: (value?: string | null) => value || '—',
  money: (value: unknown) => `$${value}`,
  number: (value: unknown) => String(value ?? 0),
}))

const LIVE_MODE = createTradingModeValue({
  broker: 'ibkr',
  configured: true,
  connected: true,
  paper: false,
})

const UNKNOWN_MODE = createTradingModeValue(null)

function renderWithMode(
  node: React.ReactNode,
  mode: TradingModeContextValue,
  url = '/',
) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <ToastProvider>
      <MemoryRouter initialEntries={[url]}>
        <QueryClientProvider client={client}>
          <TradingModeContext.Provider value={mode}>
            {node}
          </TradingModeContext.Provider>
        </QueryClientProvider>
      </MemoryRouter>
    </ToastProvider>,
  )
}

describe('Mode-aware copy and live safety across pages', () => {
  beforeEach(() => {
    api.mockReset()
  })
  afterEach(cleanup)

  it('uses live copy in Performance loading and empty states when paper === false', async () => {
    let resolvePerf: ((value: unknown) => void) | undefined
    api.mockImplementation((path: string) => {
      if (path === '/api/performance/strategies') {
        return new Promise((resolve) => {
          resolvePerf = resolve
        })
      }
      return Promise.resolve({})
    })

    renderWithMode(<Performance />, LIVE_MODE, '/performance')
    expect(screen.getByText('正在按策略汇总实盘成交')).toBeInTheDocument()
    expect(screen.queryByText(/模拟盘/)).not.toBeInTheDocument()

    resolvePerf?.({
      as_of: '2026-07-15T00:00:00Z',
      prices_status: 'ok',
      strategies: [],
      paper: false,
      broker: 'ibkr',
    })

    expect(
      await screen.findByText('策略在实盘账户成交后，这里会自动出现。'),
    ).toBeInTheDocument()
    expect(screen.getByText('LIVE ACCOUNT ATTRIBUTION')).toBeInTheDocument()
    expect(screen.queryByText(/模拟盘/)).not.toBeInTheDocument()
  })

  it('uses neutral copy in Performance loading and empty states when connection is unknown', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/performance/strategies') {
        return Promise.resolve({
          as_of: '2026-07-15T00:00:00Z',
          prices_status: 'ok',
          strategies: [],
        })
      }
      return Promise.resolve({})
    })

    renderWithMode(<Performance />, UNKNOWN_MODE, '/performance')
    expect(screen.getByText('正在按策略汇总当前账户成交')).toBeInTheDocument()
    expect(
      await screen.findByText('策略在当前账户成交后，这里会自动出现。'),
    ).toBeInTheDocument()
    expect(screen.getByText('ACCOUNT ATTRIBUTION')).toBeInTheDocument()
    expect(screen.queryByText(/模拟盘/)).not.toBeInTheDocument()
  })

  it('uses live eyebrow in Performance error state instead of hardcoded paper eyebrow', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/performance/strategies') {
        return Promise.reject(new Error('network failure'))
      }
      return Promise.resolve({})
    })

    renderWithMode(<Performance />, LIVE_MODE, '/performance')
    expect(
      await screen.findByText('LIVE ACCOUNT ATTRIBUTION'),
    ).toBeInTheDocument()
    expect(screen.queryByText('PAPER ATTRIBUTION')).not.toBeInTheDocument()
  })

  it('reports live banner override from Risk page and avoids paper wording', async () => {
    const overrides: Array<unknown> = []
    api.mockImplementation((path: string) => {
      if (path === '/api/engine')
        return Promise.resolve({
          status: 'paused',
          broker: 'ibkr',
          paper: false,
          control_context: 'ctx-live',
        })
      if (path === '/api/portfolio')
        return Promise.resolve({
          status: 'ok',
          as_of: 'now',
          source: 'ibkr',
          paper: false,
          errors: [],
          checks: [],
          positions: [],
          orders: [],
        })
      if (path === '/api/risk-settings')
        return Promise.resolve({
          max_symbol_pct: 20,
          max_total_exposure_pct: 80,
          max_positions: 8,
          max_daily_loss_pct: 3,
          max_intraday_drawdown_pct: 5,
          stale_data_seconds: 120,
          cash_sweep_enabled: false,
          cash_sweep_symbol: 'SGOV',
          cash_sweep_paused_until: null,
          cash_sweep_cooldown_minutes: 30,
          cash_sweep_min_trade_usd: 1000,
          cash_sweep_buffer_pct: 2,
        })
      if (path.startsWith('/api/risk-actions')) return Promise.resolve([])
      return Promise.resolve({})
    })

    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <ToastProvider>
        <MemoryRouter initialEntries={['/risk']}>
          <QueryClientProvider client={client}>
            <TradingModeContext.Provider value={LIVE_MODE}>
              <LiveBannerOverrideContext.Provider
                value={(val) => overrides.push(val)}
              >
                <Risk />
              </LiveBannerOverrideContext.Provider>
            </TradingModeContext.Provider>
          </QueryClientProvider>
        </MemoryRouter>
      </ToastProvider>,
    )
    expect(await screen.findByText('风险中心')).toBeInTheDocument()
    expect(overrides).toContainEqual({
      isLive: true,
      broker: 'ibkr',
      accountId: null,
    })
    expect(screen.queryByText(/模拟盘/)).not.toBeInTheDocument()
  })

  it('replaces paper-only wording in BacktestInsights and StrategyEditor in live mode', async () => {
    renderWithMode(
      <>
        <DecisionsTable decisions={[]} />
        <PaperComparisonPanel runId="run-1" />
      </>,
      LIVE_MODE,
    )

    expect(screen.getByText(/与实盘规则相同/)).toBeInTheDocument()
    expect(screen.getByText('与实盘逐笔对照')).toBeInTheDocument()
    expect(
      screen.getByText(/找出回测与实盘第一次不一致的环节/),
    ).toBeInTheDocument()
    expect(screen.queryByText(/模拟盘/)).not.toBeInTheDocument()

    cleanup()
    api.mockImplementation((path: string) => {
      if (path === '/api/strategies/s-1')
        return Promise.resolve({
          id: 's-1',
          name: '多标的策略',
          description: '',
          template_key: null,
          is_template: false,
          enabled: false,
          version: 1,
          created_at: '2026-07-10T00:00:00Z',
          updated_at: '2026-07-10T00:00:00Z',
          definition: {
            version: 1,
            name: '多标的策略',
            description: '',
            symbols: ['SPY', 'QQQ'],
            timeframe: '15Min',
            warmup_bars: 50,
            schedule: { session: 'regular', weekdays: [0, 1, 2, 3, 4] },
            entry: { type: 'group', op: 'AND', children: [] },
            exit: { type: 'group', op: 'AND', children: [] },
            position: {
              mode: 'percent_equity',
              value: 10,
              allow_pyramiding: true,
              max_additions: 3,
              allocation: 'list_order',
            },
            order: {
              type: 'market',
              limit_offset_bps: 10,
              time_in_force: 'day',
              stop_loss: null,
              take_profit: null,
              trailing_stop: null,
            },
            risk: { max_symbol_pct: 10, max_positions: 5, cooldown_bars: 1 },
          },
        })
      return Promise.resolve({})
    })

    renderWithMode(<StrategyEditor />, LIVE_MODE, '/strategies/new')
    // Render new strategy editor with default state; verify no paper wording appears
    expect(screen.queryByText(/模拟盘/)).not.toBeInTheDocument()
  })
})
