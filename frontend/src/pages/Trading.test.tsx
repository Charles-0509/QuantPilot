import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Trading from './Trading'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({
  api,
  formatTime: (value?: string | null) => value || '—',
  money: (value: unknown) => String(value),
}))

function renderPage(url = '/trading') {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <MemoryRouter initialEntries={[url]}>
      <QueryClientProvider client={client}>
        <Trading />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Trading operational status', () => {
  afterEach(cleanup)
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
})
