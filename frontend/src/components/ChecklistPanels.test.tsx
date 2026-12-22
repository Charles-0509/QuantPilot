import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import RiskActions from './RiskActions'
import {
  DecisionsTable,
  IntrabarScenarios,
  PaperComparisonPanel,
} from './BacktestInsights'
import Trading from '../pages/Trading'
import Risk from '../pages/Risk'
import Performance from '../pages/Performance'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({
  api,
  formatTime: (value?: string | null) => value || '—',
  money: (value: unknown) => `US$${Number(value).toFixed(2)}`,
  number: (value: unknown, digits = 2) =>
    value == null ? '—' : Number(value).toFixed(digits),
}))
vi.mock('./EquityChart', () => ({ default: () => <div>curve</div> }))
afterEach(() => {
  cleanup()
  api.mockReset()
  vi.restoreAllMocks()
})

function show(node: React.ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={client}>{node}</QueryClientProvider>
    </MemoryRouter>,
  )
}

const item = (id: string, role: string, role_label: string) => ({
  order_id: id,
  client_order_id: id,
  symbol: 'SPY',
  side: 'sell',
  type: 'stop',
  status: 'new',
  remaining_qty: 10,
  role,
  role_label,
})

describe('checklist 01: scoped circuit breaker', () => {
  it('lists cancelled entries, kept protections and pending reconciliation', async () => {
    api.mockResolvedValue([
      {
        id: 1,
        kind: 'circuit_breaker',
        scope: 'entries',
        reason: '单日亏损达到 3.10%',
        status: 'pending_reconciliation',
        created_at: '2026-11-30T15:00:00Z',
        updated_at: '2026-11-30T15:00:00Z',
        details: {
          cancelled: [
            { ...item('entry-1', 'entry', '策略入场单'), side: 'buy' },
          ],
          kept: [
            item('leg-1', 'protective', '保护单（止损/止盈/移动止损）'),
            item('manual-1', 'manual', '手工/外部订单'),
          ],
          protection: [
            {
              strategy_id: 's',
              symbol: 'SPY',
              owned_qty: 10,
              protected_qty: 4,
              status: 'unprotected',
            },
          ],
          protection_problems: [
            {
              strategy_id: 's',
              symbol: 'SPY',
              owned_qty: 10,
              protected_qty: 4,
              status: 'unprotected',
            },
          ],
        },
      },
    ])
    show(<RiskActions />)
    expect(await screen.findByText('自动熔断')).toBeInTheDocument()
    expect(screen.getByText(/范围：只撤策略未成交入场单/)).toBeInTheDocument()
    expect(screen.getByText(/策略入场单 · entry-1/)).toBeInTheDocument()
    expect(
      screen.getByText(/保护单（止损\/止盈\/移动止损） · leg-1/),
    ).toBeInTheDocument()
    expect(screen.getByText('保护不足')).toBeInTheDocument()
    expect(screen.getByText(/不会新下订单/)).toBeInTheDocument()
  })

  it('requires an explicit confirmation before an account-level cancel', async () => {
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/engine')
        return Promise.resolve({
          status: 'running',
          operational_status: 'running',
          reason: 'ok',
          broker: 'alpaca',
          paper: true,
          control_context: 'abc',
        })
      if (path === '/api/engine/cancel-orders')
        return Promise.resolve({ body: init?.body })
      return Promise.resolve([])
    })
    const confirm = vi
      .spyOn(window, 'confirm')
      .mockReturnValueOnce(false)
      .mockReturnValueOnce(true)
    show(<Trading />)
    const button = await screen.findByText('账户级紧急撤单')
    fireEvent.click(button)
    expect(
      api.mock.calls.some(([path]) => path === '/api/engine/cancel-orders'),
    ).toBe(false)
    fireEvent.click(button)
    await screen.findByText('账户级紧急撤单')
    const call = api.mock.calls.find(
      ([path]) => path === '/api/engine/cancel-orders',
    )
    expect(confirm).toHaveBeenCalledTimes(2)
    expect(JSON.parse(String(call?.[1]?.body))).toMatchObject({
      confirm_account_scope: true,
      control_context: 'abc',
    })
    expect(screen.getByText('暂停（撤销未成交入场单）')).toBeInTheDocument()
  })

  it('shows the real broker and rejects a dismissed account-wide liquidation', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/engine')
        return Promise.resolve({
          status: 'paused',
          paper: false,
          broker: 'ibkr',
          control_context: 'demo',
        })
      if (path === '/api/risk-settings')
        return Promise.resolve({
          max_symbol_pct: 10,
          max_total_exposure_pct: 80,
          max_positions: 8,
          cash_sweep_symbol: 'SGOV',
          cash_sweep_enabled: false,
          cash_sweep_paused_until: null,
          cash_sweep_buffer_pct: 2,
          max_daily_loss_pct: 3,
          max_intraday_drawdown_pct: 5,
          stale_data_seconds: 900,
          cash_sweep_min_trade_usd: 500,
          cash_sweep_cooldown_minutes: 60,
        })
      if (path === '/api/cash-sweep/status')
        return Promise.resolve({ state: 'disabled', reason: '关闭' })
      return Promise.resolve([])
    })
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    show(<Risk />)
    expect(
      await screen.findByText(/IBKR 真实账户.*直接影响真实资金/),
    ).toBeInTheDocument()
    fireEvent.click(screen.getByText('紧急撤单并全部平仓'))
    expect(confirm).toHaveBeenCalledWith(
      expect.stringContaining('IBKR 真实账户'),
    )
    expect(
      api.mock.calls.some(
        ([path]) => path === '/api/engine/emergency-liquidate',
      ),
    ).toBe(false)
    expect(screen.queryByText(/不涉及实盘资金/)).not.toBeInTheDocument()
  })

  it('keeps missing evidence separate from matches and paginates the comparison', async () => {
    const rows = Array.from({ length: 51 }, (_, index) => ({
      symbol: 'T' + index,
      signal_time: '2026-04-30T15:00:00Z',
      action: 'buy',
      stage: index === 50 ? 'pending' : 'match',
      stage_label: index === 50 ? '待核实' : '一致',
      missing_fields: index === 50 ? ['模拟费用'] : undefined,
    }))
    api.mockResolvedValue({
      summary: { matched: 50, total: 51, by_stage: { pending: 1 } },
      rows,
    })
    show(<PaperComparisonPanel runId="long" />)
    fireEvent.click(screen.getByText('生成对照'))
    await screen.findByText('T0')
    expect(screen.queryByText('T50')).toBeNull()
    fireEvent.click(screen.getByText('下一页'))
    expect(screen.getByText('T50')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('筛选对照结果'), {
      target: { value: 'pending' },
    })
    expect(screen.getByText('缺少模拟费用')).toBeInTheDocument()
    expect(screen.queryByText('下一页')).toBeNull()
  })
})

