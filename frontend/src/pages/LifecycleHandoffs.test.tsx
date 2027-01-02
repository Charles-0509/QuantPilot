import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import SymbolDetailPanel from '../components/market/SymbolDetailPanel'
import StrategyEditor from './StrategyEditor'
import Strategies from './Strategies'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api')>()
  return {
    ...actual,
    api,
    formatTime: (value?: string | null) => value || '—',
    money: (value: unknown) => `$${value}`,
    number: (value: unknown) => String(value ?? 0),
  }
})

const sampleStrategy = {
  id: 'custom-1',
  name: '双均线策略',
  description: '测试描述',
  template_key: null,
  is_template: false,
  enabled: false,
  version: 1,
  created_at: '2026-07-10T00:00:00Z',
  updated_at: '2026-07-10T00:00:00Z',
  definition: {
    version: 1 as const,
    name: '双均线策略',
    description: '测试描述',
    symbols: ['SPY'],
    timeframe: '15Min' as const,
    warmup_bars: 220,
    schedule: { session: 'regular' as const, weekdays: [0, 1, 2, 3, 4] },
    entry: {
      type: 'group' as const,
      op: 'AND' as const,
      negate: false,
      children: [],
    },
    exit: {
      type: 'group' as const,
      op: 'AND' as const,
      negate: false,
      children: [],
    },
    position: {
      mode: 'percent_equity' as const,
      value: 10,
      allow_pyramiding: false,
      max_additions: 1,
    },
    order: {
      type: 'market' as const,
      limit_offset_bps: 10,
      time_in_force: 'day' as const,
      stop_loss: null,
      take_profit: null,
      trailing_stop: null,
    },
    risk: { max_symbol_pct: 10, max_positions: 8, cooldown_bars: 2 },
  },
}

describe('Cross-page lifecycle handoffs', () => {
  beforeEach(() => {
    api.mockReset()
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('SymbolDetailPanel links to /backtests?symbol= and /strategies/new?symbol=', () => {
    render(
      <MemoryRouter>
        <SymbolDetailPanel
          loading={false}
          inWatchlist={false}
          onAdd={vi.fn()}
          detail={{
            symbol: 'NVDA',
            name: 'NVIDIA Corp',
            exchange: 'NASDAQ',
            asset_class: 'us_equity',
            price: 130.5,
            price_time: '2026-07-10T15:00:00Z',
            session: 'regular',
            prev_close: 128,
            change: 2.5,
            change_pct: 1.95,
            open: 129,
            high: 131,
            low: 128.5,
            volume_live: 100000,
            prev_volume: 20000000,
            avg_volume_30: 25000000,
            high_52w: 140,
            low_52w: 90,
            history_feed: 'sip',
            live_feed: 'iex',
          }}
        />
      </MemoryRouter>,
    )
    expect(screen.getByRole('link', { name: /快速回测/ })).toHaveAttribute(
      'href',
      '/backtests?symbol=NVDA',
    )
    expect(screen.getByRole('link', { name: /创建策略/ })).toHaveAttribute(
      'href',
      '/strategies/new?symbol=NVDA',
    )
  })

  it('StrategyEditor reads ?symbol= on new strategy and save-and-backtest navigates to /backtests?strategy=', async () => {
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/ai/settings')
        return Promise.resolve({ configured: false })
      if (path === '/api/strategies' && init?.method === 'POST') {
        return Promise.resolve({ ...sampleStrategy, id: 'saved-1' })
      }
      return Promise.resolve({})
    })
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <MemoryRouter initialEntries={['/strategies/new?symbol=NVDA']}>
        <QueryClientProvider client={client}>
          <Routes>
            <Route path="/strategies/new" element={<StrategyEditor />} />
            <Route path="/backtests" element={<div>BACKTEST_TARGET</div>} />
          </Routes>
        </QueryClientProvider>
      </MemoryRouter>,
    )

    expect(screen.getByDisplayValue('NVDA')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /保存并回测/ }))
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/strategies',
        expect.objectContaining({ method: 'POST' }),
      ),
    )
    expect(await screen.findByText('BACKTEST_TARGET')).toBeInTheDocument()
  })

  it('StrategyEditor offers direct backtest, inline enable/disable, and /trading link when enabled, while hiding enable for templates', async () => {
    let enabled = false
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/ai/settings')
        return Promise.resolve({ configured: false })
      if (path === '/api/strategies/custom-1')
        return Promise.resolve({ ...sampleStrategy, enabled })
      if (
        path === '/api/strategies/custom-1/enable' &&
        init?.method === 'POST'
      ) {
        enabled = true
        return Promise.resolve({ ...sampleStrategy, enabled: true })
      }
      return Promise.resolve({})
    })
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <MemoryRouter initialEntries={['/strategies/custom-1']}>
        <QueryClientProvider client={client}>
          <Routes>
            <Route path="/strategies/:id" element={<StrategyEditor />} />
          </Routes>
        </QueryClientProvider>
      </MemoryRouter>,
    )

    expect(await screen.findByRole('link', { name: /去回测/ })).toHaveAttribute(
      'href',
      '/backtests?strategy=custom-1',
    )
    expect(
      screen.queryByRole('link', { name: /前往自动交易/ }),
    ).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /^启用$/ }))
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/strategies/custom-1/enable',
        expect.objectContaining({ method: 'POST' }),
      ),
    )
    expect(
      await screen.findByRole('link', { name: /前往自动交易/ }),
    ).toHaveAttribute('href', '/trading?strategy=custom-1')

    cleanup()
    api.mockImplementation((path: string) => {
      if (path === '/api/ai/settings')
        return Promise.resolve({ configured: false })
      if (path === '/api/strategies/tpl-1')
        return Promise.resolve({
          ...sampleStrategy,
          id: 'tpl-1',
          is_template: true,
        })
      return Promise.resolve({})
    })
    const client2 = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <MemoryRouter initialEntries={['/strategies/tpl-1']}>
        <QueryClientProvider client={client2}>
          <Routes>
            <Route path="/strategies/:id" element={<StrategyEditor />} />
          </Routes>
        </QueryClientProvider>
      </MemoryRouter>,
    )
    expect(await screen.findByRole('link', { name: /去回测/ })).toHaveAttribute(
      'href',
      '/backtests?strategy=tpl-1',
    )
    expect(
      screen.queryByRole('button', { name: /^启用/ }),
    ).not.toBeInTheDocument()
    expect(
      screen.queryByRole('link', { name: /前往自动交易/ }),
    ).not.toBeInTheDocument()
  })

  it('Strategies shows /trading link only on enabled custom cards', async () => {
    api.mockResolvedValue([
      { ...sampleStrategy, id: 'enabled-1', name: '已启用策略', enabled: true },
      {
        ...sampleStrategy,
        id: 'disabled-1',
        name: '未启用策略',
        enabled: false,
      },
    ])
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <MemoryRouter>
        <QueryClientProvider client={client}>
          <Strategies />
        </QueryClientProvider>
      </MemoryRouter>,
    )
    const tradingLinks = await screen.findAllByRole('link', {
      name: /自动交易/,
    })
    expect(tradingLinks).toHaveLength(1)
    expect(tradingLinks[0]).toHaveAttribute(
      'href',
      '/trading?strategy=enabled-1',
    )
  })
})
