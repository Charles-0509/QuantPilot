import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { ConditionGroup } from '../types'
import RuleBuilder from './RuleBuilder'

describe('RuleBuilder', () => {
  afterEach(cleanup)
  it('adds a condition card through the visual editor', () => {
    const group: ConditionGroup = { type: 'group', op: 'AND', negate: false, children: [] }
    const onChange = vi.fn()
    render(<RuleBuilder title="入场条件" value={group} onChange={onChange} />)
    fireEvent.click(screen.getByRole('button', { name: /条件/ }))
    expect(onChange).toHaveBeenCalled()
    expect(onChange.mock.calls[0][0].children).toHaveLength(1)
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
    expect(screen.getByRole('button', { name: '已取反 NOT' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: '取反' })).toHaveAttribute('aria-pressed', 'false')
    expect(screen.getByRole('button', { name: '删除条件分组' })).toHaveAttribute('title', '删除条件分组')
    expect(screen.getByRole('button', { name: '删除条件' })).toHaveAttribute('title', '删除条件')
  })
})
