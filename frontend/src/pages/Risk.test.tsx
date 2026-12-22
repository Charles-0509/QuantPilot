import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Risk from './Risk'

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

function renderRisk() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={client}><Risk /></QueryClientProvider>)
}

describe('Risk page semantic callouts, toggle switch, and error display', () => {
  beforeEach(() => {
    api.mockReset()
  })
  afterEach(cleanup)

  it.each([
    ['ready', 'success-callout', '可执行'],
    ['disabled', 'info-callout', '未启用'],
    ['paused', 'warning-callout', '已暂停'],
    ['cooldown', 'warning-callout', '冷却中'],
  ] as const)('renders cash sweep %s state with %s and localized order status', async (state, expectedClass, expectedLabel) => {
    api.mockImplementation((path: string) => {
      if (path === '/api/engine') return Promise.resolve({ status: 'running', broker: 'alpaca', paper: true, control_context: 'ctx-1' })
      if (path === '/api/portfolio') return Promise.resolve({ status: 'ok', source: 'alpaca', paper: true, as_of: '2026-12-21T00:00:00Z', errors: [], checks: [], account: { equity: 100000 } })
      if (path === '/api/risk-settings') return Promise.resolve(baseRisk)
      if (path === '/api/cash-sweep/status') return Promise.resolve({
        state,
        reason: '状态说明',
        until: null,
        last_rotation_at: null,
        min_trade_usd: 1000,
        recent_orders: [{ reference: 'ref-1', created_at: '2026-12-21T00:00:00Z', symbol: 'SGOV', side: 'buy', qty: 10, filled_qty: 10, status: 'filled', reason: null }],
      })
      return Promise.resolve([])
    })

    renderRisk()

    const toggle = await screen.findByRole('switch', { name: '启用自动现金管理' })
    expect(toggle).toHaveAttribute('aria-checked', 'true')

    const statusLabel = await screen.findByText(`当前执行状态：${expectedLabel}`)
    expect(statusLabel.closest('div')).toHaveClass(expectedClass)

    const explanatory = screen.getByText(/冷却结束后，系统按可用现金和风控上限计算买入量/)
    expect(explanatory).toHaveClass('info-callout')

    expect(screen.getByText(/SGOV 买入 10 \/ 10 股 · 已成交/)).toBeInTheDocument()
  })

  it('displays clean error messages without raw Error: prefix on save failure', async () => {
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/risk-settings' && init?.method === 'PUT') return Promise.reject(new Error('风控参数超出允许范围'))
      if (path === '/api/risk-settings') return Promise.resolve(baseRisk)
      if (path === '/api/engine') return Promise.resolve({ status: 'paused', broker: 'alpaca', paper: true, control_context: 'ctx-1' })
      if (path === '/api/portfolio') return Promise.resolve({ status: 'ok', source: 'alpaca', paper: true, as_of: '2026-12-21T00:00:00Z', errors: [], checks: [], account: { equity: 100000 } })
      if (path === '/api/cash-sweep/status') return Promise.resolve({ state: 'disabled', reason: '已关闭', until: null, last_rotation_at: null, min_trade_usd: 1000 })
      return Promise.resolve([])
    })

    renderRisk()
    fireEvent.click(await screen.findByRole('button', { name: '保存风控与现金管理' }))
    await waitFor(() => expect(screen.getByText('风控参数超出允许范围')).toBeInTheDocument())
    expect(screen.queryByText(/^Error:/)).not.toBeInTheDocument()
  })
})
