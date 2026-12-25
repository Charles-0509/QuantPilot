import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Strategy } from '../types'
import StrategyEditor from './StrategyEditor'
import { parseSymbols } from '../symbols'
import { ToastProvider } from '../components/Toast'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({
  api,
}))

const templateStrategy: Strategy = {
  id: 'tpl-1',
  name: '双均线内置模板',
  description: '内置只读模板',
  template_key: 'sma_cross',
  is_template: true,
  enabled: false,
  version: 1,
  created_at: '2026-07-10T00:00:00Z',
  updated_at: '2026-07-10T00:00:00Z',
  definition: {
    version: 1,
    name: '双均线内置模板',
    description: '内置只读模板',
    symbols: ['SPY', 'QQQ'],
    timeframe: '15Min',
    warmup_bars: 220,
    schedule: { session: 'regular', weekdays: [0, 1, 2, 3, 4] },
    entry: {
      type: 'group',
      op: 'AND',
      negate: false,
      children: [
        {
          type: 'condition',
          left: { kind: 'price', field: 'close', offset: 0 },
          operator: 'crosses_above',
          right: {
            kind: 'indicator',
            indicator: 'SMA',
            field: 'value',
            params: { period: 20 },
            offset: 0,
          },
          label: '收盘价 上穿 SMA(20)',
        },
      ],
    },
    exit: {
      type: 'group',
      op: 'AND',
      negate: false,
      children: [
        {
          type: 'condition',
          left: { kind: 'price', field: 'close', offset: 0 },
          operator: 'crosses_below',
          right: {
            kind: 'indicator',
            indicator: 'SMA',
            field: 'value',
            params: { period: 20 },
            offset: 0,
          },
          label: '收盘价 下穿 SMA(20)',
        },
      ],
    },
    position: {
      mode: 'percent_equity',
      value: 10,
      allow_pyramiding: true,
      max_additions: 2,
      allocation: 'score',
      score_lookback: 20,
    },
    order: {
      type: 'limit',
      limit_offset_bps: 10,
      time_in_force: 'day',
      stop_loss: { mode: 'percent', value: 2, atr_period: 14 },
      take_profit: { mode: 'percent', value: 4, atr_period: 14 },
      trailing_stop: null,
    },
    risk: { max_symbol_pct: 10, max_positions: 8, cooldown_bars: 2 },
  },
}

function renderEditor(initialPath = '/strategies/new') {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <ToastProvider>
      <MemoryRouter initialEntries={[initialPath]}>
        <QueryClientProvider client={client}>
          <Routes>
            <Route path="/strategies" element={<div>策略库列表页</div>} />
            <Route path="/strategies/new" element={<StrategyEditor />} />
            <Route path="/strategies/:id" element={<StrategyEditor />} />
          </Routes>
        </QueryClientProvider>
      </MemoryRouter>
    </ToastProvider>,
  )
}

