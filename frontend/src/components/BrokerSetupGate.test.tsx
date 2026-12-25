import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import BrokerSetupGate from './BrokerSetupGate'
import { SnapshotNotice } from './PortfolioPanels'
import StrategyAssistant from './StrategyAssistant'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({
  api,
  formatTime: (value?: string | null) => value || '—',
  money: (value: unknown) => String(value),
  number: (value: unknown) => String(value),
}))

describe('BrokerSetupGate and unconfigured banners', () => {
  afterEach(() => {
    cleanup()
    api.mockReset()
  })

  it('renders card variant with broker settings link and optional secondary action', () => {
    render(
      <MemoryRouter>
        <BrokerSetupGate
          variant="card"
          secondaryAction={{ label: '先浏览策略库', to: '/strategies' }}
        />
      </MemoryRouter>,
    )

    expect(screen.getByText('需要券商连接')).toBeInTheDocument()
    expect(
      screen.getByRole('link', { name: '配置券商连接 →' }),
    ).toHaveAttribute('href', '/settings#broker-credentials')
    expect(screen.getByRole('link', { name: '先浏览策略库' })).toHaveAttribute(
      'href',
      '/strategies',
    )
  })

  it('renders banner variant with onAction button when provided', () => {
    const onAction = vi.fn()
    render(
      <MemoryRouter>
        <BrokerSetupGate
          variant="banner"
          description="尚未配置券商连接"
          actionLabel="前往配置券商 →"
          onAction={onAction}
        />
      </MemoryRouter>,
    )

    const button = screen.getByRole('button', { name: '前往配置券商 →' })
    expect(button).toHaveClass('broker-setup-banner-action')
    fireEvent.click(button)
    expect(onAction).toHaveBeenCalledTimes(1)
  })

  it('renders SnapshotNotice as a calm BrokerSetupGate banner for unconfigured snapshots', () => {
    const { container } = render(
      <MemoryRouter>
        <SnapshotNotice
          snapshot={{
            as_of: '2026-12-24T00:00:00Z',
            source: 'alpaca',
            paper: true,
            status: 'unavailable',
            errors: ['券商未配置'],
            checks: [],
          }}
        />
      </MemoryRouter>,
    )

    expect(container.querySelector('.danger-callout')).toBeNull()
    expect(container.querySelector('.broker-setup-banner')).not.toBeNull()
    expect(screen.getByRole('link', { name: '配置券商 →' })).toHaveAttribute(
      'href',
      '/settings#broker-credentials',
    )
  })

  it('links unconfigured StrategyAssistant warning to /settings?tab=ai with visible link styling', async () => {
    api.mockResolvedValue({ configured: false })
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })

    render(
      <MemoryRouter>
        <QueryClientProvider client={client}>
          <StrategyAssistant current={null} onDraft={() => {}} />
        </QueryClientProvider>
      </MemoryRouter>,
    )

    const link = await screen.findByRole('link', { name: '前往配置 AI 服务 →' })
    expect(link).toHaveAttribute('href', '/settings?tab=ai')
    expect(link).toHaveClass('broker-setup-banner-action')
  })
})
