import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, describe, expect, it, vi } from 'vitest'
import AiSettingsPanel from './AiSettingsPanel'

const { api } = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../api', () => ({ api }))
afterEach(() => {
  cleanup()
  api.mockReset()
})

describe('AI settings', () => {
  it('fills an Anthropic preset and tests the typed values before saving', async () => {
    api.mockImplementation((path: string) =>
      Promise.resolve(
        path === '/api/ai/test'
          ? { ok: true, reply: '连接成功' }
          : {
              configured: false,
              provider: 'openai',
              base_url: '',
              model: '',
              updated_at: null,
            },
      ),
    )
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <QueryClientProvider client={client}>
        <AiSettingsPanel />
      </QueryClientProvider>,
    )
    fireEvent.click(await screen.findByText('Anthropic (Claude)'))
    fireEvent.change(document.querySelector('input[type="password"]')!, {
      target: { value: 'sk-ant' },
    })
    fireEvent.click(screen.getByText('测试连接'))
    const replyCallout = await screen.findByText(/连接成功，模型回复/)
    expect(replyCallout).toBeInTheDocument()
    expect(replyCallout).toHaveClass('success-callout')
    expect(replyCallout).not.toHaveClass('warning-callout')
    expect(replyCallout.style.color).toBe('')
    const [, init] = api.mock.calls.find(([path]) => path === '/api/ai/test')!
    expect(JSON.parse(init.body)).toEqual({
      provider: 'anthropic',
      base_url: 'https://api.anthropic.com',
      model: 'claude-sonnet-4-5',
      api_key: 'sk-ant',
    })
    expect(
      api.mock.calls.some(
        ([path, options]) =>
          path === '/api/ai/settings' && options?.method === 'PUT',
      ),
    ).toBe(false)
  })

  it('styles delete as danger, guards DELETE behind ConfirmDialog with provider/model, and handles pending/error states', async () => {
    let settleDelete!: (ok: boolean) => void
    api.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/ai/settings' && !init) {
        return Promise.resolve({
          configured: true,
          provider: 'anthropic',
          base_url: 'https://api.anthropic.com',
          model: 'claude-sonnet-4-5',
          updated_at: '2026-07-10T00:00:00Z',
        })
      }
      if (path === '/api/ai/settings' && init?.method === 'DELETE') {
        return new Promise((resolve, reject) => {
          settleDelete = (ok: boolean) =>
            ok
              ? resolve({
                  configured: false,
                  provider: 'openai',
                  base_url: '',
                  model: '',
                  updated_at: null,
                })
              : reject(new Error('删除配置失败：服务器繁忙'))
        })
      }
      return Promise.resolve({})
    })

    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <QueryClientProvider client={client}>
        <AiSettingsPanel />
      </QueryClientProvider>,
    )

    const deleteButton = await screen.findByRole('button', { name: '删除配置' })
    expect(deleteButton).toHaveClass('button-danger')
    expect(deleteButton).not.toHaveClass('button-ghost')

    fireEvent.click(deleteButton)
    const dialog = screen.getByRole('dialog', { name: '确认删除 AI 配置' })
    expect(within(dialog).getByText('Anthropic (Claude)')).toBeInTheDocument()
    expect(within(dialog).getByText('claude-sonnet-4-5')).toBeInTheDocument()
    expect(
      api.mock.calls.some(
        ([path, init]) =>
          path === '/api/ai/settings' && init?.method === 'DELETE',
      ),
    ).toBe(false)

    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(
      api.mock.calls.some(
        ([path, init]) =>
          path === '/api/ai/settings' && init?.method === 'DELETE',
      ),
    ).toBe(false)

    fireEvent.click(deleteButton)
    const openDialog = screen.getByRole('dialog', { name: '确认删除 AI 配置' })
    fireEvent.click(
      within(openDialog).getByRole('button', { name: '确认删除' }),
    )

    await waitFor(() =>
      expect(
        within(openDialog).getByRole('button', { name: '取消' }),
      ).toBeDisabled(),
    )
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(
      screen.getByRole('dialog', { name: '确认删除 AI 配置' }),
    ).toBeInTheDocument()

    settleDelete(false)
    expect(await within(openDialog).findByRole('alert')).toHaveTextContent(
      '删除配置失败：服务器繁忙',
    )

    fireEvent.click(
      within(openDialog).getByRole('button', { name: '确认删除' }),
    )
    await waitFor(() =>
      expect(
        within(openDialog).getByRole('button', { name: '取消' }),
      ).toBeDisabled(),
    )
    settleDelete(true)
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    )
    expect(
      api.mock.calls.filter(
        ([path, init]) =>
          path === '/api/ai/settings' && init?.method === 'DELETE',
      ),
    ).toHaveLength(2)
  })
  it('preserves unsaved provider, baseUrl, and model across ai-settings refetches and supports reload/keep actions', async () => {
    let serverSettings = {
      configured: true,
      provider: 'openai' as const,
      base_url: 'https://api.openai.com/v1',
      model: 'gpt-4.1-mini',
      updated_at: '2026-07-10T00:00:00Z',
    }
    api.mockImplementation((path: string) => {
      if (path === '/api/ai/settings') {
        return Promise.resolve({ ...serverSettings })
      }
      return Promise.resolve({})
    })

    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <QueryClientProvider client={client}>
        <AiSettingsPanel />
      </QueryClientProvider>,
    )

    const baseUrlInput = await screen.findByDisplayValue(
      'https://api.openai.com/v1',
    )
    const modelInput = screen.getByDisplayValue('gpt-4.1-mini')
    const providerSelect = screen.getByLabelText('接口类型')

    // User edits provider, baseUrl, and model
    fireEvent.change(providerSelect, { target: { value: 'anthropic' } })
    fireEvent.change(baseUrlInput, {
      target: { value: 'https://custom.anthropic.local' },
    })
    fireEvent.change(modelInput, { target: { value: 'claude-opus-4' } })

    // Refetch with identical server data: preserves edits and does not show banner
    await client.refetchQueries({ queryKey: ['ai-settings'] })
    expect(providerSelect).toHaveValue('anthropic')
    expect(baseUrlInput).toHaveValue('https://custom.anthropic.local')
    expect(modelInput).toHaveValue('claude-opus-4')
    expect(
      screen.queryByText(/服务器数据已更新，当前保留未保存草稿/),
    ).not.toBeInTheDocument()

    // Refetch with updated server data: preserves edits and shows warning banner
    serverSettings = {
      ...serverSettings,
      model: 'gpt-4.1',
      updated_at: '2026-07-10T01:00:00Z',
    }
    await client.refetchQueries({ queryKey: ['ai-settings'] })
    expect(
      await screen.findByText(/服务器数据已更新，当前保留未保存草稿/),
    ).toBeInTheDocument()
    expect(providerSelect).toHaveValue('anthropic')
    expect(baseUrlInput).toHaveValue('https://custom.anthropic.local')
    expect(modelInput).toHaveValue('claude-opus-4')

    // Clicking reload applies latest server data
    fireEvent.click(screen.getByRole('button', { name: '加载最新数据' }))
    expect(await screen.findByDisplayValue('gpt-4.1')).toBeInTheDocument()
    expect(providerSelect).toHaveValue('openai')
    expect(baseUrlInput).toHaveValue('https://api.openai.com/v1')
  })
})
