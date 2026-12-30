import { createRef, useState } from 'react'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  Field,
  Button,
  Callout,
  ErrorPanel,
  SubTabs,
  SubTabPanel,
  ToggleSwitch,
} from './UI'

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

  it('forwards object and callback refs to the underlying button element', () => {
    const objectRef = createRef<HTMLButtonElement>()
    render(
      <Button ref={objectRef} type="button" variant="ghost">
        取消
      </Button>,
    )
    const button = screen.getByRole('button', { name: '取消' })
    expect(objectRef.current).toBe(button)
    expect(objectRef.current).toBeInstanceOf(HTMLButtonElement)

    let callbackNode: HTMLButtonElement | null = null
    render(
      <Button
        ref={(node) => {
          callbackNode = node
        }}
        type="button"
      >
        确认
      </Button>,
    )
    expect(callbackNode).toBe(screen.getByRole('button', { name: '确认' }))
  })

  it('normalizes TimeoutError in ErrorPanel and supports retry loading state', () => {
    const onRetry = vi.fn()
    const timeoutErr = new Error('signal timed out')
    timeoutErr.name = 'TimeoutError'

    const { rerender } = render(
      <ErrorPanel error={timeoutErr} onRetry={onRetry} />,
    )

    expect(screen.getByRole('alert')).toHaveTextContent(
      '请求超时，请检查服务连接后重试',
    )
    const retryBtn = screen.getByRole('button', { name: '重试' })
    expect(retryBtn).toBeEnabled()
    fireEvent.click(retryBtn)
    expect(onRetry).toHaveBeenCalledTimes(1)

    rerender(<ErrorPanel error={timeoutErr} onRetry={onRetry} retrying />)
    const retryingBtn = screen.getByRole('button', { name: '正在重试...' })
    expect(retryingBtn).toBeDisabled()
  })

  it('rejects raw message-only ErrorPanel calls at compile time', () => {
    // @ts-expect-error ErrorPanel requires structured `error` prop rather than legacy `message`
    const invalidElement = <ErrorPanel message="raw error" />
    expect(invalidElement).toBeTruthy()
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
  it('renders Field with inline error alert and field-invalid class', () => {
    const { container } = render(
      <Field
        label="冷却时间"
        hint="默认 60 分钟"
        error="冷却时间须在 0 至 1440 分钟之间"
      >
        <input type="number" defaultValue={2000} />
      </Field>,
    )
    expect(container.querySelector('.field')).toHaveClass('field-invalid')
    const alert = screen.getByRole('alert')
    expect(alert).toHaveTextContent('冷却时间须在 0 至 1440 分钟之间')
    expect(screen.queryByText('默认 60 分钟')).not.toBeInTheDocument()
  })

  it('renders ErrorPanel secondaryAction link directly with button classes and no nested button', () => {
    const { container } = render(
      <ErrorPanel
        error={new Error('服务不可用')}
        secondaryAction={{ label: '返回总览', to: '/' }}
      />,
    )
    const link = screen.getByRole('link', { name: '返回总览' })
    expect(link).toHaveAttribute('href', '/')
    expect(link).toHaveClass('button', 'button-ghost')
    expect(link.querySelector('button')).toBeNull()
    expect(container.querySelectorAll('a button')).toHaveLength(0)
  })
})
