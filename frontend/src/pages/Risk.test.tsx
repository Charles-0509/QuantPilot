import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Risk from './Risk'
import { ToastProvider } from '../components/Toast'
import {
  WsStatusContext,
  type WsConnectionState,
} from '../components/shellContext'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({
  api,
  formatTime: (value?: string | null) => value || '—',
  money: (value: unknown) => String(value),
  number: (value: unknown) => String(value),
}))

const baseRisk = {
  id: 1,
  max_symbol_pct: 10,
  max_total_exposure_pct: 80,
  max_positions: 8,
  max_daily_loss_pct: 3,
  max_intraday_drawdown_pct: 5,
  stale_data_seconds: 900,
  cash_sweep_enabled: true,
  cash_sweep_symbol: 'SGOV',
  cash_sweep_buffer_pct: 2,
  cash_sweep_paused_until: null,
  cash_sweep_cooldown_minutes: 60,
  cash_sweep_min_trade_usd: 1000,
}

function LocationSpy() {
  const location = useLocation()
  return <div data-testid="location-search">{location.search}</div>
}

function renderRisk(
  url = '/risk',
  wsStatus: WsConnectionState = 'disconnected',
) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return {
    client,
    ...render(
      <ToastProvider>
        <MemoryRouter initialEntries={[url]}>
          <QueryClientProvider client={client}>
            <WsStatusContext.Provider value={wsStatus}>
              <Risk />
              <LocationSpy />
            </WsStatusContext.Provider>
          </QueryClientProvider>
        </MemoryRouter>
      </ToastProvider>,
    ),
  }
}

