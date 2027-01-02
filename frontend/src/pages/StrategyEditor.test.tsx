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
  NavLink,
  Outlet,
  RouterProvider,
} from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Strategy } from '../types'
import StrategyEditor from './StrategyEditor'
import { parseSymbols } from '../symbols'
import { ToastProvider } from '../components/Toast'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({
  api,
  ApiError: class ApiError extends Error {
    status: number
    constructor(message: string, status = 500) {
      super(message)
      this.status = status
    }
  },
  formatTime: (value?: string | null) => value || '—',
  money: (value: unknown) => `$${value}`,
  number: (value: unknown) => String(value ?? 0),
}))
vi.mock('../components/EquityChart', () => ({
  default: () => <div data-testid="draft-equity-chart">equity-chart</div>,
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

function TestShellLayout() {
  return (
    <div>
      <nav aria-label="主导航">
        <NavLink to="/dashboard">总览</NavLink>
        <NavLink to="/strategies">策略库</NavLink>
      </nav>
      <Outlet />
    </div>
  )
}

function renderEditor(initialPath = '/strategies/new', history?: string[]) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  const entries = history ?? ['/strategies', initialPath]
  const router = createMemoryRouter(
    [
      {
        element: <TestShellLayout />,
        children: [
          { path: '/dashboard', element: <div>总览页</div> },
          { path: '/strategies', element: <div>策略库列表页</div> },
          { path: '/strategies/new', element: <StrategyEditor /> },
          { path: '/strategies/:id', element: <StrategyEditor /> },
          { path: '/backtests', element: <div>回测实验室页</div> },
          { path: '/trading', element: <div>自动交易页</div> },
        ],
      },
    ],
    { initialEntries: entries, initialIndex: entries.length - 1 },
  )
  const utils = render(
    <ToastProvider>
      <QueryClientProvider client={client}>
        <RouterProvider router={router} />
      </QueryClientProvider>
    </ToastProvider>,
  )
  return { ...utils, router, client }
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
    const jsonTrigger = screen.getByRole('button', { name: /查看 JSON/ })
    jsonTrigger.focus()
    fireEvent.click(jsonTrigger)

    const dialog = screen.getByRole('dialog', { name: '规则 JSON 预览' })
    expect(dialog).toBeInTheDocument()
    expect(dialog.parentElement?.parentElement).toBe(document.body)
    expect(document.body.style.overflow).toBe('hidden')
    expect(dialog.textContent).toContain('"AAPL"')
    expect(dialog.textContent).toContain('"MSFT"')

    const closeBtn = screen.getByRole('button', { name: '关闭' })
    expect(closeBtn).toHaveFocus()
    fireEvent.keyDown(window, { key: 'Tab' })
    expect(closeBtn).toHaveFocus()

    // Escape closes the drawer, unlocks body scroll, and restores focus to trigger
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(
      screen.queryByRole('dialog', { name: '规则 JSON 预览' }),
    ).not.toBeInTheDocument()
    expect(document.body.style.overflow).toBe('')
    expect(jsonTrigger).toHaveFocus()

    // Reopen and close via close button
    fireEvent.click(jsonTrigger)
    expect(
      screen.getByRole('dialog', { name: '规则 JSON 预览' }),
    ).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '关闭' }))
    expect(
      screen.queryByRole('dialog', { name: '规则 JSON 预览' }),
    ).not.toBeInTheDocument()
    expect(jsonTrigger).toHaveFocus()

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

  it('guards unsaved changes with ConfirmDialog on back button, sidebar link, header link, and browser back without calling window.confirm', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm')
    const { router } = renderEditor('/strategies/new')

    fireEvent.change(screen.getByLabelText('策略名称'), {
      target: { value: '已修改策略' },
    })

    expect(screen.getByText('未保存更改')).toBeInTheDocument()

    const beforeUnloadEvent = new Event('beforeunload', { cancelable: true })
    window.dispatchEvent(beforeUnloadEvent)
    expect(beforeUnloadEvent.defaultPrevented).toBe(true)

    // Back button opens ConfirmDialog instead of window.confirm
    fireEvent.click(screen.getByRole('button', { name: /返回策略库/ }))
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    expect(confirmSpy).not.toHaveBeenCalled()
    expect(screen.queryByText('策略库列表页')).not.toBeInTheDocument()

    // Cancel stays on editor
    fireEvent.click(screen.getByRole('button', { name: '继续编辑' }))
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    )

    // Sidebar NavLink also opens ConfirmDialog
    fireEvent.click(screen.getByRole('link', { name: '总览' }))
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    fireEvent.keyDown(document, { key: 'Escape' })
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    )

    // Browser back also opens ConfirmDialog
    await act(async () => {
      await router.navigate(-1)
    })
    expect(await screen.findByRole('dialog')).toBeInTheDocument()

    // Confirming discard proceeds to strategies list
    fireEvent.click(screen.getByRole('button', { name: '放弃更改' }))
    expect(await screen.findByText('策略库列表页')).toBeInTheDocument()
    expect(confirmSpy).not.toHaveBeenCalled()
  })

  it('opens StrategyActivationDialog on dirty enable without triggering false RemoteUpdateBanner, and redirects after save without prompting', async () => {
    let serverStrategy: Strategy = {
      ...(existingStrategy as Strategy),
      enabled: false,
      updated_at: '2026-07-10T00:00:00Z',
    }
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
      if (path === '/api/strategies/strat-42' && !init) {
        return Promise.resolve({ ...serverStrategy })
      }
      if (
        path === '/api/strategies/strat-42/enable' &&
        init?.method === 'POST'
      ) {
        serverStrategy = {
          ...serverStrategy,
          enabled: true,
          updated_at: '2026-07-10T00:05:00Z',
        }
        return Promise.resolve({ ...serverStrategy })
      }
      if (path === '/api/strategies/strat-42' && init?.method === 'PUT') {
        const body = JSON.parse(String(init.body))
        serverStrategy = {
          ...serverStrategy,
          version: serverStrategy.version + 1,
          updated_at: '2026-07-10T00:10:00Z',
          definition: body.definition,
        }
        return Promise.resolve({ ...serverStrategy })
      }
      return Promise.reject(new Error(`unexpected request ${path}`))
    })

    renderEditor('/strategies/strat-42')
    const nameInput = await screen.findByLabelText('策略名称')
    expect(nameInput).toHaveValue('原有策略')

    // Edit strategy name so form becomes dirty
    fireEvent.change(nameInput, { target: { value: '未保存的新规则名称' } })
    expect(screen.getByText('未保存更改')).toBeInTheDocument()

    // Click enable while dirty -> opens StrategyActivationDialog instead of enabling stale version silently
    fireEvent.click(screen.getByRole('button', { name: /^启用$/ }))
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    expect(screen.getByText(/存在未保存的编辑器修改/)).toBeInTheDocument()

    // Choose enabling last saved version -> preserves local draft and triggers NO false RemoteUpdateBanner
    fireEvent.click(
      screen.getByRole('button', { name: /直接启用上次已保存版本/ }),
    )
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith('/api/strategies/strat-42/enable', {
        method: 'POST',
      }),
    )
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    )
    expect(
      screen.queryByText(/服务器数据已更新，当前保留未保存草稿/),
    ).not.toBeInTheDocument()
    expect(screen.getByLabelText('策略名称')).toHaveValue('未保存的新规则名称')

    // Header links (/backtests and /trading) are guarded by ConfirmDialog while dirty
    fireEvent.click(screen.getByRole('link', { name: /去回测/ }))
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '继续编辑' }))
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    )

    // Save & backtest redirects cleanly without triggering ConfirmDialog
    fireEvent.click(screen.getByRole('button', { name: /保存并回测/ }))
    expect(await screen.findByText('回测实验室页')).toBeInTheDocument()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('renders symbol presets as .symbol-presets pills and trading session as read-only metadata', () => {
    const { container } = renderEditor('/strategies/new')

    const presetsWrap = container.querySelector('.symbol-presets')
    expect(presetsWrap).not.toBeNull()
    const presetButtons = presetsWrap!.querySelectorAll('button')
    expect(presetButtons.length).toBeGreaterThanOrEqual(5)
    presetButtons.forEach((btn) => {
      expect(btn).not.toHaveClass('badge-neutral')
    })

    const qqqBtn = screen.getByRole('button', { name: '+纳指ETF (QQQ)' })
    fireEvent.click(qqqBtn)
    expect(screen.getByLabelText('股票池')).toHaveValue('QQQ')
    expect(qqqBtn).toHaveClass('active')

    const readonlySession = container.querySelector('.readonly-field')
    expect(readonlySession).not.toBeNull()
    expect(readonlySession).toHaveTextContent('美股常规交易时段')
    expect(
      container.querySelector('input[value="美股常规交易时段"]'),
    ).toBeNull()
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

    const router = createMemoryRouter(
      [{ path: '/strategies/:id', element: <StrategyEditor /> }],
      { initialEntries: ['/strategies/strat-42'] },
    )

    render(
      <ToastProvider>
        <QueryClientProvider client={client}>
          <RouterProvider router={router} />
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

describe('StrategyEditor version history drawer and restore', () => {
  beforeEach(() => {
    api.mockReset()
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('hides version history button on /strategies/new and opens drawer with structured diff and restore on /strategies/:id', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/ai/settings')
        return Promise.resolve({ configured: false })
      return Promise.resolve({})
    })
    renderEditor('/strategies/new')
    expect(
      screen.queryByRole('button', { name: /版本历史/ }),
    ).not.toBeInTheDocument()
    cleanup()

    const baseStrategy = existingStrategy as Strategy
    let current: Strategy = {
      ...baseStrategy,
      version: 3,
      definition: {
        ...baseStrategy.definition,
        name: '当前 v3 策略',
        symbols: ['SPY', 'QQQ'],
        timeframe: '15Min',
      },
    }
    const v2Def = {
      ...baseStrategy.definition,
      name: '历史 v2 策略',
      symbols: ['SPY'],
      timeframe: '1Day' as const,
      risk: { max_symbol_pct: 15, max_positions: 5, cooldown_bars: 4 },
    }
    const versions = [
      {
        id: 30,
        strategy_id: 'strat-42',
        version: 3,
        definition: current.definition,
        created_at: '2026-07-12T00:00:00Z',
      },
      {
        id: 20,
        strategy_id: 'strat-42',
        version: 2,
        definition: v2Def,
        created_at: '2026-07-11T00:00:00Z',
      },
    ]

    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/ai/settings')
        return Promise.resolve({ configured: false })
      if (path === '/api/strategies/strat-42' && !init)
        return Promise.resolve({ ...current })
      if (path === '/api/strategies/strat-42/versions')
        return Promise.resolve(versions)
      if (
        path === '/api/strategies/strat-42/restore/2' &&
        init?.method === 'POST'
      ) {
        current = {
          ...current,
          version: 4,
          name: v2Def.name,
          definition: v2Def,
        }
        return Promise.resolve({ ...current })
      }
      return Promise.reject(new Error(`unexpected ${path}`))
    })

    renderEditor('/strategies/strat-42?history=1&version=2')

    // Auto-opens drawer via deep-link and preselects v2
    const dialog = await screen.findByRole('dialog', { name: /版本历史/ })
    expect(dialog).toBeInTheDocument()
    expect(await screen.findByText('v2 与当前 v3 的差异')).toBeInTheDocument()
    expect(dialog.textContent).toContain('策略身份与市场')
    expect(dialog.textContent).toContain('策略级风控')
    expect(dialog.textContent).toContain('历史 v2 策略')

    // Toggle raw JSON view and back
    fireEvent.click(screen.getByRole('button', { name: /原始 JSON/ }))
    expect(screen.getByText(/"timeframe": "1Day"/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /结构化对比/ }))

    // Restore v2 -> creates v4, updates editor form and shows toast
    fireEvent.click(screen.getByRole('button', { name: /恢复此版本/ }))
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith('/api/strategies/strat-42/restore/2', {
        method: 'POST',
      }),
    )
    expect(
      await screen.findByText('已恢复历史版本 v2，当前为 v4'),
    ).toBeInTheDocument()
    expect(screen.getByLabelText('策略名称')).toHaveValue('历史 v2 策略')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('displays inline HTTP 409 error in version drawer without closing when strategy is locked', async () => {
    const v1Def = {
      ...existingStrategy.definition,
      name: '初始 v1 策略',
    }
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/ai/settings')
        return Promise.resolve({ configured: false })
      if (path === '/api/strategies/strat-42' && !init)
        return Promise.resolve({ ...existingStrategy, version: 2 })
      if (path === '/api/strategies/strat-42/versions')
        return Promise.resolve([
          {
            id: 2,
            strategy_id: 'strat-42',
            version: 2,
            definition: existingStrategy.definition,
            created_at: '2026-07-12T00:00:00Z',
          },
          {
            id: 1,
            strategy_id: 'strat-42',
            version: 1,
            definition: v1Def,
            created_at: '2026-07-10T00:00:00Z',
          },
        ])
      if (
        path === '/api/strategies/strat-42/restore/1' &&
        init?.method === 'POST'
      ) {
        return Promise.reject(
          new Error('策略存在未平仓位或开放订单，暂不可修改规则'),
        )
      }
      return Promise.reject(new Error(`unexpected ${path}`))
    })

    renderEditor('/strategies/strat-42')
    fireEvent.click(await screen.findByRole('button', { name: /版本历史/ }))
    expect(
      await screen.findByRole('dialog', { name: /版本历史/ }),
    ).toBeInTheDocument()
    fireEvent.click(await screen.findByRole('button', { name: /恢复此版本/ }))

    expect(
      await screen.findByText('策略存在未平仓位或开放订单，暂不可修改规则'),
    ).toBeInTheDocument()
    expect(screen.getByRole('dialog', { name: /版本历史/ })).toBeInTheDocument()
  })
})

