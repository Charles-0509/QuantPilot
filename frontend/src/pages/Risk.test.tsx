import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Risk from './Risk'
import { ToastProvider } from '../components/Toast'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({
  api,
  formatTime: (value?: string | null) => value || '—',
  money: (value: unknown) => `$${value}`,
  number: (value: unknown) => String(value ?? 0),
}))

const baseRisk = {
  max_symbol_pct: 20,
  max_total_exposure_pct: 80,
  max_positions: 8,
  max_daily_loss_pct: 3,
  max_intraday_drawdown_pct: 5,
  stale_data_seconds: 120,
  cash_sweep_enabled: false,
  cash_sweep_symbol: 'SGOV',
  cash_sweep_paused_until: null,
  cash_sweep_cooldown_minutes: 30,
  cash_sweep_min_trade_usd: 500,
  cash_sweep_buffer_pct: 2,
}

describe('Risk dirty-state protection and save feedback', () => {
  beforeEach(() => {
    api.mockReset()
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('preserves unsaved edits across background refetches and shows pending label + toast on save', async () => {
    let serverMaxSymbol = 20
    let resolveSave: ((value: unknown) => void) | undefined

    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/engine') {
        return Promise.resolve({ status: 'running', broker: 'alpaca', paper: true, control_context: 'ctx-1' })
      }
      if (path === '/api/portfolio') {
        return Promise.resolve({ equity: 100000, cash: 50000, positions: [], open_orders: [] })
      }
      if (path === '/api/risk-settings' && !init) {
        return Promise.resolve({ ...baseRisk, max_symbol_pct: serverMaxSymbol })
      }
      if (path === '/api/risk-settings' && init?.method === 'PUT') {
        const body = JSON.parse(String(init.body))
        serverMaxSymbol = body.max_symbol_pct
        return new Promise((resolve) => {
          resolveSave = resolve
        })
      }
      if (path === '/api/cash-sweep/status') {
        return Promise.resolve({ state: 'disabled', reason: '未启用', recent_orders: [] })
      }
      if (path.startsWith('/api/risk-actions')) {
        return Promise.resolve([])
      }
      return Promise.resolve({})
    })

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <ToastProvider>
        <MemoryRouter>
          <QueryClientProvider client={client}>
            <Risk />
          </QueryClientProvider>
        </MemoryRouter>
      </ToastProvider>,
    )

    const input = await screen.findByLabelText('单只股票最大仓位 %')
    expect(input).toHaveValue(20)

    // User edits the field
    fireEvent.change(input, { target: { value: '35' } })
    expect(input).toHaveValue(35)

    // Background refetch returns different server data -> unsaved user value must remain intact
    serverMaxSymbol = 25
    await client.refetchQueries({ queryKey: ['risk-settings'] })
    expect(screen.getByLabelText('单只股票最大仓位 %')).toHaveValue(35)

    // Click save -> pending label appears
    fireEvent.click(screen.getByRole('button', { name: '保存风控与现金管理' }))
    expect(await screen.findByRole('button', { name: '正在保存...' })).toBeDisabled()

    // Complete save -> success toast appears
    resolveSave?.({ ...baseRisk, max_symbol_pct: 35 })
    await waitFor(() => {
      expect(screen.getByText('风控与现金管理设置已保存')).toBeInTheDocument()
    })
  })
})
