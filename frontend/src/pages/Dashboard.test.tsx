import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  WsStatusContext,
  type WsConnectionState,
} from '../components/shellContext'
import type { DashboardData } from '../types'
import Dashboard from './Dashboard'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({
  api,
  formatTime: (value?: string | null) => (value ? `UTC+8 ${value}` : '—'),
  money: (value: unknown) => `US$${Number(value).toFixed(2)}`,
  number: (value: unknown) => String(value),
}))

function renderPage(wsStatus: WsConnectionState = 'connected') {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <WsStatusContext value={wsStatus}>
          <Dashboard />
        </WsStatusContext>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Dashboard connection degradation', () => {
  afterEach(() => {
    cleanup()
    vi.useRealTimers()
  })

  beforeEach(() => {
    api.mockReset()
  })

  it('does not turn unavailable account, holdings, orders, or clock data into valid zero values', async () => {
    api.mockResolvedValue({
      connection: {
        configured: true,
        connected: false,
        state: 'circuit_open',
        paper: true,
        feed: 'iex',
        message: '连续连接失败，连接保护已开启',
        retry_at: '2026-07-15T01:06:00Z',
      },
      account: null,
      positions: null,
      orders: null,
      clock: null,
      availability: {
        account: 'unavailable',
        positions: 'unavailable',
        orders: 'unavailable',
        clock: 'unavailable',
      },
      portfolio: {
        as_of: '2026-07-15T01:05:00Z',
        source: 'alpaca',
        paper: true,
        status: 'unavailable',
        errors: ['券商快照暂不可用：ConnectionError'],
        checks: [],
      },
      engine: {
        status: 'running',
        operational_status: 'circuit_open',
        accepting_new_orders: false,
        reason: '等待 Alpaca 自动恢复',
        last_heartbeat: '2026-07-15T01:05:00Z',
      },
      events: [],
      signals: [],
    })

    renderPage()

    expect(await screen.findByText('市场状态未知')).toBeInTheDocument()
    expect(screen.getByText('持仓数据暂不可用')).toBeInTheDocument()
    expect(screen.getAllByText('开放订单状态未知').length).toBeGreaterThan(0)
    expect(screen.getByText('引擎已开启 · 等待自动恢复')).toBeInTheDocument()
    expect(screen.queryByText('美股已休市')).not.toBeInTheDocument()
    expect(screen.queryByText('暂时没有持仓')).not.toBeInTheDocument()
    expect(screen.queryByText('US$0.00')).not.toBeInTheDocument()
    expect(screen.queryByText('0 只')).not.toBeInTheDocument()
  })

  it('still renders a confirmed empty portfolio when the data is available', async () => {
    api.mockResolvedValue({
      connection: {
        configured: true,
        connected: true,
        state: 'connected',
        paper: true,
        feed: 'iex',
        message: '正常',
      },
      account: {
        equity: '100000',
        last_equity: '100000',
        buying_power: '200000',
      },
      positions: [],
      orders: [],
      clock: { is_open: false },
      availability: {
        account: 'fresh',
        positions: 'fresh',
        orders: 'fresh',
        clock: 'fresh',
      },
      portfolio: {
        as_of: '2026-07-15T01:05:00Z',
        source: 'alpaca',
        paper: true,
        status: 'ok',
        errors: [],
        checks: [],
        market_open: false,
        account: {
          equity: 100000,
          last_equity: 100000,
          cash: 100000,
          buying_power: 200000,
          market_value: 0,
          day_change: 0,
          day_change_pct: 0,
          exposure_pct: 0,
          trading_blocked: false,
        },
        positions: [],
        orders: [],
      },
      engine: {
        status: 'paused',
        operational_status: 'paused',
        accepting_new_orders: false,
        reason: '用户暂停',
        last_heartbeat: null,
      },
      events: [],
      signals: [],
    })

    renderPage()

    expect(await screen.findByText('美股已休市')).toBeInTheDocument()
    expect(screen.getByText('暂时没有持仓')).toBeInTheDocument()
    expect(screen.getByText('0 只')).toBeInTheDocument()
    expect(screen.getByText(/未成交订单 0 笔/)).toBeInTheDocument()
  })
})