describe('StrategyEditor ephemeral draft backtest preview panel', () => {
  beforeEach(() => {
    api.mockReset()
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('runs draft backtest on unsaved strategy, displays 4 KPIs and equity curve, and marks stale on rule edit', async () => {
    const draftPayloads: Array<Record<string, unknown>> = []
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/connection') {
        return Promise.resolve({
          broker: 'alpaca',
          configured: true,
          connected: true,
          paper: true,
          state: 'connected',
        })
      }
      if (path === '/api/ai/settings') {
        return Promise.resolve({ configured: false })
      }
      if (path === '/api/backtests/draft' && init?.method === 'POST') {
        draftPayloads.push(JSON.parse(String(init.body)))
        return Promise.resolve({
          id: 'draft-1',
          status: 'queued',
          parameters: { benchmark: 'SPY' },
          metrics: {},
          equity_curve: [],
          benchmark_curve: [],
          trade_count: 0,
          warnings: [],
          error: null,
          created_at: '2026-07-15T00:00:00Z',
          completed_at: null,
        })
      }
      if (path === '/api/backtests/draft/draft-1') {
        return Promise.resolve({
          id: 'draft-1',
          status: 'completed',
          parameters: { benchmark: 'SPY' },
          metrics: {
            total_return_pct: 12.34,
            max_drawdown_pct: -4.56,
            sharpe: 1.85,
            win_rate_pct: 62.5,
          },
          equity_curve: [{ timestamp: '2026-07-01T00:00:00Z', equity: 100000 }],
          benchmark_curve: [
            { timestamp: '2026-07-01T00:00:00Z', equity: 100000 },
          ],
          trade_count: 8,
          warnings: [],
          error: null,
          created_at: '2026-07-15T00:00:00Z',
          completed_at: '2026-07-15T00:00:05Z',
        })
      }
      return Promise.resolve({})
    })

    renderEditor('/strategies/new')

    // Click header 回测草稿 button on unsaved new strategy
    const runButtons = screen.getAllByRole('button', { name: /回测草稿/ })
    fireEvent.click(runButtons[0])

    await waitFor(() => expect(draftPayloads).toHaveLength(1))
    expect(await screen.findByText('+12.34%')).toBeInTheDocument()
    expect(screen.getByText('-4.56%')).toBeInTheDocument()
    expect(screen.getByText('1.85')).toBeInTheDocument()
    expect(screen.getByText('62.5%')).toBeInTheDocument()
    expect(screen.getByText('成交 8 笔')).toBeInTheDocument()
    expect(screen.getByTestId('draft-equity-chart')).toBeInTheDocument()

    // Editing any rule field marks the draft preview stale
    fireEvent.change(screen.getByLabelText('策略名称'), {
      target: { value: '编辑后的草稿' },
    })
    expect(await screen.findByTestId('draft-backtest-stale')).toHaveTextContent(
      '规则已修改，当前预览结果已过期',
    )

    // Switch sidebar tab to 规则 JSON
    fireEvent.click(screen.getByRole('tab', { name: /规则 JSON/ }))
    expect(screen.getByTestId('draft-preview-panel').textContent).toContain(
      '"name": "编辑后的草稿"',
    )
  })

  it('disables draft backtest when broker is unconfigured and supports AI 应用并回测', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/connection') {
        return Promise.resolve({
          broker: 'alpaca',
          configured: false,
          connected: false,
          paper: true,
          state: 'unconfigured',
        })
      }
      if (path === '/api/ai/settings') {
        return Promise.resolve({ configured: false })
      }
      return Promise.resolve({})
    })

    renderEditor('/strategies/new')
    expect(
      await screen.findByText(/尚未配置券商行情连接，暂时无法运行草稿回测/),
    ).toBeInTheDocument()
    screen
      .getAllByRole('button', { name: /回测草稿/ })
      .forEach((btn) => expect(btn).toBeDisabled())

    cleanup()

    const draftPayloads: Array<Record<string, unknown>> = []
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/connection') {
        return Promise.resolve({
          broker: 'alpaca',
          configured: true,
          connected: true,
          paper: true,
          state: 'connected',
        })
      }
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
        return Promise.resolve({
          definition: {
            ...(existingStrategy as Strategy).definition,
            name: 'AI 生成突破策略',
            symbols: ['QQQ'],
          },
          explanation: 'AI 生成说明',
          assumptions: [],
          warnings: [],
        })
      }
      if (path === '/api/backtests/draft' && init?.method === 'POST') {
        draftPayloads.push(JSON.parse(String(init.body)))
        return Promise.resolve({
          id: 'draft-ai',
          status: 'completed',
          parameters: { benchmark: 'SPY' },
          metrics: {
            total_return_pct: 8.5,
            max_drawdown_pct: -2.1,
            sharpe: 1.4,
            win_rate_pct: 55,
          },
          equity_curve: [],
          benchmark_curve: [],
          trade_count: 3,
          warnings: [],
          error: null,
          created_at: '2026-07-15T00:00:00Z',
          completed_at: '2026-07-15T00:00:02Z',
        })
      }
      if (path === '/api/backtests/draft/draft-ai') {
        return Promise.resolve({
          id: 'draft-ai',
          status: 'completed',
          parameters: { benchmark: 'SPY' },
          metrics: {
            total_return_pct: 8.5,
            max_drawdown_pct: -2.1,
            sharpe: 1.4,
            win_rate_pct: 55,
          },
          equity_curve: [],
          benchmark_curve: [],
          trade_count: 3,
          warnings: [],
          error: null,
          created_at: '2026-07-15T00:00:00Z',
          completed_at: '2026-07-15T00:00:02Z',
        })
      }
      return Promise.resolve({})
    })

    renderEditor('/strategies/new')
    const promptInput = (await screen.findAllByRole('textbox'))[0]
    fireEvent.change(promptInput, {
      target: { value: '帮我写一个 QQQ 均线策略' },
    })
    fireEvent.click(screen.getByRole('button', { name: /生成策略草稿/ }))
    await screen.findByTestId('ai-draft-preview')

    fireEvent.click(screen.getByRole('button', { name: /应用并回测/ }))
    await waitFor(() => expect(draftPayloads).toHaveLength(1))
    expect(screen.getByLabelText('策略名称')).toHaveValue('AI 生成突破策略')
    expect((draftPayloads[0].definition as { name: string }).name).toBe(
      'AI 生成突破策略',
    )
  })
})
