import { useState } from 'react'
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react'
import {
  createMemoryRouter,
  Link,
  RouterProvider,
  useNavigate,
} from 'react-router-dom'
import { afterEach, describe, expect, it } from 'vitest'
import { useUnsavedChangesGuard } from './useUnsavedChangesGuard'
import UnsavedChangesDialog from '../components/UnsavedChangesDialog'

function GuardedFormPage() {
  const [value, setValue] = useState('')
  const navigate = useNavigate()
  const isDirty = value !== ''
  const guard = useUnsavedChangesGuard({ isDirty })

  return (
    <div>
      <h1>编辑表单</h1>
      <input
        aria-label="名称"
        value={value}
        onChange={(e) => setValue(e.target.value)}
      />
      <Link to="/other">前往其他页</Link>
      <button
        type="button"
        onClick={() => {
          guard.allowNextNavigation()
          navigate('/other')
        }}
      >
        保存并跳转
      </button>
      <UnsavedChangesDialog {...guard.dialogProps} />
    </div>
  )
}

function renderWithDataRouter(initialEntries = ['/start', '/form']) {
  const router = createMemoryRouter(
    [
      { path: '/start', element: <div>起始页</div> },
      { path: '/form', element: <GuardedFormPage /> },
      { path: '/other', element: <div>其他页面</div> },
    ],
    { initialEntries, initialIndex: initialEntries.length - 1 },
  )
  render(<RouterProvider router={router} />)
  return router
}

describe('useUnsavedChangesGuard', () => {
  afterEach(cleanup)

  it('attaches beforeunload only when dirty and blocks link/back navigation with ConfirmDialog', async () => {
    const router = renderWithDataRouter()

    // Clean: beforeunload is not prevented
    const cleanUnload = new Event('beforeunload', { cancelable: true })
    window.dispatchEvent(cleanUnload)
    expect(cleanUnload.defaultPrevented).toBe(false)

    // Edit form to become dirty
    fireEvent.change(screen.getByLabelText('名称'), {
      target: { value: '草稿内容' },
    })

    const dirtyUnload = new Event('beforeunload', { cancelable: true })
    window.dispatchEvent(dirtyUnload)
    expect(dirtyUnload.defaultPrevented).toBe(true)

    // Link click opens ConfirmDialog with Cancel focused by default
    fireEvent.click(screen.getByRole('link', { name: '前往其他页' }))
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    const cancelBtn = screen.getByRole('button', { name: '继续编辑' })
    await waitFor(() => expect(cancelBtn).toHaveFocus())

    // Escape closes modal safely without navigating
    fireEvent.keyDown(document, { key: 'Escape' })
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    )
    expect(
      screen.getByRole('heading', { name: '编辑表单' }),
    ).toBeInTheDocument()

    // Browser back action opens ConfirmDialog
    await act(async () => {
      await router.navigate(-1)
    })
    expect(await screen.findByRole('dialog')).toBeInTheDocument()

    // Confirming discard proceeds to previous page
    fireEvent.click(screen.getByRole('button', { name: '放弃更改' }))
    expect(await screen.findByText('起始页')).toBeInTheDocument()
  })

  it('allows intentional post-save navigation via allowNextNavigation without prompting', async () => {
    renderWithDataRouter()

    fireEvent.change(screen.getByLabelText('名称'), {
      target: { value: '待保存内容' },
    })
    fireEvent.click(screen.getByRole('button', { name: '保存并跳转' }))

    expect(await screen.findByText('其他页面')).toBeInTheDocument()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })
})
