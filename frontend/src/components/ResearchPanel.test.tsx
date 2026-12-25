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
import ResearchPanel from './ResearchPanel'
import type { RuleDefinition, Strategy } from '../types'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({
  api,
  formatTime: (value?: string | null) => value || '—',
}))

const baseDef: RuleDefinition = {
  version: 1,
  name: '双均线策略',
  description: '',
  symbols: ['SPY'],
  timeframe: '1Day',
  warmup_bars: 50,
  schedule: { session: 'regular', weekdays: [0, 1, 2, 3, 4] },
  entry: { type: 'group', op: 'AND', children: [] },
  exit: { type: 'group', op: 'AND', children: [] },
  position: {
    mode: 'percent_equity',
    value: 20,
    allow_pyramiding: false,
    max_additions: 0,
  },
  order: {
    type: 'market',
    limit_offset_bps: 0,
    time_in_force: 'day',
    stop_loss: null,
    take_profit: null,
    trailing_stop: null,
  },
  risk: { max_symbol_pct: 25, max_positions: 2, cooldown_bars: 1 },
}

const strategies: Strategy[] = [
  {
    id: 'strat-custom',
    name: '自定义趋势',
    description: '',
    template_key: null,
    enabled: false,
    is_template: false,
    version: 1,
    created_at: '2026-07-01T00:00:00Z',
    updated_at: '2026-07-01T00:00:00Z',
    definition: baseDef,
  },
  {
    id: 'strat-tpl',
    name: '内置模板策略',
    description: '',
    template_key: 'ma_cross',
    enabled: false,
    is_template: true,
    version: 1,
    created_at: '2026-07-01T00:00:00Z',
    updated_at: '2026-07-01T00:00:00Z',
    definition: { ...baseDef, name: '内置模板策略', symbols: ['QQQ'] },
  },
]

function makeStudy(idx: number, strategyId: string, status = 'evaluated') {
  return {
    id: `study-${idx}`,
    strategy_id: strategyId,
    strategy_version: 1,
    status,
    train_start: '2024-01-01T00:00:00Z',
    train_end: '2025-01-01T00:00:00Z',
    oos_end: '2026-01-01T00:00:00Z',
    trial_count: idx,
    parameters: {
      symbols: ['SPY'],
      benchmark: 'SPY',
      dataset_sha256: 'abcdef1234567890',
    },
    frozen_definition: {
      ...baseDef,
      risk: { max_symbol_pct: 20, max_positions: 3, cooldown_bars: 2 },
    },
    error: null,
    created_at: '2026-07-01T00:00:00Z',
    updated_at: '2026-07-03T00:00:00Z',
    trials: [],
    report: null,
    stability: null,
  }
}

function renderPanel() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <ResearchPanel
          strategies={strategies}
          selectedStrategyId="strat-custom"
        />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('ResearchPanel pagination and frozen parameter apply', () => {
  afterEach(cleanup)
  beforeEach(() => {
    api.mockReset()
  })

  it('paginates across more than 6 studies and filters by strategy', async () => {
    const list = Array.from({ length: 9 }, (_, i) =>
      makeStudy(i + 1, i < 5 ? 'strat-custom' : 'strat-tpl'),
    )
    api.mockImplementation((path: string) => {
      if (path === '/api/research/studies') return Promise.resolve(list)
      const match = path.match(/^\/api\/research\/studies\/(study-\d+)$/)
      if (match) {
        return Promise.resolve(list.find((s) => s.id === match[1]) || list[0])
      }
      return Promise.resolve([])
    })

    renderPanel()
    expect(await screen.findByText('共 9 项研究')).toBeInTheDocument()
    expect(screen.getByText('第 1 / 2 页 · 共 9 项')).toBeInTheDocument()
    expect(screen.queryByText(/8 次试验/)).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '下一页' }))
    expect(await screen.findByText(/8 次试验/)).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('按策略筛选研究'), {
      target: { value: 'strat-tpl' },
    })
    expect(screen.getByText('共 4 项研究')).toBeInTheDocument()
  })

  it('applies frozen parameters to a mutable strategy after confirmation', async () => {
    const study = makeStudy(1, 'strat-custom', 'evaluated')
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/research/studies') return Promise.resolve([study])
      if (path === '/api/research/studies/study-1')
        return Promise.resolve(study)
      if (path === '/api/strategies/strat-custom' && init?.method === 'PUT') {
        return Promise.resolve({
          ...strategies[0],
          definition: study.frozen_definition,
        })
      }
      return Promise.resolve([])
    })

    renderPanel()
    const applyBtn = await screen.findByRole('button', { name: '应用冻结参数' })
    fireEvent.click(applyBtn)
    fireEvent.click(
      await screen.findByRole('button', { name: '确认应用冻结参数' }),
    )

    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/strategies/strat-custom',
        expect.objectContaining({ method: 'PUT' }),
      ),
    )
  })

  it('refuses direct template mutation and clones before applying frozen parameters', async () => {
    const study = makeStudy(1, 'strat-tpl', 'evaluated')
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/research/studies') return Promise.resolve([study])
      if (path === '/api/research/studies/study-1')
        return Promise.resolve(study)
      if (
        path === '/api/strategies/strat-tpl/clone' &&
        init?.method === 'POST'
      ) {
        return Promise.resolve({
          ...strategies[1],
          id: 'cloned-tpl-1',
          name: '内置模板策略 (副本)',
          is_template: false,
        })
      }
      if (path === '/api/strategies/cloned-tpl-1' && init?.method === 'PUT') {
        return Promise.resolve({
          ...strategies[1],
          id: 'cloned-tpl-1',
          is_template: false,
          definition: study.frozen_definition,
        })
      }
      return Promise.resolve([])
    })

    renderPanel()
    const applyBtn = await screen.findByRole('button', {
      name: '复制模板并应用冻结参数',
    })
    fireEvent.click(applyBtn)
    fireEvent.click(
      await screen.findByRole('button', { name: '复制模板并应用参数' }),
    )

    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/strategies/strat-tpl/clone',
        expect.objectContaining({ method: 'POST' }),
      ),
    )
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/strategies/cloned-tpl-1',
        expect.objectContaining({ method: 'PUT' }),
      ),
    )
    expect(
      api.mock.calls.some(
        ([path, init]) =>
          path === '/api/strategies/strat-tpl' &&
          (init as RequestInit | undefined)?.method === 'PUT',
      ),
    ).toBe(false)
  })
})
