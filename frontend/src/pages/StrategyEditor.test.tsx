import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import StrategyEditor from './StrategyEditor'
import { ToastProvider } from '../components/Toast'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({ api }))

const existingStrategy = {
  id: 'strat-42',
  name: '原有策略',
  description: '说明',
  template_key: null,
  is_template: false,
  enabled: false,
  version: 2,
  created_at: '2026-07-10T00:00:00Z',
  updated_at: '2026-07-10T00:00:00Z',
  definition: {
    version: 1,
    name: '原有策略',
    description: '说明',
    symbols: ['SPY'],
    timeframe: '15Min',
    warmup_bars: 220,
    schedule: { session: 'regular', weekdays: [0, 1, 2, 3, 4] },
    entry: { type: 'group', op: 'AND', negate: false, children: [] },
    exit: { type: 'group', op: 'AND', negate: false, children: [] },
    position: { mode: 'percent_equity', value: 10, allow_pyramiding: false, max_additions: 1 },
    order: { type: 'market', limit_offset_bps: 10, time_in_force: 'day', stop_loss: null, take_profit: null, trailing_stop: null },
    risk: { max_symbol_pct: 10, max_positions: 8, cooldown_bars: 2 },
  },
}

describe('StrategyEditor save confirmation and cache invalidation', () => {
  beforeEach(() => {
    api.mockReset()
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('shows pending label, invalidates [strategy, id], and displays save confirmation toast', async () => {
    let resolveSave: ((value: unknown) => void) | undefined
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/strategies/strat-42' && !init) return Promise.resolve(existingStrategy)
      if (path === '/api/strategies/strat-42' && init?.method === 'PUT') {
        return new Promise((resolve) => {
          resolveSave = resolve
        })
      }
      if (path === '/api/ai/status') return Promise.resolve({ configured: false })
      return Promise.resolve({})
    })

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const invalidateSpy = vi.spyOn(client, 'invalidateQueries')

    render(
      <ToastProvider>
        <QueryClientProvider client={client}>
          <MemoryRouter initialEntries={['/strategies/strat-42']}>
            <Routes>
              <Route path="/strategies/:id" element={<StrategyEditor />} />
            </Routes>
          </MemoryRouter>
        </QueryClientProvider>
      </ToastProvider>,
    )

    expect(await screen.findByRole('heading', { name: '策略规则编辑器' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '保存新版本' }))
    expect(await screen.findByRole('button', { name: '正在保存...' })).toBeDisabled()

    resolveSave?.({ ...existingStrategy, version: 3 })

    await waitFor(() => {
      expect(screen.getByText('策略新版本已保存')).toBeInTheDocument()
    })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['strategies'] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['strategy', 'strat-42'] })
  })
})
