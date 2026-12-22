import { useState } from 'react'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import Modal from './Modal'
import ConfirmDialog from './ConfirmDialog'

afterEach(cleanup)

describe('Modal', () => {
  it('renders accessible dialog semantics, traps Tab focus, closes on Escape, and restores focus', () => {
    function Harness() {
      const [open, setOpen] = useState(false)
      return (
        <div>
          <button type="button" onClick={() => setOpen(true)}>
            打开弹窗
          </button>
          <Modal
            open={open}
            onClose={() => setOpen(false)}
            title="测试弹窗"
            footer={
              <>
                <button type="button" onClick={() => setOpen(false)}>
                  取消操作
                </button>
                <button type="button">确定操作</button>
              </>
            }
          >
            <input aria-label="输入框" />
          </Modal>
        </div>
      )
    }

    render(<Harness />)
    const trigger = screen.getByRole('button', { name: '打开弹窗' })
    trigger.focus()
    fireEvent.click(trigger)

    const dialog = screen.getByRole('dialog', { name: '测试弹窗' })
    expect(dialog).toHaveAttribute('aria-modal', 'true')

    const closeBtn = screen.getByRole('button', { name: '关闭弹窗' })
    const input = screen.getByLabelText('输入框')
    const confirmBtn = screen.getByRole('button', { name: '确定操作' })

    // Focus starts on first focusable element inside the dialog (close button)
    expect(closeBtn).toHaveFocus()

    // Shift+Tab wraps from first to last focusable element
    fireEvent.keyDown(document, { key: 'Tab', shiftKey: true })
    expect(confirmBtn).toHaveFocus()

    // Tab wraps from last back to first focusable element
    fireEvent.keyDown(document, { key: 'Tab' })
    expect(closeBtn).toHaveFocus()

    // Focus inside input, then press Escape to dismiss and restore focus to trigger
    input.focus()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(trigger).toHaveFocus()
  })

  it('blocks Escape, backdrop click, and close button when dismissible is false', () => {
    const onClose = vi.fn()
    render(
      <Modal open onClose={onClose} title="处理中弹窗" dismissible={false}>
        <p>正在提交</p>
      </Modal>,
    )

    fireEvent.keyDown(document, { key: 'Escape' })
    const closeBtn = screen.getByRole('button', { name: '关闭弹窗' })
    expect(closeBtn).toBeDisabled()
    fireEvent.click(closeBtn)

    const backdrop = document.querySelector('.modal-backdrop') as HTMLElement
    fireEvent.mouseDown(backdrop)

    expect(onClose).not.toHaveBeenCalled()
  })
})

describe('ConfirmDialog', () => {
  it('supports standard tier confirmation, pending lock, and inline errors', () => {
    const onClose = vi.fn()
    const onConfirm = vi.fn()
    const { rerender } = render(
      <ConfirmDialog
        open
        onClose={onClose}
        onConfirm={onConfirm}
        tier="standard"
        title="确认删除"
        description="删除后无法恢复"
        confirmLabel="确认删除"
      />,
    )

    // Standard tier focuses Cancel by default to prevent accidental Enter confirmation
    expect(screen.getByRole('button', { name: '取消' })).toHaveFocus()

    fireEvent.click(screen.getByRole('button', { name: '确认删除' }))
    expect(onConfirm).toHaveBeenCalledTimes(1)

    rerender(
      <ConfirmDialog
        open
        onClose={onClose}
        onConfirm={onConfirm}
        tier="standard"
        title="确认删除"
        description="删除后无法恢复"
        confirmLabel="确认删除"
        pendingLabel="正在删除..."
        pending
        error="服务器拒绝了该请求"
      />,
    )

    expect(screen.getByRole('button', { name: '取消' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '正在删除...' })).toBeDisabled()
    expect(screen.getByRole('alert')).toHaveTextContent('服务器拒绝了该请求')
  })

  it('gates critical tier behind exact typed phrase, blocks premature Enter, and resets phrase on reopen', () => {
    const onConfirm = vi.fn()
    function Harness() {
      const [open, setOpen] = useState(true)
      return (
        <>
          <button type="button" onClick={() => setOpen(true)}>
            重新打开
          </button>
          <ConfirmDialog
            open={open}
            onClose={() => setOpen(false)}
            onConfirm={onConfirm}
            tier="critical"
            title="确认账户级紧急撤单"
            badge={{ label: 'IBKR 真实账户', tone: 'danger' }}
            description="此操作将撤销全部开放订单。"
            scopeItems={[
              { label: '目标账户', value: 'IBKR 真实账户' },
              { label: '影响范围', value: '3 笔开放订单' },
            ]}
            confirmPhrase="确认撤单"
            confirmLabel="确认撤销全部开放订单"
          />
        </>
      )
    }

    render(<Harness />)

    expect(screen.getAllByText('IBKR 真实账户').length).toBeGreaterThanOrEqual(
      2,
    )
    expect(screen.getByText('3 笔开放订单')).toBeInTheDocument()

    const input = screen.getByLabelText('请输入“确认撤单”以继续')
    const confirmBtn = screen.getByRole('button', {
      name: '确认撤销全部开放订单',
    })
    expect(input).toHaveFocus()
    expect(confirmBtn).toBeDisabled()

    // Partial phrase + Enter must NOT trigger onConfirm
    fireEvent.change(input, { target: { value: '确认' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(confirmBtn).toBeDisabled()
    expect(onConfirm).not.toHaveBeenCalled()

    // Exact phrase unlocks confirm button
    fireEvent.change(input, { target: { value: '确认撤单' } })
    expect(confirmBtn).not.toBeDisabled()

    // Closing and reopening clears the typed phrase
    fireEvent.click(screen.getByRole('button', { name: '取消' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '重新打开' }))
    expect(screen.getByLabelText('请输入“确认撤单”以继续')).toHaveValue('')
    expect(
      screen.getByRole('button', { name: '确认撤销全部开放订单' }),
    ).toBeDisabled()

    // Typing exact phrase again and clicking confirm invokes onConfirm
    fireEvent.change(screen.getByLabelText('请输入“确认撤单”以继续'), {
      target: { value: '确认撤单' },
    })
    fireEvent.click(
      screen.getByRole('button', { name: '确认撤销全部开放订单' }),
    )
    expect(onConfirm).toHaveBeenCalledTimes(1)
  })
})
