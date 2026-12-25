import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import {
  createMemoryRouter,
  Link,
  MemoryRouter,
  RouterProvider,
  useLocation,
} from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { BROKER_INVALIDATE_KEYS, BROKER_REMOVE_KEYS } from '../queryCache'
import SettingsPage from './Settings'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({
  api,
  ApiError: class ApiError extends Error {},
  formatTime: (value?: string | null) => (value ? `UTC+8 ${value}` : '—'),
}))

function LocationSpy() {
  const location = useLocation()
  return <div data-testid="location-search">{location.search}</div>
}

function renderPage(url = '/settings') {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return {
    ...render(
      <MemoryRouter initialEntries={[url]}>
        <QueryClientProvider client={client}>
          <SettingsPage />
          <LocationSpy />
        </QueryClientProvider>
      </MemoryRouter>,
    ),
    client,
  }
}

describe('SettingsPage', () => {
  afterEach(() => {
    cleanup()
    vi.useRealTimers()
  })

  beforeEach(() => {
    api.mockReset()
    api.mockImplementation((path: string) => {
      if (path === '/api/connection')
        return Promise.resolve({
          configured: false,
          connected: false,
          state: 'unconfigured',
          paper: true,
          feed: 'iex',
          source: 'none',
          message: '请配置密钥',
        })
      if (path === '/api/connection/config')
        return Promise.resolve({
          configured: false,
          paper: true,
          source: 'none',
          api_key_hint: null,
          feed: 'iex',
          updated_at: null,
        })
      if (path === '/api/brokers/config')
        return Promise.resolve({
          broker: 'alpaca',
          trading_mode: 'paper',
          ibkr_gateway_url: 'https://127.0.0.1:5000/v1/api',
          ibkr_account_id: '',
          ibkr_verify_tls: true,
          revision: 0,
          market_data_source: 'alpaca',
        })
      if (path === '/api/brokers/market-data')
        return Promise.resolve({
          source: 'alpaca',
          label: 'Alpaca 免费行情',
          live: 'IEX',
          history: 'SIP',
        })
      if (path === '/api/ai/config')
        return Promise.resolve({
          provider: 'openai',
          base_url: 'https://api.openai.com/v1',
          model: 'gpt-4o-mini',
          configured: false,
          api_key_hint: null,
        })
      if (path === '/api/auth/me')
        return Promise.resolve({ id: 1, username: 'admin', role: 'admin' })
      return Promise.resolve({
        configured: true,
        paper: true,
        source: 'web',
        api_key_hint: '...ABCD',
        feed: 'iex',
        updated_at: null,
      })
    })
  })

  it('submits Paper credentials from the broker tab without showing AI or full market data cards in between', async () => {
    renderPage()
    const secret = await screen.findByLabelText('API Secret Key')
    expect(secret).toHaveAttribute('type', 'password')
    expect(
      screen.queryByRole('heading', { name: 'AI 策略助手' }),
    ).not.toBeInTheDocument()
    expect(
      screen.queryByRole('heading', { name: /行情来源/ }),
    ).not.toBeInTheDocument()
    expect(await screen.findByText(/当前券商为 Alpaca/)).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('API Key ID'), {
      target: { value: 'PK-ABCD' },
    })
    fireEvent.change(secret, { target: { value: 'paper-secret' } })
    fireEvent.click(screen.getByRole('button', { name: '验证并保存连接' }))

    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/connection/config',
        expect.objectContaining({ method: 'PUT' }),
      ),
    )
    const saveCall = api.mock.calls.find(
      ([path, init]) =>
        path === '/api/connection/config' && init?.method === 'PUT',
    )
    expect(saveCall?.[1].body).toContain('PK-ABCD')
    expect(screen.queryByText('paper-secret')).not.toBeInTheDocument()
  })

  it('shows circuit breaker diagnostics and system boundaries on the diagnostics tab', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/connection')
        return Promise.resolve({
          configured: true,
          connected: false,
          state: 'circuit_open',
          paper: true,
          feed: 'iex',
          source: 'web',
          message: '连续连接失败，正在等待自动恢复',
          consecutive_failures: 5,
          last_success_at: '2026-07-15T01:00:00Z',
          last_failure_at: '2026-07-15T01:05:00Z',
          retry_at: '2026-07-15T01:06:00Z',
          last_error_category: 'tls',
        })
      if (path === '/api/connection/config')
        return Promise.resolve({
          configured: true,
          paper: true,
          source: 'web',
          api_key_hint: '...ABCD',
          feed: 'iex',
          updated_at: '2026-07-15T00:00:00Z',
        })
      if (path === '/api/brokers/market-data')
        return Promise.resolve({
          source: 'alpaca',
          label: 'Alpaca 免费行情',
          live: 'IEX',
          history: 'SIP',
        })
      return Promise.resolve({})
    })

    renderPage('/settings?tab=diagnostics')

    expect(
      (await screen.findAllByText('Alpaca 连接保护中')).length,
    ).toBeGreaterThan(0)
    expect(screen.getByText('最近连接成功')).toBeInTheDocument()
    expect(screen.getByText('UTC+8 2026-07-15T01:00:00Z')).toBeInTheDocument()
    expect(screen.getByText('最近连接失败')).toBeInTheDocument()
    expect(screen.getByText('UTC+8 2026-07-15T01:05:00Z')).toBeInTheDocument()
    expect(screen.getByText('下次自动重试')).toBeInTheDocument()
    expect(screen.getByText('UTC+8 2026-07-15T01:06:00Z')).toBeInTheDocument()
    expect(screen.getByText('5 次')).toBeInTheDocument()
    expect(screen.getByText('TLS 安全连接')).toBeInTheDocument()
    expect(screen.getByText('模拟账户')).toBeInTheDocument()
    expect(screen.queryByText('Paper Trading')).not.toBeInTheDocument()
    expect(
      screen.queryByText(/data\/\.credentials\.key/),
    ).not.toBeInTheDocument()
    expect(
      screen.getByRole('heading', { name: '服务器存储与系统边界' }),
    ).toBeInTheDocument()
  })

  it('renders connected status with success-callout and localizes operation issues', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/connection')
        return Promise.resolve({
          configured: true,
          connected: true,
          state: 'connected',
          paper: true,
          feed: 'iex',
          source: 'web',
          message: '连接正常',
          operation_issues: [
            {
              operation: 'option_bars',
              channel: 'data',
              category: 'upstream_5xx',
              at: '2026-07-15T01:05:00Z',
            },
          ],
        })
      if (path === '/api/connection/config')
        return Promise.resolve({
          configured: true,
          paper: true,
          source: 'web',
          api_key_hint: '...ABCD',
          feed: 'iex',
          updated_at: '2026-07-15T00:00:00Z',
        })
      return Promise.resolve({})
    })

    renderPage('/settings?tab=diagnostics')
    const statusBox = await screen.findByText('连接正常')
    expect(statusBox).toHaveClass('success-callout')
    expect(screen.getByText('待复核 · 期权K线')).toBeInTheDocument()
    expect(screen.getByText(/券商上游服务/)).toBeInTheDocument()
  })

  it('switches to security tab and syncs URL query param', async () => {
    renderPage('/settings?tab=security')
    expect(
      await screen.findByRole('heading', { name: '账户与会话安全' }),
    ).toBeInTheDocument()
    fireEvent.click(screen.getByRole('tab', { name: '券商与行情' }))
    expect(screen.getByTestId('location-search').textContent).toBe(
      '?tab=broker',
    )
    expect(await screen.findByLabelText('API Key ID')).toBeInTheDocument()
  })

  it('places the Alpaca credentials card with #broker-credentials below BrokerSettingsPanel and above AiSettingsPanel', async () => {
    renderPage('/settings#broker-credentials')
    const keyHeading = await screen.findByRole('heading', {
      name: 'Alpaca Paper 连接',
    })
    const brokerHeading = screen.getByRole('heading', {
      name: '券商与交易账户',
    })
    const keyCard = document.getElementById('broker-credentials')

    expect(keyCard).not.toBeNull()
    expect(keyCard).toContainElement(keyHeading)
    expect(
      brokerHeading.compareDocumentPosition(keyHeading) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy()

    fireEvent.click(screen.getByRole('tab', { name: 'AI 助手' }))
    expect(
      await screen.findByRole('heading', { name: /AI 策略助手/ }),
    ).toBeInTheDocument()
  })

  it('shows post-save links to strategies, backtests, and trading while keeping the engine-paused notice', async () => {
    renderPage()
    fireEvent.change(await screen.findByLabelText('API Key ID'), {
      target: { value: 'PK-ABCD' },
    })
    fireEvent.change(screen.getByLabelText('API Secret Key'), {
      target: { value: 'paper-secret' },
    })
    fireEvent.click(screen.getByRole('button', { name: '验证并保存连接' }))

    expect(await screen.findByText(/交易引擎已暂停/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: '前往策略库' })).toHaveAttribute(
      'href',
      '/strategies',
    )
    expect(screen.getByRole('link', { name: '运行回测' })).toHaveAttribute(
      'href',
      '/backtests',
    )
    expect(screen.getByRole('link', { name: '打开自动交易' })).toHaveAttribute(
      'href',
      '/trading',
    )
  })

  it('resets broker query caches when saving and removing Alpaca credentials', async () => {
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/connection')
        return Promise.resolve({
          configured: true,
          connected: true,
          state: 'connected',
          paper: true,
          feed: 'iex',
          source: 'web',
          message: '连接正常',
        })
      if (path === '/api/connection/config' && !init)
        return Promise.resolve({
          configured: true,
          paper: true,
          source: 'web',
          api_key_hint: '...ABCD',
          feed: 'iex',
          updated_at: null,
        })
      if (path === '/api/brokers/config')
        return Promise.resolve({
          broker: 'alpaca',
          trading_mode: 'paper',
          ibkr_gateway_url: 'https://127.0.0.1:5000/v1/api',
          ibkr_account_id: '',
          ibkr_verify_tls: true,
          revision: 0,
          market_data_source: 'alpaca',
        })
      if (path === '/api/brokers/market-data')
        return Promise.resolve({
          source: 'alpaca',
          label: 'Alpaca 免费行情',
          live: 'IEX',
          history: 'SIP',
        })
      return Promise.resolve({
        configured: true,
        paper: true,
        source: 'web',
        api_key_hint: '...ABCD',
        feed: 'iex',
        updated_at: null,
      })
    })

    const { client } = renderPage()
    const keyInput = await screen.findByLabelText('API Key ID')
    await waitFor(() => expect(client.isFetching()).toBe(0))

    const removeSpy = vi.spyOn(client, 'removeQueries')
    const invalidateSpy = vi.spyOn(client, 'invalidateQueries')

    fireEvent.change(keyInput, { target: { value: 'PK-NEW1' } })
    fireEvent.change(screen.getByLabelText('API Secret Key'), {
      target: { value: 'secret-new' },
    })
    fireEvent.click(screen.getByRole('button', { name: '验证并保存连接' }))

    await waitFor(() =>
      expect(invalidateSpy).toHaveBeenCalledWith({
        queryKey: ['market-data-info'],
      }),
    )
    expect(removeSpy.mock.calls.map(([arg]) => arg)).toEqual(
      BROKER_REMOVE_KEYS.map((key) => ({ queryKey: [key] })),
    )
    expect(invalidateSpy.mock.calls.map(([arg]) => arg)).toEqual(
      BROKER_INVALIDATE_KEYS.map((key) => ({ queryKey: [key] })),
    )

    removeSpy.mockClear()
    invalidateSpy.mockClear()

    fireEvent.click(screen.getByRole('button', { name: '移除网页配置' }))
    fireEvent.click(await screen.findByRole('button', { name: '确认移除' }))

    await waitFor(() =>
      expect(api).toHaveBeenCalledWith('/api/connection/config', {
        method: 'DELETE',
      }),
    )
    await waitFor(() =>
      expect(invalidateSpy).toHaveBeenCalledWith({
        queryKey: ['market-data-info'],
      }),
    )
    expect(removeSpy.mock.calls.map(([arg]) => arg)).toEqual(
      BROKER_REMOVE_KEYS.map((key) => ({ queryKey: [key] })),
    )
    expect(invalidateSpy.mock.calls.map(([arg]) => arg)).toEqual(
      BROKER_INVALIDATE_KEYS.map((key) => ({ queryKey: [key] })),
    )
  })

  it('does not schedule a duplicate /api/connection polling timer', async () => {
    vi.useFakeTimers()
    renderPage()
    await act(async () => {
      await Promise.resolve()
    })
    api.mockClear()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000)
    })
    expect(
      api.mock.calls.filter(([path]) => path === '/api/connection'),
    ).toHaveLength(0)
  })
  it('prompts with ConfirmDialog when leaving /settings with unsaved broker or AI settings edits', async () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    const router = createMemoryRouter(
      [
        {
          path: '/settings',
          element: (
            <div>
              <Link to="/strategies">离开去策略库</Link>
              <SettingsPage />
            </div>
          ),
        },
        { path: '/strategies', element: <div>策略库目标页</div> },
      ],
      { initialEntries: ['/settings'] },
    )
    render(
      <QueryClientProvider client={client}>
        <RouterProvider router={router} />
      </QueryClientProvider>,
    )

    // Edit broker selection to make BrokerSettingsPanel dirty
    const brokerSelect = await screen.findByLabelText('选择券商')
    fireEvent.change(brokerSelect, { target: { value: 'ibkr' } })

    // Attempt to leave /settings -> ConfirmDialog opens
    fireEvent.click(screen.getByRole('link', { name: '离开去策略库' }))
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    expect(screen.queryByText('策略库目标页')).not.toBeInTheDocument()

    // Cancel keeps user on /settings
    fireEvent.click(screen.getByRole('button', { name: '继续编辑' }))
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    )

    // Confirming discard proceeds to /strategies
    fireEvent.click(screen.getByRole('link', { name: '离开去策略库' }))
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '放弃更改' }))
    expect(await screen.findByText('策略库目标页')).toBeInTheDocument()
  })
  it('shows a broker tab-switch button in Diagnostics when broker is unconfigured', async () => {
    renderPage('/settings?tab=diagnostics')

    const switchButton = await screen.findByRole('button', {
      name: '前往配置券商 →',
    })
    fireEvent.click(switchButton)

    expect(await screen.findByLabelText('API Key ID')).toBeInTheDocument()
    expect(screen.getByTestId('location-search').textContent).toBe(
      '?tab=broker',
    )
  })
})
