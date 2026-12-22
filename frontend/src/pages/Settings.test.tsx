import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import SettingsPage from './Settings'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({
  api,
  ApiError: class ApiError extends Error {},
  formatTime: (value?: string | null) => value ? `UTC+8 ${value}` : '—',
}))

function renderPage(initialEntry = '/settings') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<MemoryRouter initialEntries={[initialEntry]}><QueryClientProvider client={client}><SettingsPage /></QueryClientProvider></MemoryRouter>)
}

describe('SettingsPage', () => {
  afterEach(cleanup)

  beforeEach(() => {
    api.mockReset()
    api.mockImplementation((path: string) => {
      if (path === '/api/connection') return Promise.resolve({ configured: false, connected: false, state: 'unconfigured', paper: true, feed: 'iex', source: 'none', message: '请配置密钥' })
      if (path === '/api/connection/config') return Promise.resolve({ configured: false, paper: true, source: 'none', api_key_hint: null, feed: 'iex', updated_at: null })
      return Promise.resolve({ configured: true, paper: true, source: 'web', api_key_hint: '...ABCD', feed: 'iex', updated_at: null })
    })
  })

  it('submits Paper credentials from the settings form without showing the saved secret', async () => {
    renderPage()
    const secret = await screen.findByLabelText('API Secret Key')
    expect(secret).toHaveAttribute('type', 'password')
    fireEvent.change(screen.getByLabelText('API Key ID'), { target: { value: 'PK-ABCD' } })
    fireEvent.change(secret, { target: { value: 'paper-secret' } })
    fireEvent.click(screen.getByRole('button', { name: '验证并保存连接' }))

    await waitFor(() => expect(api).toHaveBeenCalledWith('/api/connection/config', expect.objectContaining({ method: 'PUT' })))
    const saveCall = api.mock.calls.find(([path, init]) => path === '/api/connection/config' && init?.method === 'PUT')
    expect(saveCall?.[1].body).toContain('PK-ABCD')
    expect(screen.queryByText('paper-secret')).not.toBeInTheDocument()
  })

  it('shows circuit breaker diagnostics and recovery timing', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/connection') return Promise.resolve({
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
      if (path === '/api/connection/config') return Promise.resolve({ configured: true, paper: true, source: 'web', api_key_hint: '...ABCD', feed: 'iex', updated_at: '2026-07-15T00:00:00Z' })
      return Promise.resolve({})
    })

    renderPage()

    expect((await screen.findAllByText('Alpaca 连接保护中')).length).toBeGreaterThan(0)
    expect(screen.getByText('最近连接成功')).toBeInTheDocument()
    expect(screen.getByText('UTC+8 2026-07-15T01:00:00Z')).toBeInTheDocument()
    expect(screen.getByText('最近连接失败')).toBeInTheDocument()
    expect(screen.getByText('UTC+8 2026-07-15T01:05:00Z')).toBeInTheDocument()
    expect(screen.getByText('下次自动重试')).toBeInTheDocument()
    expect(screen.getByText('UTC+8 2026-07-15T01:06:00Z')).toBeInTheDocument()
    expect(screen.getByText('5 次')).toBeInTheDocument()
    expect(screen.getByText('TLS 安全连接')).toBeInTheDocument()
  })

  it('places the Alpaca credentials card with #broker-credentials below BrokerSettingsPanel and above AiSettingsPanel', async () => {
    renderPage('/settings#broker-credentials')
    const keyHeading = await screen.findByRole('heading', { name: 'Alpaca Paper 连接' })
    const brokerHeading = screen.getByRole('heading', { name: '券商与交易账户' })
    const aiHeading = screen.getByRole('heading', { name: /AI 策略助手/ })
    const keyCard = document.getElementById('broker-credentials')

    expect(keyCard).not.toBeNull()
    expect(keyCard).toContainElement(keyHeading)
    expect(brokerHeading.compareDocumentPosition(keyHeading) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(keyHeading.compareDocumentPosition(aiHeading) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('shows post-save links to strategies, backtests, and trading while keeping the engine-paused notice', async () => {
    renderPage()
    fireEvent.change(await screen.findByLabelText('API Key ID'), { target: { value: 'PK-ABCD' } })
    fireEvent.change(screen.getByLabelText('API Secret Key'), { target: { value: 'paper-secret' } })
    fireEvent.click(screen.getByRole('button', { name: '验证并保存连接' }))

    expect(await screen.findByText(/交易引擎已暂停/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: '前往策略库' })).toHaveAttribute('href', '/strategies')
    expect(screen.getByRole('link', { name: '运行回测' })).toHaveAttribute('href', '/backtests')
    expect(screen.getByRole('link', { name: '打开自动交易' })).toHaveAttribute('href', '/trading')
  })
})
