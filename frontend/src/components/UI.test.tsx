import { useState } from 'react'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { Callout, SubTabPanel, SubTabs, ToggleSwitch } from './UI'

afterEach(cleanup)

describe('UI semantic primitives', () => {
  it.each(['info', 'success', 'warning', 'danger'] as const)(
    'renders Callout with %s variant class',
    (variant) => {
      const { container } = render(
        <Callout variant={variant}>提示内容</Callout>,
      )
      expect(container.firstChild).toHaveClass(`${variant}-callout`)
      expect(screen.getByText('提示内容')).toBeInTheDocument()
    },
  )

  it('renders ToggleSwitch as an accessible switch button', () => {
    const onChange = vi.fn()
    render(
      <ToggleSwitch
        label="启用自动现金管理"
        hint="说明文案"
        checked={false}
        onChange={onChange}
      />,
    )
    const toggle = screen.getByRole('switch', { name: '启用自动现金管理' })
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    expect(toggle).toHaveClass('toggle')
    expect(toggle).not.toHaveClass('on')
    fireEvent.click(toggle)
    expect(onChange).toHaveBeenCalledWith(true)
  })

  it('supports WAI-ARIA roving tabIndex, arrow/Home/End navigation, and tabpanel wiring in SubTabs', () => {
    function Harness() {
      const [active, setActive] = useState<'a' | 'b' | 'c'>('a')
      return (
        <>
          <SubTabs
            idPrefix="demo-tabs"
            ariaLabel="示例分区"
            value={active}
            onChange={setActive}
            tabs={[
              { id: 'a', label: '分区 A' },
              { id: 'b', label: '分区 B' },
              { id: 'c', label: '分区 C' },
            ]}
          />
          <SubTabPanel idPrefix="demo-tabs" tabId={active}>
            当前面板：{active}
          </SubTabPanel>
        </>
      )
    }

    render(<Harness />)

    const tabA = screen.getByRole('tab', { name: '分区 A' })
    const tabB = screen.getByRole('tab', { name: '分区 B' })
    const tabC = screen.getByRole('tab', { name: '分区 C' })

    expect(tabA).toHaveAttribute('tabindex', '0')
    expect(tabB).toHaveAttribute('tabindex', '-1')
    expect(tabC).toHaveAttribute('tabindex', '-1')

    const panelA = screen.getByRole('tabpanel')
    expect(tabA).toHaveAttribute('aria-controls', panelA.id)
    expect(panelA).toHaveAttribute('aria-labelledby', tabA.id)
    expect(panelA).toHaveTextContent('当前面板：a')

    // ArrowRight moves focus and selection to B
    tabA.focus()
    fireEvent.keyDown(tabA, { key: 'ArrowRight' })
    expect(tabB).toHaveFocus()
    expect(tabB).toHaveAttribute('aria-selected', 'true')
    expect(tabB).toHaveAttribute('tabindex', '0')
    expect(tabA).toHaveAttribute('tabindex', '-1')
    expect(screen.getByRole('tabpanel')).toHaveAttribute(
      'id',
      tabB.getAttribute('aria-controls'),
    )

    // End jumps to C
    fireEvent.keyDown(tabB, { key: 'End' })
    expect(tabC).toHaveFocus()
    expect(tabC).toHaveAttribute('aria-selected', 'true')

    // ArrowRight wraps from C to A
    fireEvent.keyDown(tabC, { key: 'ArrowRight' })
    expect(tabA).toHaveFocus()
    expect(tabA).toHaveAttribute('aria-selected', 'true')

    // ArrowLeft wraps from A to C
    fireEvent.keyDown(tabA, { key: 'ArrowLeft' })
    expect(tabC).toHaveFocus()
    expect(tabC).toHaveAttribute('aria-selected', 'true')

    // Home jumps back to A
    fireEvent.keyDown(tabC, { key: 'Home' })
    expect(tabA).toHaveFocus()
    expect(tabA).toHaveAttribute('aria-selected', 'true')
  })
})
