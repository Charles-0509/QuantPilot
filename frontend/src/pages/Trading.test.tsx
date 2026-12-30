import {
  act,
  waitFor,
  within,
  cleanup,
  fireEvent,
  render,
  screen,
} from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  WsStatusContext,
  type WsConnectionState,
} from '../components/shellContext'
import Trading from './Trading'
import {
  TradingModeContext,
  createTradingModeValue,
  type TradingModeContextValue,
} from '../components/shellContext'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({
  api,
  formatTime: (value?: string | null) => value || '—',
  money: (value: unknown) => String(value),
}))

function renderPage(
  url = '/trading',
  wsStatus: WsConnectionState = 'disconnected',
  tradingMode: TradingModeContextValue = createTradingModeValue(null),
) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <MemoryRouter initialEntries={[url]}>
      <QueryClientProvider client={client}>
        <WsStatusContext.Provider value={wsStatus}>
          <TradingModeContext.Provider value={tradingMode}>
            <Trading />
          </TradingModeContext.Provider>
        </WsStatusContext.Provider>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Trading operational status', () => {
  afterEach(() => {
    cleanup()
    vi.useRealTimers()
  })
  beforeEach(() => {
    api.mockReset()
  })

  it('shows enabled strategies as waiting and exposes an orders error while the engine is degraded', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/engine')
        return Promise.resolve({
          status: 'running',
          operational_status: 'degraded',
          accepting_new_orders: false,
          reason: 'Alpaca 连接不稳定，正在自动重试',
          last_heartbeat: '2026-07-15T01:05:00Z',
        })
      if (path === '/api/strategies')
        return Promise.resolve([
          {
            id: 'strategy-1',
            name: '测试策略',
            enabled: true,
            definition: { symbols: ['SPY'], timeframe: '15Min' },
          },
        ])
      if (path.startsWith('/api/signals')) return Promise.resolve([])
      if (path.startsWith('/api/portfolio'))
        return Promise.reject(new Error('暂时无法确认开放订单'))
      return Promise.resolve({})
    })

    renderPage()

    expect(
      await screen.findByText('引擎已开启 · 连接不稳定'),
    ).toBeInTheDocument()
    expect(screen.getByText('策略反应堆等待连接稳定')).toBeInTheDocument()
    expect(screen.getByText('已启用 · 等待中')).toBeInTheDocument()
    expect(screen.getByText('SPY / 15分钟')).toBeInTheDocument()
    expect(screen.queryByText('运行中')).not.toBeInTheDocument()
    expect(await screen.findByText('暂时无法确认开放订单')).toBeInTheDocument()
    expect(screen.queryByText('没有开放订单')).not.toBeInTheDocument()

    const reconcileHint = screen.getByText(/最近成功对账/)
    expect(reconcileHint.closest('.engine-hero .engine-copy')).not.toBeNull()
  })

  it('shows the actual partial fill instead of only submitted status', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/engine')
        return Promise.resolve({
          status: 'paused',
          operational_status: 'paused',
          reason: '执行安全隔离',
        })
      if (path.startsWith('/api/signals'))
        return Promise.resolve([
          {
            id: 's',
            symbol: 'SPY',
            action: 'buy',
            price: 100,
            status: 'submitted',
            execution_status: 'partially_filled_canceled',
            filled_qty: 12,
            reason: '突破',
          },
        ])
      return Promise.resolve([])
    })
    renderPage()
    expect(await screen.findByText('部分成交后撤单/到期')).toBeInTheDocument()
    expect(screen.getByText('12')).toBeInTheDocument()
  })

  it('displays retryable ErrorPanel when strategies or signals queries fail instead of Empty', async () => {
    let strategyCalls = 0
    let signalCalls = 0
    api.mockImplementation((path: string) => {
      if (path === '/api/engine')
        return Promise.resolve({
          status: 'running',
          operational_status: 'running',
          reason: '正常',
        })
      if (path === '/api/strategies') {
        strategyCalls += 1
        if (strategyCalls === 1)
          return Promise.reject(new Error('策略接口 500'))
        return Promise.resolve([
          {
            id: 'strategy-1',
            name: '恢复后的策略',
            enabled: true,
            is_template: false,
            definition: { symbols: ['SPY'], timeframe: '15Min' },
          },
        ])
      }
      if (path.startsWith('/api/signals')) {
        signalCalls += 1
        if (signalCalls === 1) return Promise.reject(new Error('信号接口 500'))
        return Promise.resolve([
          {
            id: 'sig-1',
            symbol: 'QQQ',
            action: 'buy',
            price: 450,
            status: 'filled',
            filled_qty: 5,
            reason: '突破',
          },
        ])
      }
      if (path.startsWith('/api/portfolio'))
        return Promise.resolve({ positions: [], open_orders: [] })
      return Promise.resolve([])
    })

    renderPage()

    expect(
      await screen.findByText('暂时无法加载已启用策略'),
    ).toBeInTheDocument()
    expect(screen.getByText('暂时无法加载信号记录')).toBeInTheDocument()
    expect(screen.queryByText('没有启用策略')).not.toBeInTheDocument()
    expect(screen.queryByText('尚无信号记录')).not.toBeInTheDocument()

    const retryButtons = screen.getAllByRole('button', { name: '重试' })
    fireEvent.click(retryButtons[0])
    fireEvent.click(retryButtons[1])

    expect(await screen.findByText('恢复后的策略')).toBeInTheDocument()
    expect(await screen.findByText('QQQ')).toBeInTheDocument()
  })

  it('links enabled strategies to editor and performance, and empty state to strategies library', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/engine')
        return Promise.resolve({
          status: 'running',
          operational_status: 'active',
          accepting_new_orders: true,
          reason: 'ok',
        })
      if (path === '/api/strategies')
        return Promise.resolve([
          {
            id: 'strategy-1',
            name: '测试策略',
            enabled: true,
            is_template: false,
            definition: { symbols: ['SPY'], timeframe: '15Min' },
          },
        ])
      if (path.startsWith('/api/signals')) return Promise.resolve([])
      if (path.startsWith('/api/portfolio'))
        return Promise.resolve({
          status: 'ok',
          as_of: 'now',
          source: 'alpaca',
          paper: true,
          errors: [],
          checks: [],
          orders: [],
        })
      return Promise.resolve([])
    })
    renderPage('/trading?strategy=strategy-1')
    const stratLink = await screen.findByRole('link', { name: '测试策略' })
    expect(stratLink).toHaveAttribute('href', '/strategies/strategy-1')
    const perfLink = screen.getByRole('link', { name: '查看绩效' })
    expect(perfLink).toHaveAttribute('href', '/performance?strategy=strategy-1')

    cleanup()
    api.mockImplementation((path: string) => {
      if (path === '/api/engine')
        return Promise.resolve({
          status: 'paused',
          operational_status: 'paused',
          reason: 'ok',
        })
      if (path === '/api/strategies') return Promise.resolve([])
      return Promise.resolve([])
    })
    renderPage('/trading')
    const emptyLink = await screen.findByRole('link', { name: '前往策略库' })
    expect(emptyLink).toHaveAttribute('href', '/strategies')
  })

  it('slows or pauses polling when WebSocket is connected and restores fallback intervals when reconnecting', async () => {
    vi.useFakeTimers()
    api.mockImplementation((path: string) => {
      if (path === '/api/engine')
        return Promise.resolve({
          status: 'running',
          operational_status: 'running',
          reason: '正常',
        })
      if (path === '/api/portfolio')
        return Promise.resolve({
          status: 'ok',
          as_of: 'now',
          source: 'alpaca',
          paper: true,
          errors: [],
          checks: [],
          orders: [],
        })
      return Promise.resolve([])
    })

    const { rerender } = renderPage('/trading', 'connected')
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1)
    })

    // While connected, advance 30s: no engine (60s), portfolio (60s), signals (paused), or risk-actions (paused) polls
    api.mockClear()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000)
    })
    expect(
      api.mock.calls.filter(([path]) => path === '/api/engine'),
    ).toHaveLength(0)
    expect(
      api.mock.calls.filter(([path]) => path === '/api/portfolio'),
    ).toHaveLength(0)
    expect(
      api.mock.calls.filter(([path]) => path.startsWith('/api/signals')),
    ).toHaveLength(0)
    expect(
      api.mock.calls.filter(([path]) => path.startsWith('/api/risk/actions')),
    ).toHaveLength(0)

    // Switch to reconnecting -> fallback intervals restore (5s engine, 8s signals/portfolio, 15s risk-actions)
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    rerender(
      <MemoryRouter initialEntries={['/trading']}>
        <QueryClientProvider client={client}>
          <WsStatusContext.Provider value="reconnecting">
            <Trading />
          </WsStatusContext.Provider>
        </QueryClientProvider>
      </MemoryRouter>,
    )
    await act(async () => {
      await Promise.resolve()
    })
    api.mockClear()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(16_000)
    })
    expect(
      api.mock.calls.filter(([path]) => path === '/api/engine').length,
    ).toBeGreaterThanOrEqual(3)
    expect(
      api.mock.calls.filter(([path]) => path === '/api/portfolio').length,
    ).toBeGreaterThanOrEqual(2)
    expect(
      api.mock.calls.filter(([path]) => path.startsWith('/api/signals')).length,
    ).toBeGreaterThanOrEqual(2)
    expect(
      api.mock.calls.filter(([path]) => path.startsWith('/api/risk/actions'))
        .length,
    ).toBeGreaterThanOrEqual(1)
  })
  it('uses resolved live account identity and gates live engine resume behind ConfirmDialog', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/engine')
        return Promise.resolve({
          status: 'paused',
          operational_status: 'paused',
          reason: '手动暂停',
          broker: 'ibkr',
          paper: false,
          last_heartbeat: '2026-07-15T01:05:00Z',
        })
      if (path === '/api/strategies')
        return Promise.resolve([
          {
            id: 's1',
            name: 'Alpha-Momentum',
            enabled: true,
            is_template: false,
            definition: { symbols: ['SPY'], timeframe: '15Min' },
          },
        ])
      if (path.startsWith('/api/signals')) return Promise.resolve([])
      if (path.startsWith('/api/portfolio'))
        return Promise.resolve({
          status: 'ok',
          as_of: 'now',
          source: 'ibkr',
          paper: false,
          errors: [],
          checks: [],
          orders: [],
        })
      if (path === '/api/engine/resume') return Promise.resolve({ ok: true })
      return Promise.resolve([])
    })

    const liveMode = createTradingModeValue({
      broker: 'ibkr',
      configured: true,
      connected: true,
      paper: false,
      account_id: 'U1234567',
    })
    renderPage('/trading', 'disconnected', liveMode)

    const startBtn = await screen.findByRole('button', { name: '启动实盘引擎' })
    expect(screen.getByText('AUTONOMOUS EXECUTION / LIVE')).toBeInTheDocument()
    fireEvent.click(startBtn)

    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(screen.getByText('确认启动实盘自动交易')).toBeInTheDocument()
    expect(
      screen.getAllByText('IBKR 真实账户 (U1234567)').length,
    ).toBeGreaterThanOrEqual(1)
    expect(screen.getByText('1 个实盘策略')).toBeInTheDocument()
    expect(api).not.toHaveBeenCalledWith(
      '/api/engine/resume',
      expect.anything(),
    )

    fireEvent.click(screen.getByRole('button', { name: '确认启动实盘引擎' }))
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/engine/resume',
        expect.objectContaining({ method: 'POST' }),
      ),
    )
  })

  it('keeps one-click engine resume without confirmation in paper mode', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/engine')
        return Promise.resolve({
          status: 'paused',
          operational_status: 'paused',
          reason: '手动暂停',
          broker: 'alpaca',
          paper: true,
          last_heartbeat: '2026-07-15T01:05:00Z',
        })
      if (path === '/api/engine/resume') return Promise.resolve({ ok: true })
      return Promise.resolve([])
    })

    const paperMode = createTradingModeValue({
      broker: 'alpaca',
      configured: true,
      connected: true,
      paper: true,
    })
    renderPage('/trading', 'disconnected', paperMode)

    const startBtn = await screen.findByRole('button', { name: '启动引擎' })
    expect(screen.queryByText(/策略下单将影响真实资金/)).not.toBeInTheDocument()

    fireEvent.click(startBtn)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/engine/resume',
        expect.objectContaining({ method: 'POST' }),
      ),
    )
  })
  it('guards clearing execution safety quarantine behind a critical ConfirmDialog with incident symbols and inline error handling', async () => {
    let settleClear!: (ok: boolean) => void
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/engine')
        return Promise.resolve({
          status: 'paused',
          operational_status: 'paused',
          broker: 'ibkr',
          paper: true,
          reason: '执行安全隔离',
          active_incidents: ['AAPL', 'TSLA'],
        })
      if (path === '/api/engine/clear-incidents' && init?.method === 'POST') {
        return new Promise((resolve, reject) => {
          settleClear = (ok: boolean) =>
            ok
              ? resolve({ ok: true })
              : reject(new Error('仍有未核对的开放委托'))
        })
      }
      if (path.startsWith('/api/portfolio'))
        return Promise.resolve({
          status: 'ok',
          as_of: 'now',
          source: 'ibkr',
          paper: true,
          errors: [],
          checks: [],
          orders: [],
        })
      return Promise.resolve([])
    })

    renderPage()
    const trigger = await screen.findByRole('button', {
      name: '确认安全并解除隔离',
    })
    fireEvent.click(trigger)

    const dialog = screen.getByRole('dialog', { name: '确认解除执行安全隔离' })
    expect(within(dialog).getByText('AAPL、TSLA')).toBeInTheDocument()
    const confirmButton = within(dialog).getByRole('button', {
      name: '确认安全并解除隔离',
    })
    expect(confirmButton).toBeDisabled()
    expect(
      api.mock.calls.some(([p]) => p === '/api/engine/clear-incidents'),
    ).toBe(false)

    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(
      api.mock.calls.some(([p]) => p === '/api/engine/clear-incidents'),
    ).toBe(false)

    fireEvent.click(trigger)
    const openDialog = screen.getByRole('dialog', {
      name: '确认解除执行安全隔离',
    })
    fireEvent.change(within(openDialog).getByPlaceholderText('确认解除隔离'), {
      target: { value: '确认解除隔离' },
    })
    const unlockedConfirm = within(openDialog).getByRole('button', {
      name: '确认安全并解除隔离',
    })
    expect(unlockedConfirm).not.toBeDisabled()
    fireEvent.click(unlockedConfirm)

    await waitFor(() =>
      expect(
        within(openDialog).getByRole('button', { name: '取消' }),
      ).toBeDisabled(),
    )
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(
      screen.getByRole('dialog', { name: '确认解除执行安全隔离' }),
    ).toBeInTheDocument()

    settleClear(false)
    expect(await within(openDialog).findByRole('alert')).toHaveTextContent(
      '仍有未核对的开放委托',
    )

    fireEvent.click(
      within(openDialog).getByRole('button', { name: '确认安全并解除隔离' }),
    )
    await waitFor(() =>
      expect(
        within(openDialog).getByRole('button', { name: '取消' }),
      ).toBeDisabled(),
    )
    settleClear(true)
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    )
    expect(
      api.mock.calls.filter(([p]) => p === '/api/engine/clear-incidents'),
    ).toHaveLength(2)
  })
  it('shows BrokerSetupGate, disables engine start, and shows calm open-orders banner when broker is unconfigured', async () => {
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
      if (path === '/api/engine')
        return Promise.resolve({
          status: 'paused',
          operational_status: 'paused',
          reason: '首次启动，等待用户开启',
        })
      if (path === '/api/strategies') return Promise.resolve([])
      if (path.startsWith('/api/signals')) return Promise.resolve([])
      if (path.startsWith('/api/portfolio'))
        return Promise.resolve({
          status: 'unavailable',
          as_of: '2026-12-24T00:00:00Z',
          source: 'alpaca',
          paper: true,
          errors: ['券商未配置'],
          checks: [],
        })
      return Promise.resolve([])
    })

    const { container } = renderPage('/trading')

    expect(
      await screen.findByText('连接券商模拟账户，解锁自动交易与实时快照'),
    ).toBeInTheDocument()
    expect(
      screen.getByRole('link', { name: '配置券商连接 →' }),
    ).toHaveAttribute('href', '/settings#broker-credentials')
    expect(screen.getByRole('button', { name: /启动引擎/ })).toBeDisabled()
    expect(
      screen.getByText('尚未配置券商连接，无法读取开放订单'),
    ).toBeInTheDocument()
    expect(container.querySelector('.danger-callout')).toBeNull()
  })

  it('renders action.error directly below the engine-hero card', async () => {
    api.mockImplementation((path: string, init?: { method?: string }) => {
      if (path === '/api/connection')
        return Promise.resolve({
          configured: true,
          connected: true,
          state: 'connected',
          paper: true,
          feed: 'iex',
          message: '已连接',
        })
      if (path === '/api/engine')
        return Promise.resolve({
          status: 'paused',
          operational_status: 'paused',
          reason: '已暂停',
        })
      if (path === '/api/engine/resume' && init?.method === 'POST')
        return Promise.reject(new Error('请先完成券商连接配置'))
      if (path === '/api/strategies') return Promise.resolve([])
      if (path.startsWith('/api/signals')) return Promise.resolve([])
      if (path.startsWith('/api/portfolio'))
        return Promise.resolve({
          status: 'ok',
          as_of: '2026-12-24T00:00:00Z',
          source: 'alpaca',
          paper: true,
          errors: [],
          checks: [],
          orders: [],
        })
      return Promise.resolve([])
    })

    const { container } = renderPage('/trading')
    fireEvent.click(await screen.findByRole('button', { name: /启动引擎/ }))

    const errorText = await screen.findByText('请先完成券商连接配置')
    const heroCard = container.querySelector('.engine-hero')!
    const riskCardHeading = screen.getByText('熔断与撤单记录')
    expect(
      heroCard.compareDocumentPosition(errorText) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy()
    expect(
      errorText.compareDocumentPosition(riskCardHeading) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy()
  })
  it('shows clickable strategy and symbol links in signals table and filters signals', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/engine')
        return Promise.resolve({
          status: 'running',
          operational_status: 'active',
          reason: 'ok',
        })
      if (path === '/api/strategies')
        return Promise.resolve([
          {
            id: 'strat-1',
            name: '动量策略',
            enabled: true,
            is_template: false,
            definition: { symbols: ['AAPL'], timeframe: '15Min' },
          },
        ])
      if (path.startsWith('/api/signals'))
        return Promise.resolve([
          {
            id: 'sig-1',
            strategy_id: 'strat-1',
            symbol: 'AAPL',
            action: 'buy',
            price: 210,
            status: 'filled',
            filled_qty: 10,
            reason: '金叉突破',
            created_at: '2026-07-15T10:00:00Z',
          },
          {
            id: 'sig-2',
            strategy_id: 'strat-other',
            symbol: 'MSFT',
            action: 'sell',
            price: 420,
            status: 'rejected',
            filled_qty: 0,
            reason: '风控拦截',
            created_at: '2026-07-15T09:00:00Z',
          },
        ])
      return Promise.resolve([])
    })

    renderPage('/trading')
    const symbolLink = await screen.findByRole('link', { name: 'AAPL' })
    expect(symbolLink).toHaveAttribute('href', '/market?symbol=AAPL')
    const stratLinks = screen.getAllByRole('link', { name: '动量策略' })
    expect(
      stratLinks.some(
        (el) => el.getAttribute('href') === '/strategies/strat-1',
      ),
    ).toBe(true)

    fireEvent.change(screen.getByLabelText('搜索信号记录'), {
      target: { value: 'MSFT' },
    })
    expect(screen.queryByRole('link', { name: 'AAPL' })).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'MSFT' })).toHaveAttribute(
      'href',
      '/market?symbol=MSFT',
    )
    expect(screen.getByRole('button', { name: /导出 CSV/ })).toBeEnabled()
  })
})