describe('checklist 02/04/03: backtest explanations', () => {
  it('shows requested versus approved size and the rejection reason', () => {
    render(
      <DecisionsTable
        decisions={[
          {
            symbol: 'AAA',
            signal_time: '2026-02-04',
            action: 'buy',
            status: 'rejected',
            reason: '单只股票仓位将超过 20.0%',
            requested_qty: 400,
            requested_notional: 40000,
            approved_qty: 0,
            approved_notional: 0,
          },
        ]}
      />,
    )
    expect(screen.getByText('风控拒绝')).toBeInTheDocument()
    expect(screen.getByText('单只股票仓位将超过 20.0%')).toBeInTheDocument()
    expect(screen.getByText('US$40000.00')).toBeInTheDocument()
  })

  it('reports conservative and optimistic intrabar scenarios', () => {
    const summary = (equity: number, ret: number) => ({
      final_equity: equity,
      total_return_pct: ret,
      max_drawdown_pct: 0,
      trade_count: 1,
      win_rate_pct: 0,
      sharpe: null,
    })
    render(
      <IntrabarScenarios
        ambiguous={1}
        resolved={0}
        scenarios={{
          conservative: summary(100000, 0),
          optimistic: summary(100500, 0.5),
        }}
      />,
    )
    expect(screen.getByText(/保守（主结果）/)).toBeInTheDocument()
    expect(screen.getByText('US$100500.00')).toBeInTheDocument()
  })

  it('locates the first divergence against Paper', async () => {
    api.mockResolvedValue({
      summary: {
        matched: 1,
        backtest_only: 0,
        paper_only: 0,
        total: 2,
        by_stage: { signal: 0, risk: 1, quantity: 0, fill: 0 },
      },
      first_divergence: {
        signal_time: '2026-02-09T05:00:00Z',
        symbol: 'BBB',
        stage: 'risk',
        stage_label: '风控',
      },
      rows: [
        {
          symbol: 'BBB',
          signal_time: '2026-02-09T05:00:00Z',
          action: 'buy',
          stage: 'risk',
          stage_label: '风控',
          backtest: { status: 'rejected', reason: '可用购买力不足' },
          paper: { status: 'submitted' },
        },
      ],
      window: { start: '', end: '' },
      note: '按占净值比例比较',
    })
    show(<PaperComparisonPanel runId="r1" />)
    fireEvent.click(screen.getByText('生成对照'))
    expect(await screen.findByText(/出现在“风控”环节/)).toBeInTheDocument()
    expect(screen.getByText('可用购买力不足')).toBeInTheDocument()
  })
})

describe('checklist 05: mark-to-market performance', () => {
  it('shows both drawdowns and flags incomplete valuation', async () => {
    api.mockResolvedValue({
      as_of: 'now',
      prices_status: 'ok',
      strategies: [
        {
          strategy_id: 's',
          name: '全仓',
          enabled: true,
          symbols: ['AAA'],
          realized_pnl: 5000,
          unrealized_pnl: 0,
          total_pnl: 5000,
          trades: 1,
          wins: 1,
          losses: 0,
          win_rate: 100,
          avg_win: 5000,
          avg_loss: null,
          profit_factor: null,
          max_drawdown: 0,
          realized_max_drawdown: 0,
          mtm_max_drawdown_pct: -30,
          capital_base: 100000,
          valuation_complete: false,
          valuation_missing: [],
          mtm_curve: [
            {
              date: '2026-03-02',
              equity: 100000,
              realized: 0,
              unrealized: 0,
              complete: true,
            },
          ],
          avg_holding_minutes: 60,
          exit_breakdown: {},
          curve: [],
          trade_list: [],
          open_lots: [],
          ownership_cleared_qty: 0,
          unmatched_sell_qty: 0,
          diagnosis: [],
          first_trade_at: null,
        },
      ],
    })
    show(<Performance />)
    expect(await screen.findByText('-30.00%')).toBeInTheDocument()
    expect(screen.getByText('最大回撤 -30.00%')).toBeInTheDocument()
    expect(screen.getAllByText('估值不完整').length).toBeGreaterThan(0)
    expect(
      screen.getByText(/资本基准 = 历史最大占用资金（US\$100000.00）/),
    ).toBeInTheDocument()
  })
})
