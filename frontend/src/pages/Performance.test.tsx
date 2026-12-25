import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import Performance from './Performance'
import StrategyAssistant from '../components/StrategyAssistant'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({
  api,
  formatTime: (value: string) => value || '—',
  money: (value: unknown) => `US$${Number(value).toFixed(2)}`,
}))
vi.mock('../components/EquityChart', () => ({
  default: () => <div>curve</div>,
}))
afterEach(() => {
  cleanup()
  api.mockReset()
})

function show(node: React.ReactNode, url = '/performance') {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <MemoryRouter initialEntries={[url]}>
      <QueryClientProvider client={client}>{node}</QueryClientProvider>
    </MemoryRouter>,
  )
}

const baseSummary = {
  enabled: true,
  symbols: ['SPY'],
  unrealized_pnl: 0,
  wins: 0,
  losses: 0,
  profit_factor: null,
  max_drawdown: 0,
  open_lot_count: 0,
}

const baseDetail = {
  ...baseSummary,
  avg_win: null,
  avg_loss: null,
  avg_holding_minutes: 30,
  open_lots: [],
  ownership_cleared_qty: 0,
  unmatched_sell_qty: 0,
  first_trade_at: null,
}

describe('strategy performance', () => {
  it('ranks strategies and explains where the selected one lost money', async () => {
    const summaryA = {
      ...baseSummary,
      strategy_id: 'a',
      name: 'SPCX 突破',
      realized_pnl: 54.6,
      total_pnl: 54.6,
      trades: 5,
      win_rate: 40,
    }
    const summaryB = {
      ...baseSummary,
      strategy_id: 'b',
      name: 'Donchian',
      realized_pnl: -312.9,
      total_pnl: -312.9,
      trades: 27,
      win_rate: 25.9,
    }
    const detailA = {
      ...baseDetail,
      ...summaryA,
      exit_breakdown: {},
      trade_list: [],
      total_trades: 0,
      page: 1,
      page_size: 25,
      total_pages: 1,
      diagnosis: ['样本太少'],
    }
    const detailB = {
      ...baseDetail,
      ...summaryB,
      exit_breakdown: { 止损: { count: 12, pnl: -381.7 } },
      diagnosis: ['亏损主要来自“止损”：12 笔'],
      total_trades: 1,
      page: 1,
      page_size: 25,
      total_pages: 1,
      trade_list: [
        {
          symbol: 'SPY',
          qty: 20,
          entry_time: 't1',
          entry_price: 760,
          entry_reason: '突破20日高点',
          exit_time: 't2',
          exit_price: 745,
          exit_kind: 'stop_loss',
          exit_label: '止损',
          exit_reason: '',
          pnl: -300,
          pnl_pct: -1.97,
          holding_minutes: 45,
          exit_order_id: 'x',
        },
      ],
    }
    api.mockImplementation((path: string) => {
      if (path === '/api/performance/strategies')
        return Promise.resolve({
          as_of: 'now',
          prices_status: 'ok',
          strategies: [summaryA, summaryB],
        })
      if (path.startsWith('/api/performance/strategies/a'))
        return Promise.resolve(detailA)
      if (path.startsWith('/api/performance/strategies/b'))
        return Promise.resolve(detailB)
      return Promise.reject(new Error(`Unexpected path: ${path}`))
    })
    show(<Performance />)
    expect(await screen.findByText('策略排行榜')).toBeInTheDocument()
    expect(await screen.findByText(/样本太少/)).toBeInTheDocument()
    fireEvent.click(screen.getByText('Donchian'))
    expect(await screen.findByText(/亏损主要来自“止损”/)).toBeInTheDocument()
    expect(screen.getByText('突破20日高点')).toBeInTheDocument()
    expect(screen.getByText('合计 US$-258.30')).toBeInTheDocument()
  })

  it('paginates trades and resets to page 1 when switching strategies', async () => {
    const summaryA = {
      ...baseSummary,
      strategy_id: 'a',
      name: '策略一',
      realized_pnl: 100,
      total_pnl: 100,
      trades: 30,
      win_rate: 60,
    }
    const summaryB = {
      ...baseSummary,
      strategy_id: 'b',
      name: '策略二',
      realized_pnl: 20,
      total_pnl: 20,
      trades: 2,
      win_rate: 50,
    }
    const makeTrade = (id: string, reason: string) => ({
      symbol: 'SPY',
      qty: 1,
      entry_time: `in-${id}`,
      entry_price: 100,
      entry_reason: reason,
      exit_time: `out-${id}`,
      exit_price: 105,
      exit_kind: 'strategy_exit',
      exit_label: '策略离场信号',
      exit_reason: '',
      pnl: 5,
      pnl_pct: 5,
      holding_minutes: 30,
      exit_order_id: id,
    })
    api.mockImplementation((path: string) => {
      if (path === '/api/performance/strategies')
        return Promise.resolve({
          as_of: 'now',
          prices_status: 'ok',
          strategies: [summaryA, summaryB],
        })
      if (path === '/api/performance/strategies/a?page=1&page_size=25') {
        return Promise.resolve({
          ...baseDetail,
          ...summaryA,
          exit_breakdown: {},
          diagnosis: ['正常'],
          total_trades: 30,
          page: 1,
          page_size: 25,
          total_pages: 2,
          trade_list: [makeTrade('p1', '第一页入场')],
        })
      }
      if (path === '/api/performance/strategies/a?page=2&page_size=25') {
        return Promise.resolve({
          ...baseDetail,
          ...summaryA,
          exit_breakdown: {},
          diagnosis: ['正常'],
          total_trades: 30,
          page: 2,
          page_size: 25,
          total_pages: 2,
          trade_list: [makeTrade('p2', '第二页入场')],
        })
      }
      if (path === '/api/performance/strategies/b?page=1&page_size=25') {
        return Promise.resolve({
          ...baseDetail,
          ...summaryB,
          exit_breakdown: {},
          diagnosis: ['策略二正常'],
          total_trades: 2,
          page: 1,
          page_size: 25,
          total_pages: 1,
          trade_list: [makeTrade('b1', '策略二入场')],
        })
      }
      return Promise.reject(new Error(`Unexpected path: ${path}`))
    })

    show(<Performance />)
    expect(await screen.findByText('第一页入场')).toBeInTheDocument()
    expect(screen.getByText('第 1 / 2 页（共 30 笔）')).toBeInTheDocument()
    expect(screen.getByText('上一页')).toBeDisabled()

    fireEvent.click(screen.getByText('下一页'))
    expect(await screen.findByText('第二页入场')).toBeInTheDocument()
    expect(screen.getByText('第 2 / 2 页（共 30 笔）')).toBeInTheDocument()
    expect(screen.getByText('下一页')).toBeDisabled()

    fireEvent.click(screen.getByText('策略二'))
    expect(await screen.findByText('策略二入场')).toBeInTheDocument()
    expect(screen.queryByText('下一页')).not.toBeInTheDocument()
    expect(
      api.mock.calls.some(
        ([path]) =>
          path === '/api/performance/strategies/b?page=2&page_size=25',
      ),
    ).toBe(false)
  })

  it('pre-selects the strategy specified by ?strategy= query param', async () => {
    const summaryA = {
      ...baseSummary,
      strategy_id: 'a',
      name: 'SPCX 突破',
      realized_pnl: 54.6,
      total_pnl: 54.6,
      trades: 5,
      win_rate: 40,
    }
    const summaryB = {
      ...baseSummary,
      strategy_id: 'b',
      name: 'Donchian',
      realized_pnl: -312.9,
      total_pnl: -312.9,
      trades: 27,
      win_rate: 25.9,
    }
    api.mockImplementation((path: string) => {
      if (path === '/api/performance/strategies')
        return Promise.resolve({
          as_of: 'now',
          prices_status: 'ok',
          strategies: [summaryA, summaryB],
        })
      if (path === '/api/performance/strategies/b?page=1&page_size=25') {
        return Promise.resolve({
          ...baseDetail,
          ...summaryB,
          exit_breakdown: { 止损: { count: 12, pnl: -381.7 } },
          diagnosis: ['亏损主要来自“止损”：12 笔'],
          trade_list: [],
        })
      }
      return Promise.resolve({
        ...baseDetail,
        ...summaryA,
        exit_breakdown: {},
        diagnosis: ['样本太少'],
        trade_list: [],
      })
    })
    show(<Performance />, '/performance?strategy=b')
    expect(await screen.findByText(/亏损主要来自“止损”/)).toBeInTheDocument()
  })

  it('stages a natural-language draft in preview before applying and avoids danger callout for routine notice', async () => {
    const definition = {
      name: 'RSI 反弹',
      symbols: ['QQQ'],
      timeframe: '15Min',
    }
    api.mockImplementation((path: string) =>
      Promise.resolve(
        path === '/api/ai/settings'
          ? {
              configured: true,
              provider: 'openai',
              base_url: 'http://llm/v1',
              model: 'm',
              updated_at: null,
            }
          : {
              definition,
              explanation: 'RSI 低于 30 买入',
              assumptions: ['默认 15 分钟线'],
              warnings: ['这是草稿：请先回测，再保存并决定是否启用。'],
            },
      ),
    )
    const onDraft = vi.fn()
    const { container } = show(
      <StrategyAssistant current={null} onDraft={onDraft} />,
    )
    fireEvent.change(await screen.findByRole('textbox'), {
      target: { value: 'QQQ 超卖买入' },
    })
    fireEvent.click(screen.getByText('生成策略草稿'))
    expect(await screen.findByText(/默认 15 分钟线/)).toBeInTheDocument()
    expect(screen.getByTestId('ai-draft-preview')).toBeInTheDocument()
    expect(screen.getByText('QQQ')).toBeInTheDocument()
    expect(container.querySelector('.danger-callout')).toBeNull()
    expect(onDraft).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: /应用到编辑器/ }))
    expect(onDraft).toHaveBeenCalledWith(definition)
    expect(screen.queryByTestId('ai-draft-preview')).not.toBeInTheDocument()
    expect(api.mock.calls.map(([path]) => path)).toEqual([
      '/api/ai/settings',
      '/api/ai/strategy-draft',
    ])
  })

  it('shows normalized timeout error with retry and home link when summary fails and recovers on retry', async () => {
    const timeoutErr = new Error('signal timed out')
    timeoutErr.name = 'TimeoutError'
    let calls = 0
    api.mockImplementation((path: string) => {
      if (path === '/api/performance/strategies') {
        calls += 1
        if (calls === 1) return Promise.reject(timeoutErr)
        return Promise.resolve({
          as_of: 'now',
          prices_status: 'ok',
          strategies: [],
        })
      }
      return Promise.resolve(null)
    })

    show(<Performance />)
    expect(
      await screen.findByText('请求超时，请检查服务连接后重试'),
    ).toBeInTheDocument()
    expect(screen.getByRole('link', { name: '返回总览' })).toHaveAttribute(
      'href',
      '/',
    )
    fireEvent.click(screen.getByRole('button', { name: '重试' }))
    expect(await screen.findByText('还没有策略成交')).toBeInTheDocument()
  })
  it('allows canceling an in-flight AI draft request cleanly without an error panel', async () => {
    let capturedSignal: AbortSignal | undefined
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/ai/settings') {
        return Promise.resolve({
          configured: true,
          provider: 'openai',
          base_url: 'http://llm/v1',
          model: 'm',
          updated_at: null,
        })
      }
      capturedSignal = init?.signal ?? undefined
      return new Promise((_resolve, reject) => {
        capturedSignal?.addEventListener('abort', () => {
          reject(new DOMException('Aborted', 'AbortError'))
        })
      })
    })
    const onDraft = vi.fn()
    show(<StrategyAssistant current={null} onDraft={onDraft} />)
    const textarea = await screen.findByRole('textbox')
    fireEvent.change(textarea, { target: { value: 'QQQ 超卖买入策略' } })
    fireEvent.click(screen.getByRole('button', { name: /生成策略草稿/ }))

    const cancelBtn = await screen.findByRole('button', { name: /取消生成/ })
    expect(textarea).toBeDisabled()
    fireEvent.click(cancelBtn)

    await waitFor(() => expect(textarea).toBeEnabled())
    expect(capturedSignal?.aborted).toBe(true)
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(onDraft).not.toHaveBeenCalled()
  })
  it('filters trades by symbol/outcome and links ticker symbols to market page', async () => {
    const summary = {
      ...baseSummary,
      strategy_id: 's1',
      name: '多标的策略',
      realized_pnl: 150,
      total_pnl: 150,
      trades: 2,
      win_rate: 50,
    }
    const detail = {
      ...baseDetail,
      ...summary,
      exit_breakdown: {},
      diagnosis: ['表现稳定'],
      total_trades: 2,
      page: 1,
      page_size: 25,
      total_pages: 1,
      trade_list: [
        {
          symbol: 'AAPL',
          qty: 10,
          entry_time: '2026-07-01T10:00:00Z',
          entry_price: 200,
          entry_reason: '突破买入',
          exit_time: '2026-07-02T10:00:00Z',
          exit_price: 220,
          exit_kind: 'take_profit',
          exit_label: '止盈',
          exit_reason: '',
          pnl: 200,
          pnl_pct: 10,
          holding_minutes: 1440,
          exit_order_id: 'o1',
        },
        {
          symbol: 'NVDA',
          qty: 5,
          entry_time: '2026-07-03T10:00:00Z',
          entry_price: 120,
          entry_reason: '回踩买入',
          exit_time: '2026-07-04T10:00:00Z',
          exit_price: 110,
          exit_kind: 'stop_loss',
          exit_label: '止损',
          exit_reason: '',
          pnl: -50,
          pnl_pct: -8.33,
          holding_minutes: 1440,
          exit_order_id: 'o2',
        },
      ],
    }
    api.mockImplementation((path: string) => {
      if (path === '/api/performance/strategies')
        return Promise.resolve({
          as_of: 'now',
          prices_status: 'ok',
          strategies: [summary],
        })
      return Promise.resolve(detail)
    })

    show(<Performance />)
    const aaplLink = await screen.findByRole('link', { name: 'AAPL' })
    expect(aaplLink).toHaveAttribute('href', '/market?symbol=AAPL')

    fireEvent.change(screen.getByLabelText('按盈亏筛选'), {
      target: { value: 'loss' },
    })
    expect(screen.queryByRole('link', { name: 'AAPL' })).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'NVDA' })).toHaveAttribute(
      'href',
      '/market?symbol=NVDA',
    )
    expect(screen.getByRole('button', { name: /导出 CSV/ })).toBeEnabled()
  })
})
