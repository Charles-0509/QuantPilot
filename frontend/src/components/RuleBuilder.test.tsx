import { useState } from 'react'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { ConditionGroup } from '../types'
import RuleBuilder from './RuleBuilder'
import { formatConditionLabel } from './ruleBuilderHelpers'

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
      '收盘价 大于 SMA(20)',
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
    expect(labelInput.value).toBe('收盘价 大于 SMA(20)')

    fireEvent.change(screen.getByLabelText('比较关系'), {
      target: { value: 'crosses_above' },
    })
    expect(labelInput.value).toBe('收盘价 上穿 SMA(20)')

    fireEvent.change(screen.getByLabelText('指标'), {
      target: { value: 'RSI' },
    })
    expect(labelInput.value).toBe('收盘价 上穿 RSI(14)')

    fireEvent.change(labelInput, { target: { value: '自定义均线突破' } })
    expect(labelInput.value).toBe('自定义均线突破')

    fireEvent.change(screen.getByLabelText('比较关系'), {
      target: { value: '<' },
    })
    expect(labelInput.value).toBe('自定义均线突破')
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