describe('Risk page semantic callouts, toggle switch, and error display', () => {
  beforeEach(() => {
    api.mockReset()
  })
  afterEach(() => {
    cleanup()
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it.each([
    ['ready', 'success-callout', '可执行'],
    ['disabled', 'info-callout', '未启用'],
    ['paused', 'warning-callout', '已暂停'],
    ['cooldown', 'warning-callout', '冷却中'],
  ] as const)(
    'renders cash sweep %s state with %s and localized order status',
    async (state, expectedClass, expectedLabel) => {
      api.mockImplementation((path: string) => {
        if (path === '/api/engine')
          return Promise.resolve({
            status: 'running',
            broker: 'alpaca',
            paper: true,
            control_context: 'ctx-1',
          })
        if (path === '/api/portfolio')
          return Promise.resolve({
            status: 'ok',
            source: 'alpaca',
            paper: true,
            as_of: '2026-12-21T00:00:00Z',
            errors: [],
            checks: [],
            account: { equity: 100000 },
          })
        if (path === '/api/risk-settings') return Promise.resolve(baseRisk)
        if (path === '/api/cash-sweep/status')
          return Promise.resolve({
            state,
            reason: '状态说明',
            until: null,
            last_rotation_at: null,
            min_trade_usd: 1000,
            recent_orders: [
              {
                reference: 'ref-1',
                created_at: '2026-12-21T00:00:00Z',
                symbol: 'SGOV',
                side: 'buy',
                qty: 10,
                filled_qty: 10,
                status: 'filled',
                reason: null,
              },
            ],
          })
        return Promise.resolve([])
      })

      renderRisk('/risk?tab=cash')

      const toggle = await screen.findByRole('switch', {
        name: '启用自动现金管理',
      })
      expect(toggle).toHaveAttribute('aria-checked', 'true')

      const cashHeading = screen.getByRole('heading', {
        name: '闲置资金自动收益管理',
      })
      expect(cashHeading).toHaveClass('section-heading-inline')
      expect(cashHeading.querySelector('svg')).not.toBeNull()

      const statusLabel = await screen.findByText(
        `当前执行状态：${expectedLabel}`,
      )
      expect(statusLabel.closest('div')).toHaveClass(expectedClass)

      const explanatory = screen.getByText(
        /冷却结束后，系统按可用现金和风控上限计算买入量/,
      )
      expect(explanatory).toHaveClass('info-callout')

      expect(
        screen.getByText(/SGOV 买入 10 \/ 10 股 · 已成交/),
      ).toBeInTheDocument()
    },
  )

  it('displays clean error messages without raw Error: prefix on save failure', async () => {
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/risk-settings' && init?.method === 'PUT')
        return Promise.reject(new Error('风控参数超出允许范围'))
      if (path === '/api/risk-settings') return Promise.resolve(baseRisk)
      if (path === '/api/engine')
        return Promise.resolve({
          status: 'paused',
          broker: 'alpaca',
          paper: true,
          control_context: 'ctx-1',
        })
      if (path === '/api/portfolio')
        return Promise.resolve({
          status: 'ok',
          source: 'alpaca',
          paper: true,
          as_of: '2026-12-21T00:00:00Z',
          errors: [],
          checks: [],
          account: { equity: 100000 },
        })
      if (path === '/api/cash-sweep/status')
        return Promise.resolve({
          state: 'disabled',
          reason: '已关闭',
          until: null,
          last_rotation_at: null,
          min_trade_usd: 1000,
        })
      return Promise.resolve([])
    })

    renderRisk('/risk')
    fireEvent.click(await screen.findByRole('button', { name: '保存风控参数' }))
    await waitFor(() =>
      expect(
        screen.getAllByText('风控参数超出允许范围').length,
      ).toBeGreaterThan(0),
    )
    expect(screen.queryByText(/^Error:/)).not.toBeInTheDocument()
  })

  it('preserves unsaved edits across background refetches and shows pending label + toast on save', async () => {
    let serverMaxSymbol = 20
    let resolveSave: ((value: unknown) => void) | undefined

    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/engine')
        return Promise.resolve({
          status: 'running',
          broker: 'alpaca',
          paper: true,
          control_context: 'ctx-1',
        })
      if (path === '/api/portfolio')
        return Promise.resolve({
          equity: 100000,
          cash: 50000,
          positions: [],
          open_orders: [],
        })
      if (path === '/api/risk-settings' && !init)
        return Promise.resolve({ ...baseRisk, max_symbol_pct: serverMaxSymbol })
      if (path === '/api/risk-settings' && init?.method === 'PUT') {
        const body = JSON.parse(String(init.body))
        serverMaxSymbol = body.max_symbol_pct
        return new Promise((resolve) => {
          resolveSave = resolve
        })
      }
      if (path === '/api/cash-sweep/status')
        return Promise.resolve({
          state: 'disabled',
          reason: '未启用',
          recent_orders: [],
        })
      return Promise.resolve([])
    })

    const { client } = renderRisk('/risk')
    const input = await screen.findByLabelText('单只股票最大仓位 %')
    expect(input).toHaveValue(20)

    fireEvent.change(input, { target: { value: '35' } })
    expect(input).toHaveValue(35)

    serverMaxSymbol = 25
    await client.refetchQueries({ queryKey: ['risk-settings'] })
    expect(screen.getByLabelText('单只股票最大仓位 %')).toHaveValue(35)

    fireEvent.click(screen.getByRole('button', { name: '保存风控参数' }))
    expect(
      await screen.findByRole('button', { name: '正在保存...' }),
    ).toBeDisabled()

    resolveSave?.({ ...baseRisk, max_symbol_pct: 35 })
    await waitFor(() =>
      expect(screen.getAllByText('全局风控参数已保存').length).toBeGreaterThan(
        0,
      ),
    )
  })

  it('hides cash management tab on IBKR accounts and falls back to limits if ?tab=cash is requested', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/engine')
        return Promise.resolve({
          status: 'paused',
          broker: 'ibkr',
          paper: true,
          control_context: 'ibkr-ctx',
        })
      if (path === '/api/risk-settings')
        return Promise.resolve({ ...baseRisk, cash_sweep_enabled: false })
      if (path === '/api/portfolio')
        return Promise.resolve({
          as_of: '2026-12-21T00:00:00Z',
          source: 'ibkr',
          paper: true,
          status: 'ok',
          errors: [],
          checks: [],
        })
      return Promise.resolve([])
    })

    renderRisk('/risk?tab=cash')
    expect(
      await screen.findByRole('heading', { name: '全局风险参数' }),
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('tab', { name: '现金管理' }),
    ).not.toBeInTheDocument()
  })

  it('scopes global risk limit saves so unsaved cash sweep edits are never submitted', async () => {
    let serverSettings = { ...baseRisk, cash_sweep_enabled: false }
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/engine')
        return Promise.resolve({
          status: 'paused',
          broker: 'alpaca',
          paper: true,
          control_context: 'alpaca-ctx',
        })
      if (path === '/api/risk-settings' && !init)
        return Promise.resolve(serverSettings)
      if (path === '/api/risk-settings' && init?.method === 'PUT') {
        serverSettings = JSON.parse(String(init.body))
        return Promise.resolve(serverSettings)
      }
      if (path === '/api/cash-sweep/status')
        return Promise.resolve({
          state: 'disabled',
          reason: '未启用',
          until: null,
          last_rotation_at: null,
          min_trade_usd: 500,
        })
      if (path === '/api/portfolio')
        return Promise.resolve({
          as_of: '2026-12-21T00:00:00Z',
          source: 'alpaca',
          paper: true,
          status: 'ok',
          errors: [],
          checks: [],
        })
      return Promise.resolve([])
    })

    renderRisk('/risk')
    fireEvent.click(await screen.findByRole('tab', { name: '现金管理' }))
    expect(screen.getByTestId('location-search').textContent).toBe('?tab=cash')

    const toggle = await screen.findByRole('switch', {
      name: '启用自动现金管理',
    })
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-checked', 'true')

    fireEvent.click(screen.getByRole('tab', { name: '全局风控' }))
    expect(screen.getByTestId('location-search').textContent).toBe(
      '?tab=limits',
    )
    fireEvent.change(screen.getByLabelText('单只股票最大仓位 %'), {
      target: { value: '15' },
    })
    fireEvent.click(screen.getByRole('button', { name: '保存风控参数' }))

    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/risk-settings',
        expect.objectContaining({ method: 'PUT' }),
      ),
    )
    const putCall = api.mock.calls.find(
      ([path, init]) => path === '/api/risk-settings' && init?.method === 'PUT',
    )
    const submitted = JSON.parse(String(putCall?.[1]?.body))
    expect(submitted.max_symbol_pct).toBe(15)
    expect(submitted.cash_sweep_enabled).toBe(false)
  })

  it('slows Risk and RiskActions polling when WebSocket is connected and restores fallback intervals when disconnected', async () => {
    vi.useFakeTimers()
    api.mockImplementation((path: string) => {
      if (path === '/api/engine')
        return Promise.resolve({
          status: 'running',
          broker: 'alpaca',
          paper: true,
          control_context: 'alpaca:paper',
        })
      if (path === '/api/portfolio')
        return Promise.resolve({
          status: 'ok',
          as_of: 'now',
          source: 'alpaca',
          paper: true,
          errors: [],
          checks: [],
        })
      if (path === '/api/risk-settings') return Promise.resolve(baseRisk)
      if (path === '/api/cash-sweep/status')
        return Promise.resolve({ state: 'ready', reason: 'ok' })
      return Promise.resolve([])
    })

    renderRisk('/risk', 'connected')
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1)
    })
    api.mockClear()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(35_000)
    })
    expect(
      api.mock.calls.filter(([path]) => path === '/api/engine'),
    ).toHaveLength(0)
    expect(
      api.mock.calls.filter(([path]) => path === '/api/portfolio'),
    ).toHaveLength(0)
    expect(
      api.mock.calls.filter(([path]) => path === '/api/cash-sweep/status'),
    ).toHaveLength(0)
    expect(
      api.mock.calls.filter(([path]) => path.startsWith('/api/risk/actions')),
    ).toHaveLength(0)

    cleanup()
    renderRisk('/risk', 'disconnected')
    await act(async () => {
      await Promise.resolve()
    })
    api.mockClear()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(31_000)
    })
    expect(
      api.mock.calls.filter(([path]) => path === '/api/engine').length,
    ).toBeGreaterThanOrEqual(6)
    expect(
      api.mock.calls.filter(([path]) => path === '/api/portfolio').length,
    ).toBeGreaterThanOrEqual(3)
    expect(
      api.mock.calls.filter(([path]) => path === '/api/cash-sweep/status')
        .length,
    ).toBeGreaterThanOrEqual(1)
    expect(
      api.mock.calls.filter(([path]) => path.startsWith('/api/risk/actions'))
        .length,
    ).toBeGreaterThanOrEqual(2)
  })
  it('converts cash-sweep pause input in Asia/Shanghai UTC+8 and ignores invalid timestamps safely', async () => {
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/engine')
        return Promise.resolve({
          status: 'running',
          broker: 'alpaca',
          paper: true,
          control_context: 'ctx-1',
        })
      if (path === '/api/portfolio')
        return Promise.resolve({
          status: 'ok',
          source: 'alpaca',
          paper: true,
          as_of: '2026-12-21T00:00:00Z',
          errors: [],
          checks: [],
          account: { equity: 100000 },
        })
      if (path === '/api/risk-settings' && init?.method === 'PUT')
        return Promise.resolve(JSON.parse(String(init.body)))
      if (path === '/api/risk-settings')
        return Promise.resolve({
          ...baseRisk,
          cash_sweep_paused_until: 'not-a-valid-date',
        })
      if (path === '/api/cash-sweep/status')
        return Promise.resolve({
          state: 'ready',
          reason: '可执行',
          until: null,
          last_rotation_at: null,
          min_trade_usd: 1000,
        })
      return Promise.resolve([])
    })

    renderRisk('/risk?tab=cash')
    const pauseInput = (await screen.findByLabelText(
      /暂停自动买入至（北京时间，留空为不暂停）/,
    )) as HTMLInputElement
    expect(pauseInput.value).toBe('')
    expect(screen.getByText('按北京时间 (UTC+8) 保存')).toBeInTheDocument()

    fireEvent.change(pauseInput, { target: { value: '2026-12-25T09:30' } })
    expect(pauseInput.value).toBe('2026-12-25T09:30')
    expect(
      screen.getByText('按北京时间 (UTC+8) 保存 · 对应 UTC 01:30'),
    ).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '保存现金管理设置' }))
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/risk-settings',
        expect.objectContaining({ method: 'PUT' }),
      ),
    )
    const putCall = api.mock.calls.find(
      ([path, init]) => path === '/api/risk-settings' && init?.method === 'PUT',
    )
    const submitted = JSON.parse(String(putCall?.[1]?.body))
    expect(submitted.cash_sweep_paused_until).toBe('2026-12-25T01:30:00.000Z')
  })

  it('shows inline Chinese errors, blocks PUT /api/risk-settings, and clamps RiskGauge for out-of-range values', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/engine')
        return Promise.resolve({
          status: 'running',
          broker: 'alpaca',
          paper: true,
          control_context: 'ctx-1',
        })
      if (path === '/api/portfolio')
        return Promise.resolve({
          status: 'ok',
          source: 'alpaca',
          paper: true,
          as_of: '2026-12-21T00:00:00Z',
          errors: [],
          checks: [],
          account: { equity: 100000 },
        })
      if (path === '/api/risk-settings') return Promise.resolve(baseRisk)
      if (path === '/api/cash-sweep/status')
        return Promise.resolve({
          state: 'ready',
          reason: '可执行',
          until: null,
          last_rotation_at: null,
          min_trade_usd: 1000,
        })
      return Promise.resolve([])
    })

    const { container } = renderRisk('/risk')
    const maxSymbolInput = await screen.findByLabelText('单只股票最大仓位 %')
    fireEvent.change(maxSymbolInput, { target: { value: '-10' } })

    expect(screen.getByRole('alert')).toHaveTextContent(/单只股票最大仓位/)
    const saveLimitsBtn = screen.getByRole('button', { name: '保存风控参数' })
    expect(saveLimitsBtn).toBeDisabled()
    fireEvent.click(saveLimitsBtn)
    expect(
      api.mock.calls.filter(
        ([path, init]) =>
          path === '/api/risk-settings' && init?.method === 'PUT',
      ),
    ).toHaveLength(0)

    const gaugeBar = container.querySelector('.risk-bar span') as HTMLElement
    expect(gaugeBar.style.width).toBe('0%')

    fireEvent.click(screen.getByRole('tab', { name: '现金管理' }))
    fireEvent.change(await screen.findByLabelText('买入/赎回后冷却（分钟）'), {
      target: { value: '2000' },
    })
    fireEvent.change(screen.getByLabelText('赎回缓冲超额 % (默认 2%)'), {
      target: { value: '25' },
    })

    const alerts = screen.getAllByRole('alert').map((el) => el.textContent)
    expect(alerts).toContain('冷却时间须在 0 至 1440 分钟之间')
    expect(alerts).toContain('缓冲比例须在 0% 至 20% 之间')
    expect(
      screen.getByRole('button', { name: '保存现金管理设置' }),
    ).toBeDisabled()
  })
  it('renders a calm BrokerSetupGate banner instead of a red danger callout when broker is unconfigured', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/engine')
        return Promise.resolve({
          status: 'paused',
          broker: 'alpaca',
          paper: true,
        })
      if (path === '/api/risk-settings') return Promise.resolve(baseRisk)
      if (path === '/api/portfolio')
        return Promise.resolve({
          as_of: '2026-12-24T00:00:00Z',
          source: 'alpaca',
          paper: true,
          status: 'unavailable',
          errors: ['券商未配置'],
          checks: [],
        })
      return Promise.resolve([])
    })

    const { container } = renderRisk('/risk')
    const link = await screen.findByRole('link', { name: '配置券商 →' })
    expect(link).toHaveAttribute('href', '/settings#broker-credentials')
    expect(container.querySelector('.danger-callout')).toBeNull()
  })
})
