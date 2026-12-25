import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { Callout, Field, ToggleSwitch } from './UI'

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
})
