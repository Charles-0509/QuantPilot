import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Dashboard from '../pages/Dashboard'
import Trading from '../pages/Trading'
import { OrdersTable, PositionsTable } from './PortfolioPanels'
import { ToastContext, type ToastContextValue } from './toastContext'
import { WsStatusContext } from './shellContext'
import type { PortfolioSnapshot } from '../types'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({
  api,
  formatTime: (value?: string | null) => value || '—',
  money: (value: unknown) => `$${Number(value).toFixed(2)}`,
  number: (value: unknown) => String(value),
}))

const CONTROL_CONTEXT = 'a'.repeat(32)

function createToastSpy(): ToastContextValue {
  return {
    showToast: vi.fn(() => 1),
    success: vi.fn(() => 1),
    error: vi.fn(() => 1),
    info: vi.fn(() => 1),
    dismissToast: vi.fn(),
  }
}

const okSnapshot: PortfolioSnapshot = {
  as_of: '2026-12-24T12:00:00Z',
  source: 'alpaca',
  paper: true,
  status: 'ok',
  errors: [],
  checks: [],
  market_open: true,
  account: {
    equity: 100000,
    last_equity: 99000,
    cash: 60000,
    buying_power: 120000,
    market_value: 40000,
    day_change: 1000,
    day_change_pct: 1.01,
    exposure_pct: 40,
    trading_blocked: false,
  },
  positions: [
    {
      symbol: 'NVDA',
      qty: 20,
      side: 'long',
      avg_entry_price: 125,
      current_price: 159,
      market_value: 3180,
      cost_basis: 2500,
      unrealized_pl: 680,
      unrealized_plpc: 27.2,
      change_today_pct: 1.5,
      owners: [
        {
          strategy_id: 'strat-1',
          strategy_name: '动量突破策略',
          qty: 20,
          side: 'long',
        },
      ],
      strategy_qty: 20,
      unattributed_qty: 0,
    },
  ],
  orders: [
    {
      id: 'ord-aapl-1',
      parent_order_id: null,
      symbol: 'AAPL',
      side: 'buy',
      type: 'limit',
      status: 'new',
      qty: 50,
      filled_qty: 0,
      limit_price: 189.5,
      stop_price: null,
      submitted_at: '2026-12-24T11:55:00Z',
      strategy_name: '动量突破策略',
    },
    {
      id: 'ord-nvda-sl',
      parent_order_id: 'ord-nvda-parent',
      purpose: 'protective',
      symbol: 'NVDA',
      side: 'sell',
      type: 'stop',
      status: 'new',
      qty: 20,
      filled_qty: 0,
      limit_price: null,
      stop_price: 124,
      submitted_at: '2026-12-24T11:50:00Z',
      strategy_name: '动量突破策略',
    },
  ],
}

