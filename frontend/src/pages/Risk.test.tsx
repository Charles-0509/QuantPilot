import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Risk from './Risk'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({
  api,
  formatTime: (value?: string | null) => value || '—',
}))

const persistedSettings = {
  id: 1,
  max_symbol_pct: 10,
  max_total_exposure_pct: 80,
  max_positions: 8,
  max_daily_loss_pct: 3,
  max_intraday_drawdown_pct: 5,
  stale_data_seconds: 900,
  cash_sweep_enabled: false,
  cash_sweep_symbol: 'SGOV',
  cash_sweep_buffer_pct: 2,
  cash_sweep_paused_until: null,
  cash_sweep_cooldown_minutes: 60,
  cash_sweep_min_trade_usd: 500,
}

function LocationSpy() {
  const location = useLocation()
  return <div data-testid="location-search">{location.search}</div>
}

function renderRisk(url = '/risk') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <MemoryRouter initialEntries={[url]}>
      <QueryClientProvider client={client}>
        <Risk />
        <LocationSpy />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Risk sub-tabs and scoped saves', () => {
  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  beforeEach(() => {
    api.mockReset()
  })

  it('hides cash management tab on IBKR accounts and falls back to limits if ?tab=cash is requested', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/engine') return Promise.resolve({ status: 'paused', broker: 'ibkr', paper: true, control_context: 'ibkr-ctx' })
      if (path === '/api/risk-settings') return Promise.resolve(persistedSettings)
      if (path === '/api/portfolio') return Promise.resolve({ as_of: '2026-12-21T00:00:00Z', source: 'ibkr', paper: true, status: 'ok', errors: [], checks: [] })
      return Promise.resolve([])
    })

    renderRisk('/risk?tab=cash')
    expect(await screen.findByRole('heading', { name: '全局风险参数' })).toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: '现金管理' })).not.toBeInTheDocument()
    expect(screen.queryByText(/启用自动现金管理|关闭自动现金管理/)).not.toBeInTheDocument()
  })

  it('scopes global risk limit saves so unsaved cash sweep edits are never submitted', async () => {
    let serverSettings = { ...persistedSettings }
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/engine') return Promise.resolve({ status: 'paused', broker: 'alpaca', paper: true, control_context: 'alpaca-ctx' })
      if (path === '/api/risk-settings' && !init) return Promise.resolve(serverSettings)
      if (path === '/api/risk-settings' && init?.method === 'PUT') {
        serverSettings = JSON.parse(String(init.body))
        return Promise.resolve(serverSettings)
      }
      if (path === '/api/cash-sweep/status') return Promise.resolve({ state: 'disabled', reason: '未启用', until: null, last_rotation_at: null, min_trade_usd: 500 })
      if (path === '/api/portfolio') return Promise.resolve({ as_of: '2026-12-21T00:00:00Z', source: 'alpaca', paper: true, status: 'ok', errors: [], checks: [] })
      return Promise.resolve([])
    })

    renderRisk('/risk')
    const cashTab = await screen.findByRole('tab', { name: '现金管理' })
    fireEvent.click(cashTab)
    expect(screen.getByTestId('location-search').textContent).toBe('?tab=cash')

    // Make an unsaved cash sweep edit on the cash tab
    const checkbox = await screen.findByRole('checkbox')
    fireEvent.click(checkbox)
    expect(checkbox).toBeChecked()

    // Switch back to limits tab and edit + save only global risk limits
    fireEvent.click(screen.getByRole('tab', { name: '全局风控' }))
    expect(screen.getByTestId('location-search').textContent).toBe('?tab=limits')
    const maxSymbolInput = screen.getByLabelText('单只股票最大仓位 %')
    fireEvent.change(maxSymbolInput, { target: { value: '15' } })
    fireEvent.click(screen.getByRole('button', { name: '保存风控参数' }))

    await waitFor(() => expect(api).toHaveBeenCalledWith('/api/risk-settings', expect.objectContaining({ method: 'PUT' })))
    const putCall = api.mock.calls.find(([path, init]) => path === '/api/risk-settings' && init?.method === 'PUT')
    const submitted = JSON.parse(String(putCall?.[1]?.body))
    expect(submitted.max_symbol_pct).toBe(15)
    // Unsaved cash sweep edit must NOT be submitted
    expect(submitted.cash_sweep_enabled).toBe(false)
  })
})
