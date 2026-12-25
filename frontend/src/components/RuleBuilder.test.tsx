import { useState } from 'react'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Condition, ConditionGroup } from '../types'
import RuleBuilder from './RuleBuilder'
import { INDICATOR_CATALOG } from './indicatorCatalog'
import { formatConditionLabel, formatOperand } from './ruleBuilderHelpers'

afterEach(() => cleanup())

describe('RuleBuilder', () => {
  afterEach(cleanup)
  it('adds a condition card through the visual editor', () => {
    const group: ConditionGroup = {
      type: 'group',
      op: 'AND',
      negate: false,
      children: [],
    }
    const onChange = vi.fn()
    render(<RuleBuilder title="入场条件" value={group} onChange={onChange} />)
    fireEvent.click(screen.getByRole('button', { name: /条件/ }))
    expect(onChange).toHaveBeenCalled()
    expect(onChange.mock.calls[0][0].children).toHaveLength(1)
    expect(onChange.mock.calls[0][0].children[0].label).toBe(
      '收盘价 大于 简单均线(20)',
    )
  })

  it('auto-updates condition label when operands or operator change unless user entered custom text', () => {
    function Harness() {
      const [group, setGroup] = useState<ConditionGroup>({
        type: 'group',
        op: 'AND',
        negate: false,
        children: [
          {
            type: 'condition',
            left: { kind: 'price', field: 'close', offset: 0 },
            operator: '>',
            right: {
              kind: 'indicator',
              indicator: 'SMA',
              field: 'value',
              params: { period: 20 },
              offset: 0,
            },
            label: formatConditionLabel({
              left: { kind: 'price', field: 'close', offset: 0 },
              operator: '>',
              right: {
                kind: 'indicator',
                indicator: 'SMA',
                field: 'value',
                params: { period: 20 },
                offset: 0,
              },
            }),
          },
        ],
      })
      return <RuleBuilder title="入场条件" value={group} onChange={setGroup} />
    }

    render(<Harness />)
    const labelInput = screen.getByPlaceholderText(
      /条件说明/,
    ) as HTMLInputElement
    expect(labelInput.value).toBe('收盘价 大于 简单均线(20)')

    fireEvent.change(screen.getByLabelText('比较关系'), {
      target: { value: 'crosses_above' },
    })
    expect(labelInput.value).toBe('收盘价 上穿 简单均线(20)')

    fireEvent.change(screen.getByLabelText('指标'), {
      target: { value: 'RSI' },
    })
    expect(labelInput.value).toBe('收盘价 上穿 相对强弱(14)')

    fireEvent.change(labelInput, { target: { value: '自定义均线突破' } })
    expect(labelInput.value).toBe('自定义均线突破')

    fireEvent.change(screen.getByLabelText('比较关系'), {
      target: { value: '<' },
    })
    expect(labelInput.value).toBe('自定义均线突破')
  })

  it('lists all 11 indicators with plain Chinese names and renders inline hints', () => {
    const group: ConditionGroup = {
      type: 'group',
      op: 'AND',
      negate: false,
      children: [
        {
          type: 'condition',
          left: { kind: 'price', field: 'close', offset: 0 },
          operator: '>',
          right: {
            kind: 'indicator',
            indicator: 'SMA',
            field: 'value',
            params: { period: 20 },
            offset: 0,
          },
        },
      ],
    }

    render(<RuleBuilder title="入场条件" value={group} onChange={vi.fn()} />)
    const indicatorSelect = screen.getByLabelText('指标') as HTMLSelectElement
    const options = Array.from(indicatorSelect.options)
    expect(options).toHaveLength(11)
    for (const spec of INDICATOR_CATALOG) {
      const option = options.find((item) => item.value === spec.code)
      expect(option).toBeDefined()
      expect(option?.textContent).toBe(`${spec.label} (${spec.code})`)
    }
    expect(screen.getByText('过去N根K线收盘价的算术平均值')).toBeInTheDocument()
  })

  it('sets BOLLINGER default field to middle, updates to upper, and sets MACD default field to macd', () => {
    let latestGroup: ConditionGroup | null = null
    function Harness() {
      const [group, setGroup] = useState<ConditionGroup>({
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
            label: '收盘价 上穿 简单均线(20)',
          },
        ],
      })
      latestGroup = group
      return <RuleBuilder title="入场条件" value={group} onChange={setGroup} />
    }

    render(<Harness />)
    const indicatorSelect = screen.getByLabelText('指标') as HTMLSelectElement
    const labelInput = screen.getByPlaceholderText(
      /条件说明/,
    ) as HTMLInputElement

    fireEvent.change(indicatorSelect, { target: { value: 'BOLLINGER' } })
    const outputSelect = screen.getByLabelText('输出') as HTMLSelectElement
    expect(outputSelect.value).toBe('middle')
    expect((latestGroup!.children[0] as Condition).right.field).toBe('middle')
    expect(labelInput.value).toBe('收盘价 上穿 布林带(20, 2) 中轨')
    expect(
      screen.getByText('布林带：按均线与标准差计算上/中/下轨'),
    ).toBeInTheDocument()

    fireEvent.change(outputSelect, { target: { value: 'upper' } })
    expect(outputSelect.value).toBe('upper')
    expect((latestGroup!.children[0] as Condition).right.field).toBe('upper')
    expect(labelInput.value).toBe('收盘价 上穿 布林带(20, 2) 上轨')

    fireEvent.change(indicatorSelect, { target: { value: 'MACD' } })
    const macdOutputSelect = screen.getByLabelText('输出') as HTMLSelectElement
    expect(macdOutputSelect.value).toBe('macd')
    expect((latestGroup!.children[0] as Condition).right.field).toBe('macd')
    expect(labelInput.value).toBe('收盘价 上穿 MACD指标(12, 26, 9) MACD线')

    fireEvent.change(macdOutputSelect, { target: { value: 'signal' } })
    expect((latestGroup!.children[0] as Condition).right.field).toBe('signal')
    expect(labelInput.value).toBe('收盘价 上穿 MACD指标(12, 26, 9) 信号线')
  })

  it('normalizes legacy field="value" on BOLLINGER and MACD in OperandEditor and formatOperand', () => {
    const group: ConditionGroup = {
      type: 'group',
      op: 'AND',
      negate: false,
      children: [
        {
          type: 'condition',
          left: {
            kind: 'indicator',
            indicator: 'MACD',
            field: 'value',
            params: { fast: 12, slow: 26, signal: 9 },
            offset: 0,
          },
          operator: '>',
          right: {
            kind: 'indicator',
            indicator: 'BOLLINGER',
            field: 'value',
            params: { period: 20, std: 2 },
            offset: 0,
          },
        },
      ],
    }

    render(<RuleBuilder title="入场条件" value={group} onChange={vi.fn()} />)
    const outputSelects = screen.getAllByLabelText(
      '输出',
    ) as HTMLSelectElement[]
    expect(outputSelects).toHaveLength(2)
    expect(outputSelects[0].value).toBe('macd')
    expect(outputSelects[1].value).toBe('middle')

    expect(
      formatOperand({
        kind: 'indicator',
        indicator: 'BOLLINGER',
        field: 'value',
        params: { period: 20, std: 2 },
      }),
    ).toBe('布林带(20, 2) 中轨')
    expect(
      formatOperand({
        kind: 'indicator',
        indicator: 'MACD',
        field: 'value',
        params: { fast: 12, slow: 26, signal: 9 },
      }),
    ).toBe('MACD指标(12, 26, 9) MACD线')
  })

  it('renders and toggles exclude_current for HIGHEST and LOWEST and respects disabled', () => {
    let latestGroup: ConditionGroup | null = null
    function Harness({ disabled = false }: { disabled?: boolean }) {
      const [group, setGroup] = useState<ConditionGroup>({
        type: 'group',
        op: 'AND',
        negate: false,
        children: [
          {
            type: 'condition',
            left: { kind: 'price', field: 'close', offset: 0 },
            operator: '>',
            right: {
              kind: 'indicator',
              indicator: 'SMA',
              field: 'value',
              params: { period: 20 },
              offset: 0,
            },
            label: '收盘价 大于 简单均线(20)',
          },
        ],
      })
      latestGroup = group
      return (
        <RuleBuilder
          title="入场条件"
          value={group}
          onChange={setGroup}
          disabled={disabled}
        />
      )
    }

    const { rerender } = render(<Harness />)
    const indicatorSelect = screen.getByLabelText('指标') as HTMLSelectElement
    const labelInput = screen.getByPlaceholderText(
      /条件说明/,
    ) as HTMLInputElement

    fireEvent.change(indicatorSelect, { target: { value: 'HIGHEST' } })
    const checkbox = screen.getByLabelText('排除当前K线') as HTMLInputElement
    expect(checkbox.checked).toBe(true)
    expect(
      (latestGroup!.children[0] as Condition).right.params?.exclude_current,
    ).toBe(true)
    expect(labelInput.value).toBe('收盘价 大于 N周期最高价(20)（排除当前K线）')

    fireEvent.click(checkbox)
    expect(checkbox.checked).toBe(false)
    expect(
      (latestGroup!.children[0] as Condition).right.params?.exclude_current,
    ).toBe(false)
    expect(labelInput.value).toBe('收盘价 大于 N周期最高价(20)（含当前K线）')

    fireEvent.change(indicatorSelect, { target: { value: 'LOWEST' } })
    const lowestCheckbox = screen.getByLabelText(
      '排除当前K线',
    ) as HTMLInputElement
    expect(lowestCheckbox.checked).toBe(true)
    expect(
      (latestGroup!.children[0] as Condition).right.params?.exclude_current,
    ).toBe(true)
    expect(labelInput.value).toBe('收盘价 大于 N周期最低价(20)（排除当前K线）')

    rerender(<Harness disabled />)
    expect(screen.getByLabelText('排除当前K线')).toBeDisabled()
  })

  it('exposes accessible aria-label and title on delete buttons and disables all controls when disabled', () => {
    const group: ConditionGroup = {
      type: 'group',
      op: 'AND',
      negate: false,
      children: [
        {
          type: 'condition',
          left: { kind: 'price', field: 'close', offset: 0 },
          operator: '>',
          right: { kind: 'number', value: 100, offset: 0 },
          label: '收盘价 大于 100',
        },
        {
          type: 'group',
          op: 'OR',
          negate: false,
          children: [],
        },
      ],
    }

    const { container } = render(
      <RuleBuilder
        title="入场条件"
        value={group}
        onChange={vi.fn()}
        disabled
      />,
    )

    const deleteConditionBtn = screen.getByRole('button', { name: '删除条件' })
    const deleteGroupBtn = screen.getByRole('button', { name: '删除分组' })
    expect(deleteConditionBtn).toHaveAttribute('title', '删除条件')
    expect(deleteGroupBtn).toHaveAttribute('title', '删除分组')

    container.querySelectorAll('input, select, button').forEach((el) => {
      expect(el).toBeDisabled()
    })
  })

  it('exposes accessible labels and pressed state on negate and delete controls', () => {
    const group: ConditionGroup = {
      type: 'group',
      op: 'AND',
      negate: true,
      children: [
        {
          type: 'group',
          op: 'OR',
          negate: false,
          children: [
            {
              type: 'condition',
              left: { kind: 'price', field: 'close', offset: 0 },
              operator: '>',
              right: { kind: 'number', value: 100, offset: 0 },
            },
          ],
        },
      ],
    }
    render(<RuleBuilder title="入场条件" value={group} onChange={vi.fn()} />)
    expect(screen.getByRole('button', { name: '已取反 NOT' })).toHaveAttribute(
      'aria-pressed',
      'true',
    )
    expect(screen.getByRole('button', { name: '取反' })).toHaveAttribute(
      'aria-pressed',
      'false',
    )
    expect(screen.getByRole('button', { name: '删除分组' })).toHaveAttribute(
      'title',
      '删除分组',
    )
    expect(screen.getByRole('button', { name: '删除条件' })).toHaveAttribute(
      'title',
      '删除条件',
    )
  })
})