describe('StrategyEditor', () => {
  beforeEach(() => {
    api.mockReset()
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/ai/settings') {
        return Promise.resolve({
          configured: false,
          provider: 'openai',
          base_url: '',
          model: '',
          updated_at: null,
        })
      }
      if (path === '/api/strategies/tpl-1') {
        return Promise.resolve(templateStrategy)
      }
      if (path === '/api/strategies/tpl-1/clone' && init?.method === 'POST') {
        return Promise.resolve({
          ...templateStrategy,
          id: 'custom-2',
          is_template: false,
          name: '双均线内置模板 (副本)',
        })
      }
      if (path === '/api/strategies/custom-2') {
        return Promise.resolve({
          ...templateStrategy,
          id: 'custom-2',
          is_template: false,
          name: '双均线内置模板 (副本)',
        })
      }
      if (path === '/api/strategies' && init?.method === 'POST') {
        const body = JSON.parse(String(init.body))
        return Promise.resolve({
          ...templateStrategy,
          id: 'saved-1',
          is_template: false,
          definition: body.definition,
        })
      }
      if (path === '/api/strategies/saved-1') {
        return Promise.resolve({
          ...templateStrategy,
          id: 'saved-1',
          is_template: false,
        })
      }
      return Promise.reject(new Error(`unexpected request ${path}`))
    })
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('normalizes symbols with Chinese commas, whitespace, and deduplication', () => {
    expect(parseSymbols('spy， qqq  AAPL, spy\tMSFT')).toEqual([
      'SPY',
      'QQQ',
      'AAPL',
      'MSFT',
    ])
  })

  it('disables all editor controls on read-only templates and clones via inline banner button', async () => {
    const { container } = renderEditor('/strategies/tpl-1')
    await waitFor(() =>
      expect(screen.getByText(/内置模板保持只读/)).toBeInTheDocument(),
    )

    const editorBody = container.querySelector('.editor-layout')!
    editorBody
      .querySelectorAll('input, textarea, select, button')
      .forEach((el) => {
        expect(el).toBeDisabled()
      })

    const cloneBtn = screen.getByRole('button', { name: /复制并编辑/ })
    expect(cloneBtn).toBeEnabled()
    fireEvent.click(cloneBtn)

    await waitFor(() =>
      expect(api).toHaveBeenCalledWith('/api/strategies/tpl-1/clone', {
        method: 'POST',
      }),
    )
    await waitFor(() =>
      expect(screen.queryByText(/内置模板保持只读/)).not.toBeInTheDocument(),
    )
  })

  it('toggles collapsible JSON drawer from the header and updates dynamic units on mode switch', async () => {
    renderEditor('/strategies/new')
    expect(
      screen.queryByRole('dialog', { name: '规则 JSON 预览' }),
    ).not.toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('股票池'), {
      target: { value: 'aapl， msft  aapl' },
    })
    fireEvent.click(screen.getByRole('button', { name: /查看 JSON/ }))

    const dialog = screen.getByRole('dialog', { name: '规则 JSON 预览' })
    expect(dialog).toBeInTheDocument()
    expect(dialog.textContent).toContain('"AAPL"')
    expect(dialog.textContent).toContain('"MSFT"')

    fireEvent.click(screen.getByRole('button', { name: '关闭' }))
    expect(
      screen.queryByRole('dialog', { name: '规则 JSON 预览' }),
    ).not.toBeInTheDocument()

    expect(screen.getByTestId('position-unit')).toHaveTextContent('%')
    fireEvent.change(screen.getByLabelText('仓位模式'), {
      target: { value: 'fixed_notional' },
    })
    expect(screen.getByTestId('position-unit')).toHaveTextContent('USD')
    fireEvent.change(screen.getByLabelText('仓位模式'), {
      target: { value: 'fixed_qty' },
    })
    expect(screen.getByTestId('position-unit')).toHaveTextContent('股')

    fireEvent.click(screen.getByRole('radio', { name: '买入期权' }))
    expect(screen.getByTestId('position-unit')).toHaveTextContent('张')
  })

  it('guards unsaved changes on back navigation and attaches beforeunload listener when dirty', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false)
    renderEditor('/strategies/new')

    fireEvent.change(screen.getByLabelText('策略名称'), {
      target: { value: '已修改策略' },
    })

    const beforeUnloadEvent = new Event('beforeunload', { cancelable: true })
    window.dispatchEvent(beforeUnloadEvent)
    expect(beforeUnloadEvent.defaultPrevented).toBe(true)

    fireEvent.click(screen.getByRole('button', { name: /返回策略库/ }))
    expect(confirmSpy).toHaveBeenCalledTimes(1)
    expect(screen.queryByText('策略库列表页')).not.toBeInTheDocument()

    confirmSpy.mockReturnValue(true)
    fireEvent.click(screen.getByRole('button', { name: /返回策略库/ }))
    expect(await screen.findByText('策略库列表页')).toBeInTheDocument()
  })
})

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
    position: {
      mode: 'percent_equity',
      value: 10,
      allow_pyramiding: false,
      max_additions: 1,
    },
    order: {
      type: 'market',
      limit_offset_bps: 10,
      time_in_force: 'day',
      stop_loss: null,
      take_profit: null,
      trailing_stop: null,
    },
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
      if (path === '/api/strategies/strat-42' && !init)
        return Promise.resolve(existingStrategy)
      if (path === '/api/strategies/strat-42' && init?.method === 'PUT') {
        return new Promise((resolve) => {
          resolveSave = resolve
        })
      }
      if (path === '/api/ai/status')
        return Promise.resolve({ configured: false })
      return Promise.resolve({})
    })

    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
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

    expect(
      await screen.findByRole('heading', { name: '策略规则编辑器' }),
    ).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '保存新版本' }))
    expect(
      await screen.findByRole('button', { name: '正在保存...' }),
    ).toBeDisabled()

    resolveSave?.({ ...existingStrategy, version: 3 })

    await waitFor(() => {
      expect(screen.getByText('策略新版本已保存')).toBeInTheDocument()
    })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['strategies'] })
    expect(invalidateSpy).toHaveBeenCalledWith({
      queryKey: ['strategy', 'strat-42'],
    })
  })
})

