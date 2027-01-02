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
import AlertSettingsPanel from './AlertSettingsPanel'
import { ToastProvider } from './Toast'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({
  api,
  formatTime: (value?: string | null) => value || '—',
}))

function renderPanel() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <ToastProvider>
      <MemoryRouter>
        <QueryClientProvider client={client}>
          <AlertSettingsPanel />
        </QueryClientProvider>
      </MemoryRouter>
    </ToastProvider>,
  )
}

describe('AlertSettingsPanel', () => {
  beforeEach(() => {
    api.mockReset()
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('creates a webhook channel, tests delivery with status/latency, and renders delivery log', async () => {
    const channels = [
      {
        id: 'ch-1',
        name: '实盘值班 Slack',
        channel_type: 'slack',
        url_preview: 'https://hooks.slack.com/••••9999',
        has_bearer_token: false,
        severity_filter: 'critical',
        enabled: true,
        cooldown_seconds: 300,
        created_at: '2026-07-15T00:00:00Z',
        updated_at: '2026-07-15T00:00:00Z',
      },
    ]
    const deliveries = [
      {
        id: 1,
        channel_id: 'ch-1',
        channel_name: '实盘值班 Slack',
        channel_type: 'slack',
        event_category: 'quarantine',
        severity: 'critical',
        symbol: 'SPY',
        message: 'SPY 进入安全隔离',
        status: 'sent',
        http_status: 200,
        latency_ms: 85,
        attempts: 1,
        error: null,
        created_at: '2026-07-15T00:01:00Z',
      },
    ]
    const createdPayloads: Array<Record<string, unknown>> = []

    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/alerts/channels' && !init) {
        return Promise.resolve([...channels])
      }
      if (path.startsWith('/api/alerts/deliveries')) {
        return Promise.resolve([...deliveries])
      }
      if (path === '/api/alerts/channels' && init?.method === 'POST') {
        const body = JSON.parse(String(init.body))
        createdPayloads.push(body)
        return Promise.resolve({
          id: 'ch-2',
          name: body.name,
          channel_type: body.channel_type,
          url_preview: 'https://discord.com/••••abcd',
          has_bearer_token: Boolean(body.bearer_token),
          severity_filter: body.severity_filter,
          enabled: body.enabled,
          cooldown_seconds: body.cooldown_seconds,
          created_at: '2026-07-15T00:02:00Z',
          updated_at: '2026-07-15T00:02:00Z',
        })
      }
      if (
        path === '/api/alerts/channels/ch-1/test' &&
        init?.method === 'POST'
      ) {
        return Promise.resolve({
          ok: true,
          http_status: 200,
          latency_ms: 142,
          error: null,
        })
      }
      return Promise.resolve({})
    })

    renderPanel()

    // Existing channel shows masked URL preview & delivery log row
    expect(
      await screen.findByText(/https:\/\/hooks\.slack\.com\/••••9999/),
    ).toBeInTheDocument()
    expect(screen.getByText('SPY 进入安全隔离')).toBeInTheDocument()
    expect(screen.getByText('已送达')).toBeInTheDocument()

    // Trigger Test Alert -> displays HTTP 200 and latency ms
    fireEvent.click(screen.getByRole('button', { name: /测试告警/ }))
    expect(
      await screen.findByText(/测试成功 · HTTP 200 · 142ms/),
    ).toBeInTheDocument()

    // Create a Discord channel with Verbose severity
    fireEvent.click(screen.getByRole('button', { name: 'Discord' }))
    fireEvent.change(screen.getByLabelText('通道名称'), {
      target: { value: 'Discord 运维群' },
    })
    fireEvent.change(screen.getByLabelText('Webhook URL'), {
      target: { value: 'https://discord.com/api/webhooks/123/secretabcd' },
    })
    fireEvent.change(screen.getByLabelText('告警级别过滤'), {
      target: { value: 'all' },
    })
    fireEvent.click(screen.getByRole('button', { name: /添加告警通道/ }))

    await waitFor(() => expect(createdPayloads).toHaveLength(1))
    expect(createdPayloads[0]).toMatchObject({
      name: 'Discord 运维群',
      channel_type: 'discord',
      severity_filter: 'all',
    })
  })
})
