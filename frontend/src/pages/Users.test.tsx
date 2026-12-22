import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Users from './Users'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({
  api,
  ApiError: class ApiError extends Error {},
  formatTime: () => '2026/7/10 12:00:00',
}))

const admin = { id: 1, username: 'admin', role: 'admin', is_active: true, alpaca_configured: true, created_at: '2026-07-10T00:00:00Z', last_login_at: null }
const trader = { id: 2, username: 'trader-two', role: 'user', is_active: true, alpaca_configured: false, created_at: '2026-07-10T00:00:00Z', last_login_at: null }

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={client}><Users /></QueryClientProvider>)
}

describe('Users', () => {
  afterEach(cleanup)

  beforeEach(() => {
    api.mockReset()
    api.mockImplementation((path: string) => {
      if (path === '/api/auth/me') return Promise.resolve(admin)
      if (path === '/api/users') return Promise.resolve([admin, trader])
      return Promise.resolve({})
    })
  })

  it('lets an administrator create a user without exposing Alpaca credentials', async () => {
    renderPage()
    await screen.findByRole('heading', { name: '用户管理' })
    fireEvent.change(screen.getByLabelText('新用户名'), { target: { value: 'trader-two' } })
    fireEvent.change(screen.getByLabelText('初始密码'), { target: { value: 'second-user-password' } })
    fireEvent.click(screen.getByRole('button', { name: '创建独立账户' }))

    await waitFor(() => expect(api).toHaveBeenCalledWith('/api/users', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ username: 'trader-two', password: 'second-user-password', role: 'user' }),
    })))
    expect(screen.queryByText('second-user-password')).not.toBeInTheDocument()
  })

  it('does not request the user directory for an ordinary user', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/auth/me') return Promise.resolve({ ...admin, id: 2, role: 'user' })
      return Promise.reject(new Error(`unexpected ${path}`))
    })
    renderPage()
    expect(await screen.findByText('仅管理员可以创建和管理 QuantPilot 用户。')).toBeInTheDocument()
    expect(api).toHaveBeenCalledTimes(1)
  })

  it('traps Tab focus and closes the password reset modal on Escape with focus restoration', async () => {
    renderPage()
    await screen.findByRole('heading', { name: '用户管理' })

    const resetButtons = screen.getAllByRole('button', { name: /重置密码/ })
    const traderResetButton = resetButtons.find((button) => !(button as HTMLButtonElement).disabled)!
    traderResetButton.focus()
    fireEvent.click(traderResetButton)

    const dialog = screen.getByRole('dialog', { name: '重置 trader-two 的密码' })
    const passwordInput = screen.getByLabelText('重置后的密码')
    const cancelButton = screen.getByRole('button', { name: '取消' })

    expect(document.activeElement).toBe(passwordInput)

    // Shift+Tab from first focusable element wraps to last focusable element
    fireEvent.keyDown(dialog, { key: 'Tab', shiftKey: true })
    expect(document.activeElement).toBe(cancelButton)

    // Tab from last focusable element wraps back to first
    fireEvent.keyDown(dialog, { key: 'Tab' })
    expect(document.activeElement).toBe(passwordInput)

    // Escape closes modal and restores focus to trigger button
    fireEvent.keyDown(dialog, { key: 'Escape' })
    expect(screen.queryByRole('dialog', { name: '重置 trader-two 的密码' })).not.toBeInTheDocument()
    expect(document.activeElement).toBe(traderResetButton)
  })
})