describe('StrategyEditor AI draft staging, undo, and dirty new-strategy context', () => {
  beforeEach(() => {
    api.mockReset()
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('sends dirty edits on /strategies/new, previews diff without mutating form, supports discard, apply, undo, and clears on save', async () => {
    const proposedDefinition = {
      ...existingStrategy.definition,
      name: 'QQQ RSI 反弹策略',
      symbols: ['QQQ'],
      timeframe: '1Day' as const,
      position: {
        mode: 'percent_equity' as const,
        value: 5,
        allow_pyramiding: false,
        max_additions: 1,
      },
      order: {
        type: 'market' as const,
        limit_offset_bps: 10,
        time_in_force: 'day' as const,
        stop_loss: { mode: 'percent' as const, value: 2, atr_period: 14 },
        take_profit: { mode: 'percent' as const, value: 5, atr_period: 14 },
        trailing_stop: null,
      },
    }

    const draftPayloads: Array<Record<string, unknown>> = []
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/ai/settings') {
        return Promise.resolve({
          configured: true,
          provider: 'openai',
          base_url: 'http://llm/v1',
          model: 'gpt',
          updated_at: null,
        })
      }
      if (path === '/api/ai/strategy-draft' && init?.method === 'POST') {
        draftPayloads.push(JSON.parse(String(init.body)))
        return Promise.resolve({
          definition: proposedDefinition,
          explanation: '将标的切换为 QQQ 日线并设置 2% 止损、5% 止盈',
          assumptions: ['使用市价单执行'],
          warnings: ['这是草稿：请先回测，再保存并决定是否启用。'],
        })
      }
      if (path === '/api/strategies' && init?.method === 'POST') {
        const body = JSON.parse(String(init.body))
        return Promise.resolve({
          ...existingStrategy,
          id: 'saved-ai-1',
          definition: body.definition,
        })
      }
      if (path === '/api/strategies/saved-ai-1') {
        return Promise.resolve({
          ...existingStrategy,
          id: 'saved-ai-1',
          definition: proposedDefinition,
        })
      }
      return Promise.reject(new Error(`unexpected request ${path}`))
    })

    renderEditor('/strategies/new')

    const nameInput = screen.getByLabelText('策略名称') as HTMLInputElement
    const symbolsInput = screen.getByLabelText('股票池') as HTMLInputElement
    fireEvent.change(nameInput, { target: { value: '手动命名策略' } })
    fireEvent.change(symbolsInput, { target: { value: 'NVDA, MSFT' } })

    const promptInput = (await screen.findAllByRole('textbox'))[0]
    fireEvent.change(promptInput, {
      target: { value: '改成 QQQ 日线，止损 2%，止盈 5%' },
    })
    fireEvent.click(screen.getByRole('button', { name: /按描述修改策略/ }))

    const preview = await screen.findByTestId('ai-draft-preview')
    expect(preview).toBeInTheDocument()
    expect(preview.textContent).toContain('NVDA, MSFT')
    expect(preview.textContent).toContain('QQQ')
    expect(preview.textContent).toContain('止损 2% / 止盈 5%')

    // Verify unsaved new-strategy edits were forwarded in current_definition.
    expect(draftPayloads).toHaveLength(1)
    expect(
      (
        draftPayloads[0].current_definition as {
          name: string
          symbols: string[]
        }
      ).name,
    ).toBe('手动命名策略')
    expect(
      (
        draftPayloads[0].current_definition as {
          name: string
          symbols: string[]
        }
      ).symbols,
    ).toEqual(['NVDA', 'MSFT'])

    // Form must remain untouched until user confirms apply.
    expect(nameInput.value).toBe('手动命名策略')
    expect(symbolsInput.value).toBe('NVDA, MSFT')

    // Discarding closes preview and keeps form untouched.
    fireEvent.click(screen.getByRole('button', { name: '放弃草稿' }))
    expect(screen.queryByTestId('ai-draft-preview')).not.toBeInTheDocument()
    expect(nameInput.value).toBe('手动命名策略')
    expect(symbolsInput.value).toBe('NVDA, MSFT')

    // Re-generate, apply, and verify one-click undo restores exact prior state.
    fireEvent.click(screen.getByRole('button', { name: /按描述修改策略/ }))
    await screen.findByTestId('ai-draft-preview')
    fireEvent.click(screen.getByRole('button', { name: /应用到编辑器/ }))

    expect(nameInput.value).toBe('QQQ RSI 反弹策略')
    expect(symbolsInput.value).toBe('QQQ')
    const undoBtn = screen.getByRole('button', { name: /撤销应用/ })
    expect(undoBtn).toBeInTheDocument()

    fireEvent.click(undoBtn)
    expect(nameInput.value).toBe('手动命名策略')
    expect(symbolsInput.value).toBe('NVDA, MSFT')
    expect(
      screen.queryByRole('button', { name: /撤销应用/ }),
    ).not.toBeInTheDocument()

    // Apply again and save: undo banner must clear after save.
    fireEvent.click(screen.getByRole('button', { name: /按描述修改策略/ }))
    await screen.findByTestId('ai-draft-preview')
    fireEvent.click(screen.getByRole('button', { name: /应用到编辑器/ }))
    expect(screen.getByRole('button', { name: /撤销应用/ })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '保存新版本' }))
    await waitFor(() => {
      expect(
        screen.queryByRole('button', { name: /撤销应用/ }),
      ).not.toBeInTheDocument()
    })
  })

  it('sends effectiveDefinition with linked query symbol on /strategies/new?symbol=NVDA', async () => {
    const draftPayloads: Array<Record<string, unknown>> = []
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/ai/settings') {
        return Promise.resolve({
          configured: true,
          provider: 'openai',
          base_url: 'http://llm/v1',
          model: 'gpt',
          updated_at: null,
        })
      }
      if (path === '/api/ai/strategy-draft' && init?.method === 'POST') {
        draftPayloads.push(JSON.parse(String(init.body)))
        return Promise.resolve({
          definition: {
            ...existingStrategy.definition,
            symbols: ['NVDA'],
          },
          explanation: '基于 NVDA 生成趋势策略',
          assumptions: [],
          warnings: [
            '没有设置止损，单笔亏损没有上限。',
            '这是草稿：请先回测。',
          ],
        })
      }
      return Promise.reject(new Error(`unexpected request ${path}`))
    })

    const { container } = renderEditor('/strategies/new?symbol=NVDA')
    const promptInput = (await screen.findAllByRole('textbox'))[0]
    fireEvent.change(promptInput, { target: { value: '帮我加个均线入场规则' } })
    fireEvent.click(screen.getByRole('button', { name: /按描述修改策略/ }))

    await screen.findByTestId('ai-draft-preview')
    expect(draftPayloads).toHaveLength(1)
    expect(
      (draftPayloads[0].current_definition as { symbols: string[] }).symbols,
    ).toEqual(['NVDA'])
    // Real risk warning should render a danger callout.
    expect(container.querySelector('.danger-callout')).not.toBeNull()
  })
})