describe('Dashboard snapshot consistency', () => {
  afterEach(() => {
    cleanup()
    vi.useRealTimers()
  })

  it('hides money values when the broker snapshot fails its consistency check', async () => {
    api.mockResolvedValue({
      connection: {
        configured: true,
        connected: true,
        state: 'connected',
        paper: true,
        feed: 'iex',
        message: '正常',
      },
      account: { equity: '7041418' },
      positions: [],
      orders: [],
      clock: { is_open: true },
      portfolio: {
        as_of: '2026-11-12T14:45:00Z',
        source: 'alpaca',
        paper: true,
        status: 'suspect',
        errors: [],
        checks: ['净值 7,041,418.00 与现金+持仓市值 102,426.00 不一致'],
        market_open: true,
        account: {
          equity: 7041418,
          last_equity: 101000,
          cash: 83426,
          buying_power: 90000,
          market_value: 19000,
          day_change: 0,
          day_change_pct: 6871,
          exposure_pct: 0,
          trading_blocked: false,
        },
        positions: [],
        orders: [],
      },
      engine: {
        status: 'running',
        operational_status: 'active',
        accepting_new_orders: true,
        reason: 'ok',
        last_heartbeat: null,
      },
      events: [],
      signals: [],
    })
    renderPage()
    expect(
      await screen.findByText('账户数据核对未通过，金额暂不显示'),
    ).toBeInTheDocument()
    expect(screen.queryByText(/7,041,418\.00/)).toBeInTheDocument()
    expect(screen.queryByText('US$7041418.00')).not.toBeInTheDocument()
    expect(screen.getByText('持仓数据暂不可用')).toBeInTheDocument()
  })

  it('localizes order types, order statuses, signal statuses, and event categories in Chinese', async () => {
    api.mockResolvedValue({
      connection: {
        configured: true,
        connected: true,
        state: 'connected',
        paper: true,
        feed: 'iex',
        message: '正常',
      },
      account: null,
      positions: [],
      orders: [],
      clock: { is_open: true },
      portfolio: {
        as_of: '2026-11-12T14:45:00Z',
        source: 'alpaca',
        paper: true,
        status: 'ok',
        errors: [],
        checks: [],
        market_open: true,
        account: {
          equity: 100000,
          last_equity: 100000,
          cash: 80000,
          buying_power: 160000,
          market_value: 20000,
          day_change: 0,
          day_change_pct: 0,
          exposure_pct: 20,
          trading_blocked: false,
        },
        positions: [],
        orders: [
          {
            id: 'ord-12345678',
            parent_order_id: null,
            symbol: 'NVDA',
            side: 'buy',
            type: 'limit',
            status: 'partially_filled',
            qty: 10,
            filled_qty: 4,
            limit_price: 120,
            stop_price: null,
            submitted_at: '2026-11-12T14:40:00Z',
            strategy_name: '趋势策略',
          },
        ],
      },
      engine: {
        status: 'running',
        operational_status: 'active',
        accepting_new_orders: true,
        reason: 'ok',
        last_heartbeat: null,
      },
      events: [
        {
          id: 9,
          level: 'warning',
          category: 'risk',
          message: '触发仓位检查',
          created_at: '2026-11-12T14:41:00Z',
        },
      ],
      signals: [
        {
          symbol: 'SPY',
          action: 'buy',
          price: 500,
          reason: '均线突破',
          status: 'submitted',
          created_at: '2026-11-12T14:42:00Z',
        },
      ],
    })
    renderPage()
    expect(await screen.findByText('限价单')).toBeInTheDocument()
    expect(screen.getByText('部分成交')).toBeInTheDocument()
    expect(screen.getByText('已提交')).toBeInTheDocument()
    expect(screen.getByText(/风控 · UTC\+8/)).toBeInTheDocument()
    expect(screen.queryByText('partially_filled')).not.toBeInTheDocument()
    expect(screen.queryByText('submitted')).not.toBeInTheDocument()
    expect(screen.queryByText(/^RISK ·/)).not.toBeInTheDocument()
  })
})

describe('Dashboard unconfigured onboarding', () => {
  afterEach(() => {
    cleanup()
    vi.useRealTimers()
  })

  beforeEach(() => {
    api.mockReset()
  })

  it('renders one guided setup card with settings and strategies links and suppresses SnapshotNotice when unconfigured', async () => {
    api.mockResolvedValue({
      connection: {
        configured: false,
        connected: false,
        state: 'unconfigured',
        paper: true,
        feed: 'iex',
        message: '尚未配置 Alpaca Paper 凭据',
      },
      account: null,
      positions: null,
      orders: null,
      clock: null,
      portfolio: {
        as_of: '2026-12-22T02:00:00Z',
        source: 'alpaca',
        paper: true,
        status: 'unavailable',
        errors: ['券商未配置'],
        checks: [],
      },
      engine: {
        status: 'paused',
        operational_status: 'paused',
        accepting_new_orders: false,
        enabled_strategies: 0,
        reason: '首次启动，等待用户开启',
        last_heartbeat: null,
      },
      events: [],
      signals: [],
    })

    renderPage()

    expect(
      await screen.findByText('连接券商模拟账户，解锁行情与自动交易'),
    ).toBeInTheDocument()
    expect(screen.getByText('1. 连接模拟券商')).toBeInTheDocument()
    expect(screen.getByText('2. 复制策略并回测')).toBeInTheDocument()
    expect(screen.getByText('3. 启用策略并运行')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /配置券商连接/ })).toHaveAttribute(
      'href',
      '/settings#broker-credentials',
    )
    expect(screen.getByRole('link', { name: '先浏览策略库' })).toHaveAttribute(
      'href',
      '/strategies',
    )
    expect(screen.queryByText('账户快照暂不可用')).not.toBeInTheDocument()
    expect(screen.queryByText('US$0.00')).not.toBeInTheDocument()
  })
})

