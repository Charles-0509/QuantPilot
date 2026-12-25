import { createRef } from 'react'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { Button, Callout, ToggleSwitch } from './UI'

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
})
