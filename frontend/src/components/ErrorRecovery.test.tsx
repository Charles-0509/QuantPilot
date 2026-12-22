import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes, Link } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Shell from './Shell'
import { ToastProvider } from './Toast'
import NotFound from '../pages/NotFound'
import { formatErrorMessage } from '../errors'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({ api }))

class MockWebSocket {
  onopen: (() => void) | null = null
  onmessage: ((message: MessageEvent) => void) | null = null
  onclose: ((event: CloseEvent) => void) | null = null
  close() {}
}

function setupShellMocks() {
  api.mockImplementation((path: string, init?: RequestInit) => {
    if (path === '/api/health')
      return Promise.resolve({ status: 'ok', version: '1.7.1' })
    if (path === '/api/connection') {
      return Promise.resolve({
        configured: true,
        connected: true,
        state: 'connected',
        paper: true,
        broker: 'alpaca',
        feed: 'iex',
        message: '已连接',
      })
    }
    if (path === '/api/auth/me') {
      return Promise.resolve({
        id: 1,
        username: 'admin',
        role: 'admin',
        is_active: true,
        alpaca_configured: true,
        created_at: '2026-07-15T00:00:00Z',
        last_login_at: null,
      })
    }
    if (path === '/api/auth/logout' && init?.method === 'POST') {
      return Promise.reject(new Error('服务暂时不可用'))
    }
    return Promise.resolve({})
  })
}

describe('formatErrorMessage', () => {
  it('strips raw Error prefixes and maps timeout/network messages', () => {
    expect(formatErrorMessage(new Error('Error: 数据库连接失败'))).toBe(
      '数据库连接失败',
    )
    expect(formatErrorMessage('ApiError: 策略不存在')).toBe('策略不存在')
    expect(formatErrorMessage(new Error('Failed to fetch'))).toBe(
      '网络连接失败，请检查服务连接后重试',
    )
    const timeoutErr = new Error('signal timed out')
    timeoutErr.name = 'TimeoutError'
    expect(formatErrorMessage(timeoutErr)).toBe(
      '请求超时，请检查服务连接后重试',
    )
  })
})

describe('ErrorBoundary, 404 route, and logout toast inside Shell', () => {
  beforeEach(() => {
    vi.stubGlobal('WebSocket', MockWebSocket)
    api.mockReset()
    setupShellMocks()
  })

  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('catches render errors inside Shell, supports retry, and resets on route change', async () => {
    const consoleSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    let shouldThrow = true

    function CrashingPage() {
      if (shouldThrow) throw new Error('Error: 图表模块加载失败')
      return <div>页面已恢复正常</div>
    }

    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <ToastProvider>
        <QueryClientProvider client={client}>
          <MemoryRouter initialEntries={['/crash']}>
            <Routes>
              <Route element={<Shell />}>
                <Route index element={<div>总览页内容</div>} />
                <Route path="crash" element={<CrashingPage />} />
                <Route
                  path="safe"
                  element={
                    <div>
                      安全页内容 <Link to="/crash">去异常页</Link>
                    </div>
                  }
                />
              </Route>
            </Routes>
          </MemoryRouter>
        </QueryClientProvider>
      </ToastProvider>,
    )

    expect(await screen.findByText('页面渲染异常')).toBeInTheDocument()
    expect(screen.getByText('图表模块加载失败')).toBeInTheDocument()
    expect(screen.queryByText(/Error:/)).not.toBeInTheDocument()
    // Shell navigation stays visible
    expect(screen.getByText('QUANTPILOT')).toBeInTheDocument()

    // Retry recovers when error clears
    shouldThrow = false
    fireEvent.click(screen.getByRole('button', { name: '重试' }))
    expect(await screen.findByText('页面已恢复正常')).toBeInTheDocument()

    // Throw again, then navigate home via secondary action to verify route-change reset
    shouldThrow = true
    fireEvent.click(screen.getByRole('link', { name: '总览' }))
    expect(await screen.findByText('总览页内容')).toBeInTheDocument()
    consoleSpy.mockRestore()
  })

  it('renders 404 recovery page inside Shell for unknown routes', async () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <ToastProvider>
        <QueryClientProvider client={client}>
          <MemoryRouter initialEntries={['/unknown-route']}>
            <Routes>
              <Route element={<Shell />}>
                <Route index element={<div>总览页内容</div>} />
                <Route path="*" element={<NotFound />} />
              </Route>
            </Routes>
          </MemoryRouter>
        </QueryClientProvider>
      </ToastProvider>,
    )

    expect(
      await screen.findByRole('heading', { name: '页面不存在' }),
    ).toBeInTheDocument()
    expect(screen.getByText('/unknown-route')).toBeInTheDocument()
    expect(screen.getByText('QUANTPILOT')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('link', { name: '返回总览' }))
    expect(await screen.findByText('总览页内容')).toBeInTheDocument()
  })

  it('shows an error toast when POST /api/auth/logout fails', async () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <ToastProvider>
        <QueryClientProvider client={client}>
          <MemoryRouter>
            <Routes>
              <Route element={<Shell />}>
                <Route index element={<div>控制台内容</div>} />
              </Route>
            </Routes>
          </MemoryRouter>
        </QueryClientProvider>
      </ToastProvider>,
    )

    await screen.findByText('控制台内容')
    fireEvent.click(screen.getByRole('button', { name: '退出登录' }))

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent(
        '退出登录失败，当前会话仍处于登录状态',
      )
    })

    // User can dismiss the toast manually
    fireEvent.click(screen.getByRole('button', { name: '关闭提示' }))
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })
})