describe('Inline order cancel, position close, and strategy cancel-entries', () => {
  afterEach(cleanup)
  beforeEach(() => {
    api.mockReset()
  })

  it('renders row action buttons on OrdersTable and PositionsTable and disables them when actionsDisabled is true', () => {
    const onCancel = vi.fn()
    const onClose = vi.fn()
    render(
      <MemoryRouter>
        <PositionsTable
          snapshot={okSnapshot}
          onClosePosition={onClose}
          actionsDisabled
        />
        <OrdersTable
          snapshot={okSnapshot}
          onCancelOrder={onCancel}
          actionsDisabled
        />
      </MemoryRouter>,
    )

    const closeBtn = screen.getByRole('button', { name: '平仓 NVDA' })
    const cancelAapl = screen.getByRole('button', { name: '撤单 AAPL' })
    const cancelNvda = screen.getByRole('button', { name: '撤单 NVDA' })
    expect(closeBtn).toBeDisabled()
    expect(cancelAapl).toBeDisabled()
    expect(cancelNvda).toBeDisabled()
  })

  it('does not expose active row actions when portfolio snapshot is suspect', () => {
    const suspectSnapshot: PortfolioSnapshot = {
      ...okSnapshot,
      status: 'suspect',
    }
    render(
      <MemoryRouter>
        <PositionsTable snapshot={suspectSnapshot} onClosePosition={vi.fn()} />
        <OrdersTable snapshot={suspectSnapshot} onCancelOrder={vi.fn()} />
      </MemoryRouter>,
    )

    expect(
      screen.queryByRole('button', { name: /平仓/ }),
    ).not.toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: /撤单/ }),
    ).not.toBeInTheDocument()
  })

  it('cancels a protective order from Dashboard with explicit warning banner, cache invalidation, and toast', async () => {
    const toast = createToastSpy()
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    const invalidateSpy = vi.spyOn(client, 'invalidateQueries')

    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/dashboard') {
        return Promise.resolve({
          connection: {
            configured: true,
            connected: true,
            state: 'connected',
            paper: true,
            feed: 'iex',
            message: '正常',
          },
          account: null,
          positions: null,
          orders: null,
          clock: null,
          portfolio: okSnapshot,
          engine: {
            status: 'running',
            operational_status: 'active',
            accepting_new_orders: true,
            control_context: CONTROL_CONTEXT,
            reason: '正常',
            last_heartbeat: '2026-12-24T12:00:00Z',
          },
          events: [],
          signals: [],
        })
      }
      if (
        path === '/api/orders/ord-nvda-sl/cancel' &&
        init?.method === 'POST'
      ) {
        return Promise.resolve({ risk_action_id: 42, order_id: 'ord-nvda-sl' })
      }
      return Promise.resolve({})
    })

    render(
      <MemoryRouter>
        <QueryClientProvider client={client}>
          <ToastContext.Provider value={toast}>
            <WsStatusContext.Provider value="connected">
              <Dashboard />
            </WsStatusContext.Provider>
          </ToastContext.Provider>
        </QueryClientProvider>
      </MemoryRouter>,
    )

    const cancelBtn = await screen.findByRole('button', { name: '撤单 NVDA' })
    fireEvent.click(cancelBtn)

    expect(screen.getByText('确认撤销订单 · NVDA')).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent(
      '该订单为持仓保护止损单，撤销后 NVDA 持仓将失去自动止损保护。',
    )

    fireEvent.click(screen.getByRole('button', { name: '确认撤单' }))

    await waitFor(() => {
      expect(api).toHaveBeenCalledWith(
        '/api/orders/ord-nvda-sl/cancel',
        expect.objectContaining({
          method: 'POST',
          body: expect.stringContaining(CONTROL_CONTEXT),
        }),
      )
    })

    const invalidatedKeys = invalidateSpy.mock.calls.map(
      (call) => (call[0] as { queryKey?: string[] })?.queryKey?.[0],
    )
    expect(invalidatedKeys).toEqual(
      expect.arrayContaining([
        'portfolio',
        'dashboard',
        'engine',
        'risk-actions',
      ]),
    )
    expect(toast.success).toHaveBeenCalledWith('已提交撤单请求：NVDA')
  })

  it('closes a single position from Dashboard with scope details, cache invalidation, and toast', async () => {
    const toast = createToastSpy()
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    const invalidateSpy = vi.spyOn(client, 'invalidateQueries')

    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/dashboard') {
        return Promise.resolve({
          connection: {
            configured: true,
            connected: true,
            state: 'connected',
            paper: true,
            feed: 'iex',
            message: '正常',
          },
          account: null,
          positions: null,
          orders: null,
          clock: null,
          portfolio: okSnapshot,
          engine: {
            status: 'running',
            operational_status: 'active',
            accepting_new_orders: true,
            control_context: CONTROL_CONTEXT,
            reason: '正常',
            last_heartbeat: '2026-12-24T12:00:00Z',
          },
          events: [],
          signals: [],
        })
      }
      if (path === '/api/positions/NVDA/close' && init?.method === 'POST') {
        return Promise.resolve({ risk_action_id: 43, symbol: 'NVDA' })
      }
      return Promise.resolve({})
    })

    render(
      <MemoryRouter>
        <QueryClientProvider client={client}>
          <ToastContext.Provider value={toast}>
            <WsStatusContext.Provider value="connected">
              <Dashboard />
            </WsStatusContext.Provider>
          </ToastContext.Provider>
        </QueryClientProvider>
      </MemoryRouter>,
    )

    const closeBtn = await screen.findByRole('button', { name: '平仓 NVDA' })
    fireEvent.click(closeBtn)

    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByText('确认平仓 · NVDA')).toBeInTheDocument()
    expect(within(dialog).getByText('动量突破策略 20')).toBeInTheDocument()

    client.setQueryData(
      ['dashboard'],
      (old: { engine: Record<string, unknown> } | undefined) =>
        old && {
          ...old,
          engine: { ...old.engine, control_context: 'different-account' },
        },
    )
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    )
    expect(
      api.mock.calls.some(([path]) => path === '/api/positions/NVDA/close'),
    ).toBe(false)
    client.setQueryData(
      ['dashboard'],
      (old: { engine: Record<string, unknown> } | undefined) =>
        old && {
          ...old,
          engine: { ...old.engine, control_context: CONTROL_CONTEXT },
        },
    )
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    )
    fireEvent.click(await screen.findByRole('button', { name: '平仓 NVDA' }))
    fireEvent.click(screen.getByRole('button', { name: '确认平仓' }))

    await waitFor(() => {
      expect(api).toHaveBeenCalledWith(
        '/api/positions/NVDA/close',
        expect.objectContaining({
          method: 'POST',
          body: expect.stringContaining(CONTROL_CONTEXT),
        }),
      )
    })

    const invalidatedKeys = invalidateSpy.mock.calls.map(
      (call) => (call[0] as { queryKey?: string[] })?.queryKey?.[0],
    )
    expect(invalidatedKeys).toEqual(
      expect.arrayContaining([
        'portfolio',
        'dashboard',
        'engine',
        'risk-actions',
      ]),
    )
    expect(toast.success).toHaveBeenCalledWith('已提交平仓请求：NVDA')
  })

  it('cancels strategy unfilled entries from Trading and disables the button on suspect snapshots', async () => {
    const toast = createToastSpy()
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    const invalidateSpy = vi.spyOn(client, 'invalidateQueries')

    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/engine') {
        return Promise.resolve({
          status: 'running',
          operational_status: 'active',
          accepting_new_orders: true,
          control_context: CONTROL_CONTEXT,
          reason: '正常',
          last_heartbeat: '2026-12-24T12:00:00Z',
        })
      }
      if (path === '/api/strategies') {
        return Promise.resolve([
          {
            id: 'strat-1',
            name: '动量突破策略',
            enabled: true,
            is_template: false,
            definition: { symbols: ['AAPL', 'NVDA'], timeframe: '15Min' },
          },
        ])
      }
      if (path === '/api/portfolio') return Promise.resolve(okSnapshot)
      if (path.startsWith('/api/signals')) return Promise.resolve([])
      if (path.startsWith('/api/risk/actions')) return Promise.resolve([])
      if (
        path === '/api/strategies/strat-1/cancel-entries' &&
        init?.method === 'POST'
      ) {
        return Promise.resolve({ risk_action_id: 44 })
      }
      return Promise.resolve([])
    })

    render(
      <MemoryRouter>
        <QueryClientProvider client={client}>
          <ToastContext.Provider value={toast}>
            <Trading />
          </ToastContext.Provider>
        </QueryClientProvider>
      </MemoryRouter>,
    )

    const cancelEntriesBtn = await screen.findByRole('button', {
      name: '撤未成交单 动量突破策略',
    })
    expect(cancelEntriesBtn).not.toBeDisabled()
    fireEvent.click(cancelEntriesBtn)

    expect(
      screen.getByText('确认撤销策略入场单 · 动量突破策略'),
    ).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '确认撤销入场单' }))

    await waitFor(() => {
      expect(api).toHaveBeenCalledWith(
        '/api/strategies/strat-1/cancel-entries',
        expect.objectContaining({ method: 'POST' }),
      )
    })

    const invalidatedKeys = invalidateSpy.mock.calls.map(
      (call) => (call[0] as { queryKey?: string[] })?.queryKey?.[0],
    )
    expect(invalidatedKeys).toEqual(
      expect.arrayContaining([
        'portfolio',
        'dashboard',
        'engine',
        'risk-actions',
      ]),
    )
    expect(toast.success).toHaveBeenCalledWith(
      '已提交策略「动量突破策略」未成交入场单撤单请求',
    )

    // Verify suspect snapshot disables strategy cancel-entries button
    cleanup()
    const suspectClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    api.mockImplementation((path: string) => {
      if (path === '/api/engine') {
        return Promise.resolve({
          status: 'running',
          operational_status: 'active',
          control_context: CONTROL_CONTEXT,
          reason: '正常',
        })
      }
      if (path === '/api/strategies') {
        return Promise.resolve([
          {
            id: 'strat-1',
            name: '动量突破策略',
            enabled: true,
            is_template: false,
            definition: { symbols: ['AAPL', 'NVDA'], timeframe: '15Min' },
          },
        ])
      }
      if (path === '/api/portfolio') {
        return Promise.resolve({ ...okSnapshot, status: 'suspect' })
      }
      return Promise.resolve([])
    })

    render(
      <MemoryRouter>
        <QueryClientProvider client={suspectClient}>
          <ToastContext.Provider value={toast}>
            <Trading />
          </ToastContext.Provider>
        </QueryClientProvider>
      </MemoryRouter>,
    )

    const disabledBtn = await screen.findByRole('button', {
      name: '撤未成交单 动量突破策略',
    })
    await waitFor(() => {
      expect(disabledBtn).toBeDisabled()
    })
  })
})
