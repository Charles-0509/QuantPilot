/// <reference types="vite/client" />
import { render } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import css from '../styles.css?raw'
import type { ConditionGroup } from '../types'
import RuleBuilder from './RuleBuilder'

const rule = (selector: string, source = css) => {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  return (
    source.match(new RegExp(`(?:^|[\\s}])${escaped}\\s*\\{([^}]*)\\}`))?.[1] ??
    ''
  )
}

const containerBlock = () =>
  css.match(
    /@container condition-group \(max-width: (\d+)px\) \{([\s\S]*?)\n\}/,
  )

describe('RuleBuilder layout', () => {
  it('makes each condition group a size container so nested rows adapt to their own width', () => {
    expect(rule('.condition-group')).toMatch(
      /container:\s*condition-group\s*\/\s*inline-size/,
    )
    expect(rule('.condition-group')).toMatch(/min-width:\s*0/)
  })

  it('wraps group header actions instead of pushing them past the card edge', () => {
    expect(rule('.condition-group-header')).toMatch(/flex-wrap:\s*wrap/)
    expect(rule('.condition-group-actions')).toMatch(/flex-wrap:\s*wrap/)
  })

  it('stacks condition rows in narrow groups while keeping the delete button visible', () => {
    const block = containerBlock()
    expect(block).not.toBeNull()
    const [, width, body] = block!
    expect(Number(width)).toBeGreaterThanOrEqual(600)
    expect(rule('.condition-row', body)).toMatch(
      /grid-template-columns:\s*minmax\(0,\s*1fr\)\s+36px/,
    )
    expect(rule('.condition-row > .icon-button', body)).toMatch(
      /grid-column:\s*2/,
    )
    expect(rule('.operand-editor', body)).toMatch(
      /grid-template-columns:\s*repeat\(auto-fit,\s*minmax\(min\(128px,\s*100%\),\s*1fr\)\)/,
    )
  })

  it('aligns condition rows to the top and preserves shared layout & form clearance rules', () => {
    expect(rule('.condition-row')).toMatch(/align-items:\s*start/)
    expect(rule('.operand-editor')).toMatch(
      /grid-template-columns:\s*minmax\(112px,\s*0\.95fr\)\s+minmax\(0,\s*1fr\)/,
    )
    expect(rule('.dashboard-grid')).toMatch(/align-items:\s*start/)
    expect(
      rule(
        ".input-with-action input:not([type='checkbox']):not([type='radio'])",
      ),
    ).toMatch(/padding-right:\s*48px/)
    expect(
      rule(".input-with-unit input:not([type='checkbox']):not([type='radio'])"),
    ).toMatch(/padding-right:\s*48px/)
    expect(css).toMatch(/(?:^|\n)select\s*\{[^}]*padding-right:\s*32px/)
    expect(rule('.backtest-form-grid')).toMatch(
      /grid-template-columns:[\s\S]*auto/,
    )
  })

  it('renders delete buttons as direct children of condition rows so the narrow layout applies', () => {
    const group: ConditionGroup = {
      type: 'group',
      op: 'AND',
      negate: false,
      children: [
        {
          type: 'condition',
          left: { kind: 'price', field: 'close', offset: 0 },
          operator: '>',
          right: { kind: 'number', value: 1, offset: 0 },
        },
        {
          type: 'group',
          op: 'OR',
          negate: true,
          children: [
            {
              type: 'condition',
              left: { kind: 'price', field: 'close', offset: 0 },
              operator: '<',
              right: { kind: 'number', value: 2, offset: 0 },
            },
          ],
        },
      ],
    }
    const { container } = render(
      <RuleBuilder title="入场条件" value={group} onChange={vi.fn()} />,
    )
    const rows = container.querySelectorAll('.condition-group .condition-row')
    expect(rows).toHaveLength(2)
    rows.forEach((row) =>
      expect(row.querySelector(':scope > .icon-button')).not.toBeNull(),
    )
    expect(container.querySelectorAll('.condition-group.nested')).toHaveLength(
      1,
    )
  })
})
