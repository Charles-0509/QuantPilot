import { useRef, useState } from 'react'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import stylesCss from '../styles.css?raw'
import ConfirmDialog from './ConfirmDialog'
import Drawer from './Drawer'
import Modal from './Modal'
import { ToastProvider } from './Toast'
import { useToast } from './toastContext'

afterEach(() => {
  cleanup()
  document.body.style.overflow = ''
})

describe('Semantic z-index scale in styles.css', () => {
  it('defines a monotonic semantic z-index scale and uses it on all overlay layers', () => {
    const css = stylesCss

    const readToken = (name: string) => {
      const match = css.match(new RegExp(`${name}:\\s*(\\d+)\\s*;`))
      expect(match, `expected ${name} token in :root`).not.toBeNull()
      return Number(match![1])
    }

    const zBase = readToken('--z-base')
    const zSticky = readToken('--z-sticky')
    const zDrawerBackdrop = readToken('--z-drawer-backdrop')
    const zDrawer = readToken('--z-drawer')
    const zModal = readToken('--z-modal')
    const zToast = readToken('--z-toast')

    expect(zBase).toBeLessThan(zSticky)
    expect(zSticky).toBeLessThan(zDrawerBackdrop)
    expect(zDrawerBackdrop).toBeLessThan(zDrawer)
    expect(zDrawer).toBeLessThan(zModal)
    expect(zModal).toBeLessThan(zToast)

    expect(css).toMatch(
      /\.mobile-drawer-backdrop\s*\{[^}]*z-index:\s*var\(--z-drawer-backdrop\)/s,
    )
    expect(css).toMatch(
      /\.mobile-drawer\s*\{[^}]*z-index:\s*var\(--z-drawer\)/s,
    )
    expect(css).toMatch(
      /\.json-drawer-backdrop\s*\{[^}]*z-index:\s*var\(--z-drawer-backdrop\)/s,
    )
    expect(css).toMatch(
      /\.modal-backdrop\s*\{[^}]*z-index:\s*var\(--z-modal\)/s,
    )
    expect(css).toMatch(
      /\.toast-viewport\s*\{[^}]*z-index:\s*var\(--z-toast\)/s,
    )
  })
})

describe('ToastProvider portal and modal coexistence', () => {
  it('portals error toasts to document.body above ConfirmDialog and dismisses only the toast on close', () => {
    function Harness() {
      const toast = useToast()
      const [open, setOpen] = useState(true)
      return (
        <ConfirmDialog
          open={open}
          onClose={() => setOpen(false)}
          onConfirm={() => toast.error('删除失败：网络请求超时')}
          title="确认删除策略"
          description="删除后无法恢复"
          confirmLabel="确认删除"
        />
      )
    }

    render(
      <ToastProvider>
        <Harness />
      </ToastProvider>,
    )

    fireEvent.click(screen.getByRole('button', { name: '确认删除' }))

    const toastViewport = document.querySelector('.toast-viewport')
    const modalBackdrop = document.querySelector('.modal-backdrop')
    expect(toastViewport).toBeInTheDocument()
    expect(toastViewport?.parentElement).toBe(document.body)
    expect(modalBackdrop?.parentElement).toBe(document.body)
    expect(screen.getByRole('alert')).toHaveTextContent(
      '删除失败：网络请求超时',
    )

    // Closing the toast dismisses only the toast while keeping ConfirmDialog open
    fireEvent.click(screen.getByRole('button', { name: '关闭提示' }))
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(
      screen.getByRole('dialog', { name: '确认删除策略' }),
    ).toBeInTheDocument()
  })
})

describe('Drawer and nested overlay scroll lock / focus trap', () => {
  it('portals Drawer, locks body scroll, traps Tab/Shift+Tab, and restores focus on close', () => {
    function Harness() {
      const [open, setOpen] = useState(false)
      const triggerRef = useRef<HTMLButtonElement>(null)
      const closeRef = useRef<HTMLButtonElement>(null)
      return (
        <div>
          <button ref={triggerRef} type="button" onClick={() => setOpen(true)}>
            打开抽屉
          </button>
          <Drawer
            open={open}
            onClose={() => setOpen(false)}
            ariaLabel="测试抽屉"
            initialFocusRef={closeRef}
            returnFocusRef={triggerRef}
          >
            <button ref={closeRef} type="button" onClick={() => setOpen(false)}>
              关闭抽屉
            </button>
            <button type="button">抽屉内操作</button>
          </Drawer>
        </div>
      )
    }

    render(<Harness />)
    const trigger = screen.getByRole('button', { name: '打开抽屉' })
    trigger.focus()
    fireEvent.click(trigger)

    const dialog = screen.getByRole('dialog', { name: '测试抽屉' })
    expect(dialog.parentElement?.parentElement).toBe(document.body)
    expect(document.body.style.overflow).toBe('hidden')

    const closeBtn = screen.getByRole('button', { name: '关闭抽屉' })
    const actionBtn = screen.getByRole('button', { name: '抽屉内操作' })
    expect(closeBtn).toHaveFocus()

    fireEvent.keyDown(window, { key: 'Tab', shiftKey: true })
    expect(actionBtn).toHaveFocus()

    fireEvent.keyDown(window, { key: 'Tab' })
    expect(closeBtn).toHaveFocus()

    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(document.body.style.overflow).toBe('')
    expect(trigger).toHaveFocus()
  })

  it('keeps body scroll locked and closes only the top overlay when Drawer and Modal are open simultaneously', () => {
    function NestedHarness() {
      const [drawerOpen, setDrawerOpen] = useState(false)
      const [modalOpen, setModalOpen] = useState(false)
      return (
        <div>
          <button type="button" onClick={() => setDrawerOpen(true)}>
            打开底层抽屉
          </button>
          <Drawer
            open={drawerOpen}
            onClose={() => setDrawerOpen(false)}
            ariaLabel="底层抽屉"
          >
            <button type="button" onClick={() => setModalOpen(true)}>
              打开顶层弹窗
            </button>
          </Drawer>
          <Modal
            open={modalOpen}
            onClose={() => setModalOpen(false)}
            title="顶层弹窗"
          >
            <p>嵌套弹窗内容</p>
          </Modal>
        </div>
      )
    }

    render(<NestedHarness />)
    fireEvent.click(screen.getByRole('button', { name: '打开底层抽屉' }))
    expect(document.body.style.overflow).toBe('hidden')

    fireEvent.click(screen.getByRole('button', { name: '打开顶层弹窗' }))
    expect(screen.getByRole('dialog', { name: '顶层弹窗' })).toBeInTheDocument()
    expect(document.body.style.overflow).toBe('hidden')

    // First Escape closes only the topmost modal; drawer stays open and body stays locked
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(
      screen.queryByRole('dialog', { name: '顶层弹窗' }),
    ).not.toBeInTheDocument()
    expect(screen.getByRole('dialog', { name: '底层抽屉' })).toBeInTheDocument()
    expect(document.body.style.overflow).toBe('hidden')

    // Second Escape closes the drawer and unlocks body scroll
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(
      screen.queryByRole('dialog', { name: '底层抽屉' }),
    ).not.toBeInTheDocument()
    expect(document.body.style.overflow).toBe('')
  })
})
