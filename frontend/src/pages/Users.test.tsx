import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Users from './Users'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({
  api,
  ApiError: class ApiError extends Error {},
  formatTime: () => '2026/7/10 12:00:00',
}))

const admin = {
  id: 1,
  username: 'admin',
  role: 'admin',
  is_active: true,
  alpaca_configured: true,
  created_at: '2026-07-10T00:00:00Z',
  last_login_at: null,
}

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <QueryClientProvider client={client}>
      <Users />
    </QueryClientProvider>,
  )
}

describe('Users', () => {
  afterEach(cleanup)
  beforeEach(() => {
    api.mockReset()
    api.mockImplementation((path: string) => {
      if (path === '/api/auth/me') return Promise.resolve(admin)
      if (path === '/api/users') return Promise.resolve([admin])
      return Promise.resolve({})
    })
  })

  it('lets an administrator create a user without exposing Alpaca credentials', async () => {
    renderPage()
    await screen.findByRole('heading', { name: '用户管理' })
    fireEvent.change(screen.getByLabelText('新用户名'), {
      target: { value: 'trader-two' },
    })
    fireEvent.change(screen.getByLabelText('初始密码'), {
      target: { value: 'second-user-password' },
    })
    fireEvent.click(screen.getByRole('button', { name: '创建独立账户' }))

    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/users',
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({
            username: 'trader-two',
            password: 'second-user-password',
            role: 'user',
          }),
        }),
      ),
    )
    expect(screen.queryByText('second-user-password')).not.toBeInTheDocument()
  })

  it('does not request the user directory for an ordinary user', async () => {
    api.mockImplementation((path: string) => {
      if (path === '/api/auth/me')
        return Promise.resolve({ ...admin, id: 2, role: 'user' })
      return Promise.reject(new Error(`unexpected ${path}`))
    })
    renderPage()
    expect(
      await screen.findByText('仅管理员可以创建和管理 QuantPilot 用户。'),
    ).toBeInTheDocument()
    expect(api).toHaveBeenCalledTimes(1)
  })

  it('opens password reset inside shared Modal with Tab focus trap and Escape dismissal', async () => {
    const trader = {
      ...admin,
      id: 2,
      username: 'trader-two',
      role: 'user' as const,
    }
    api.mockImplementation((path: string) => {
      if (path === '/api/auth/me') return Promise.resolve(admin)
      if (path === '/api/users') return Promise.resolve([admin, trader])
      return Promise.resolve({})
    })
    renderPage()
    await screen.findByText('trader-two')
    const resetButtons = screen.getAllByRole('button', { name: '重置密码' })
    const trigger = resetButtons[1]
    trigger.focus()
    fireEvent.click(trigger)

    const dialog = screen.getByRole('dialog', {
      name: '重置 trader-two 的密码',
    })
    expect(dialog).toHaveAttribute('aria-modal', 'true')
    const input = screen.getByLabelText('重置后的密码')
    expect(input).toHaveFocus()

    const closeBtn = screen.getByRole('button', { name: '关闭弹窗' })
    const confirmBtn = screen.getByRole('button', { name: '确认重置' })
    confirmBtn.focus()
    fireEvent.keyDown(document, { key: 'Tab' })
    expect(closeBtn).toHaveFocus()

    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(trigger).toHaveFocus()
  })

  it('displays retryable ErrorPanel instead of 0 users when /api/users fails', async () => {
    let calls = 0
    api.mockImplementation((path: string) => {
      if (path === '/api/auth/me') return Promise.resolve(admin)
      if (path === '/api/users') {
        calls += 1
        if (calls === 1) return Promise.reject(new Error('用户接口 500'))
        return Promise.resolve([admin])
      }
      return Promise.resolve({})
    })

    renderPage()
    expect(await screen.findByText('暂时无法加载用户目录')).toBeInTheDocument()
    expect(screen.getByText('用户接口 500')).toBeInTheDocument()
    expect(screen.queryByText('0 个 QuantPilot 用户')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '重试' }))
    expect(await screen.findByText('1 个 QuantPilot 用户')).toBeInTheDocument()
  })
})