describe('Dashboard live event stream badge', () => {
  afterEach(() => {
    cleanup()
    vi.useRealTimers()
  })

  const baseDashboard = {
    connection: {
      configured: true,
      connected: true,
      state: 'connected',
      paper: true,
      feed: 'iex',
      message: '正常',
    },
    account: {
      equity: '100000',
      last_equity: '100000',
      buying_power: '200000',
    },
    positions: [],
    orders: [],
    clock: { is_open: false },
    portfolio: {
      as_of: '2026-07-15T01:05:00Z',
      source: 'alpaca',
      paper: true,
      status: 'ok',
      errors: [],
      checks: [],
      market_open: false,
      account: {
        equity: 100000,
        last_equity: 100000,
        cash: 100000,
        buying_power: 200000,
        market_value: 0,
        day_change: 0,
        day_change_pct: 0,
        exposure_pct: 0,
        trading_blocked: false,
      },
      positions: [],
      orders: [],
    },
    engine: {
      status: 'paused',
      operational_status: 'paused',
      accepting_new_orders: false,
      reason: '用户暂停',
      last_heartbeat: null,
    },
    events: [],
    signals: [],
  }

  it('shows LIVE only when WebSocket is connected', async () => {
    api.mockResolvedValue(baseDashboard)
    renderPage('connected')
    expect(await screen.findByText('LIVE')).toBeInTheDocument()
    expect(screen.queryByText('重连中')).not.toBeInTheDocument()
    expect(screen.queryByText('离线')).not.toBeInTheDocument()
  })

  it('shows a muted reconnecting badge when WebSocket is reconnecting', async () => {
    api.mockResolvedValue(baseDashboard)
    renderPage('reconnecting')
    const badge = await screen.findByText('重连中')
    expect(badge).toHaveClass('system-pulse-reconnecting')
    expect(screen.queryByText('LIVE')).not.toBeInTheDocument()
  })

  it('shows a muted offline badge when WebSocket is disconnected', async () => {
    api.mockResolvedValue(baseDashboard)
    renderPage('disconnected')
    const badge = await screen.findByText('离线')
    expect(badge).toHaveClass('system-pulse-offline')
    expect(screen.queryByText('LIVE')).not.toBeInTheDocument()
  })

  it('links fills and signals to performance attribution and strategy editor', async () => {
    api.mockResolvedValue({
      connection: {
        configured: true,
        connected: true,
        state: 'connected',
        paper: true,
        feed: 'iex',
        message: '正常',
      },
      account: { equity: '100000' },
      positions: [],
      orders: [],
      clock: { is_open: true },
      portfolio: {
        as_of: '2026-11-12T14:45:00Z',
        source: 'alpaca',
        paper: true,
        status: 'ok',
        errors: [],
        checks: [],
        market_open: true,
        account: {
          equity: 100000,
          last_equity: 100000,
          cash: 100000,
          buying_power: 200000,
          market_value: 0,
          day_change: 0,
          day_change_pct: 0,
          exposure_pct: 0,
          trading_blocked: false,
        },
        positions: [],
        orders: [],
      },
      engine: {
        status: 'running',
        operational_status: 'active',
        accepting_new_orders: true,
        reason: 'ok',
        last_heartbeat: null,
      },
      events: [],
      fills: [
        {
          order_id: 'ord-1',
          strategy_id: 'strat-1',
          strategy_name: '趋势策略',
          filled_at: '2026-11-12T14:45:00Z',
          symbol: 'SPY',
          side: 'buy',
          qty: 10,
          price: 500,
          kind: 'entry',
          label: '开仓',
        },
      ],
      signals: [
        {
          symbol: 'QQQ',
          strategy_id: 'strat-2',
          strategy_name: '均线突破',
          action: 'buy',
          price: 420,
          status: 'submitted',
          reason: '上穿均线',
          created_at: '2026-11-12T14:40:00Z',
        },
      ],
    })
    renderPage()
    const fillPerfLink = await screen.findByRole('link', { name: '趋势策略' })
    expect(fillPerfLink).toHaveAttribute(
      'href',
      '/performance?strategy=strat-1',
    )
    const fillEditLink = screen.getByRole('link', { name: '编辑' })
    expect(fillEditLink).toHaveAttribute('href', '/strategies/strat-1')
    const signalStratLink = screen.getByRole('link', { name: '均线突破' })
    expect(signalStratLink).toHaveAttribute('href', '/strategies/strat-2')
    const signalPerfLink = screen.getByRole('link', { name: '绩效' })
    expect(signalPerfLink).toHaveAttribute(
      'href',
      '/performance?strategy=strat-2',
    )
  })

  it('slows /api/dashboard polling when WebSocket is connected and restores 10s fallback when reconnecting', async () => {
    vi.useFakeTimers()
    api.mockResolvedValue({
      connection: {
        configured: true,
        connected: true,
        state: 'connected',
        paper: true,
        feed: 'iex',
        message: '正常',
      },
      account: {
        equity: '100000',
        last_equity: '100000',
        buying_power: '200000',
      },
      positions: [],
      orders: [],
      clock: { is_open: false },
      availability: {
        account: 'fresh',
        positions: 'fresh',
        orders: 'fresh',
        clock: 'fresh',
      },
      portfolio: {
        as_of: '2026-07-15T01:05:00Z',
        source: 'alpaca',
        paper: true,
        status: 'ok',
        errors: [],
        checks: [],
        market_open: false,
      },
      engine: {
        status: 'running',
        operational_status: 'running',
        accepting_new_orders: true,
        reason: '运行中',
        last_heartbeat: '2026-07-15T01:05:00Z',
      },
      events: [],
      signals: [],
    })

    renderPage('connected')
    await act(async () => {
      await Promise.resolve()
    })
    api.mockClear()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(35_000)
    })
    expect(
      api.mock.calls.filter(([path]) => path === '/api/dashboard'),
    ).toHaveLength(0)

    cleanup()
    renderPage('reconnecting')
    await act(async () => {
      await Promise.resolve()
    })
    api.mockClear()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(25_000)
    })
    expect(
      api.mock.calls.filter(([path]) => path === '/api/dashboard').length,
    ).toBeGreaterThanOrEqual(2)
  })
  it('renders cleanly from canonical DashboardData without legacy top-level portfolio keys', async () => {
    const payload: DashboardData = {
      connection: {
        configured: true,
        connected: true,
        state: 'connected',
        paper: true,
        feed: 'iex',
        message: '正常',
      },
      portfolio: {
        as_of: '2026-12-20T14:45:00Z',
        source: 'alpaca',
        paper: true,
        status: 'ok',
        errors: [],
        checks: [],
        market_open: true,
        account: {
          equity: 125000,
          last_equity: 120000,
          cash: 75000,
          buying_power: 200000,
          market_value: 50000,
          day_change: 5000,
          day_change_pct: 4.17,
          exposure_pct: 40,
          trading_blocked: false,
        },
        positions: [
          {
            symbol: 'SPY',
            qty: 100,
            side: 'long',
            avg_entry_price: 490,
            current_price: 500,
            market_value: 50000,
            cost_basis: 49000,
            unrealized_pl: 1000,
            unrealized_plpc: 0.02,
            change_today_pct: 1.2,
            owners: [],
            strategy_qty: 0,
            unattributed_qty: 100,
          },
        ],
        orders: [],
      },
      engine: {
        status: 'running',
        operational_status: 'active',
        accepting_new_orders: true,
        enabled_strategies: 1,
        reason: 'ok',
        last_heartbeat: '2026-12-20T14:45:00Z',
      },
      events: [],
      signals: [],
      fills: [],
    }
    api.mockResolvedValue(payload)
    renderPage('connected')
    expect(await screen.findByText('US$125000.00')).toBeInTheDocument()
    expect(screen.getByText('1 只')).toBeInTheDocument()
    expect(screen.getByText('美股交易中')).toBeInTheDocument()
  })

  it('normalizes timeout errors and recovers when clicking retry', async () => {
    const timeoutErr = new Error('signal timed out')
    timeoutErr.name = 'TimeoutError'
    let calls = 0
    api.mockImplementation(() => {
      calls += 1
      if (calls === 1) return Promise.reject(timeoutErr)
      return Promise.resolve({
        connection: {
          configured: true,
          connected: true,
          state: 'connected',
          paper: true,
          feed: 'iex',
          message: '正常',
        },
        account: {
          equity: '100000',
          last_equity: '100000',
          buying_power: '200000',
        },
        positions: [],
        orders: [],
        clock: { is_open: false },
        availability: {
          account: 'fresh',
          positions: 'fresh',
          orders: 'fresh',
          clock: 'fresh',
        },
        portfolio: {
          as_of: '2026-07-15T01:05:00Z',
          source: 'alpaca',
          paper: true,
          status: 'ok',
          errors: [],
          checks: [],
          account: {
            equity: 100000,
            last_equity: 100000,
            buying_power: 200000,
          },
          positions: [],
          orders: [],
          market_open: false,
        },
        engine: {
          status: 'stopped',
          operational_status: 'stopped',
          accepting_new_orders: false,
          reason: '',
          last_heartbeat: '2026-07-15T01:05:00Z',
        },
        events: [],
        signals: [],
      })
    })

    renderPage()
    expect(
      await screen.findByText('请求超时，请检查服务连接后重试'),
    ).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '重试' }))
    expect(await screen.findByText('量化交易控制台')).toBeInTheDocument()
  })
  it('filters event timeline by severity and category and links portfolio symbols and strategies', async () => {
    api.mockResolvedValue({
      connection: {
        configured: true,
        connected: true,
        state: 'connected',
        paper: true,
        feed: 'iex',
        message: '正常',
      },
      account: null,
      positions: [],
      orders: [],
      clock: { is_open: true },
      portfolio: {
        as_of: '2026-11-12T14:45:00Z',
        source: 'alpaca',
        paper: true,
        status: 'ok',
        errors: [],
        checks: [],
        market_open: true,
        account: {
          equity: 100000,
          last_equity: 100000,
          cash: 80000,
          buying_power: 160000,
          market_value: 20000,
          day_change: 0,
          day_change_pct: 0,
          exposure_pct: 20,
          trading_blocked: false,
        },
        positions: [
          {
            symbol: 'NVDA',
            qty: 10,
            side: 'long',
            avg_entry_price: 120,
            current_price: 130,
            market_value: 1300,
            unrealized_pl: 100,
            unrealized_plpc: 0.083,
            price_status: 'fresh',
            owners: [
              {
                strategy_id: 'strat-pos',
                strategy_name: '持仓策略',
                qty: 10,
              },
            ],
          },
        ],
        orders: [
          {
            id: 'ord-open-1',
            symbol: 'TSLA',
            side: 'buy',
            type: 'limit',
            status: 'new',
            qty: 5,
            filled_qty: 0,
            limit_price: 250,
            stop_price: null,
            strategy_id: 'strat-ord',
            strategy_name: '委托策略',
          },
        ],
      },
      engine: {
        status: 'running',
        operational_status: 'active',
        accepting_new_orders: true,
        reason: 'ok',
        last_heartbeat: null,
      },
      events: [
        {
          id: 1,
          level: 'error',
          category: 'risk',
          message: '触发风控熔断',
          created_at: '2026-11-12T14:45:00Z',
        },
        {
          id: 2,
          level: 'warning',
          category: 'broker',
          message: '行情延迟警告',
          created_at: '2026-11-12T14:44:00Z',
        },
        {
          id: 3,
          level: 'info',
          category: 'engine',
          message: '引擎周期扫描完成',
          created_at: '2026-11-12T14:43:00Z',
        },
      ],
      fills: [],
      signals: [],
    })

    const { fireEvent } = await import('@testing-library/react')
    renderPage()

    expect(await screen.findByRole('link', { name: 'NVDA' })).toHaveAttribute(
      'href',
      '/market?symbol=NVDA',
    )
    expect(screen.getByRole('link', { name: '持仓策略' })).toHaveAttribute(
      'href',
      '/strategies/strat-pos',
    )
    expect(screen.getByRole('link', { name: 'TSLA' })).toHaveAttribute(
      'href',
      '/market?symbol=TSLA',
    )
    expect(screen.getByRole('link', { name: '委托策略' })).toHaveAttribute(
      'href',
      '/strategies/strat-ord',
    )

    fireEvent.click(screen.getByRole('button', { name: '错误' }))
    expect(screen.getByText('触发风控熔断')).toBeInTheDocument()
    expect(screen.queryByText('行情延迟警告')).not.toBeInTheDocument()
    expect(screen.queryByText('引擎周期扫描完成')).not.toBeInTheDocument()
  })
})
