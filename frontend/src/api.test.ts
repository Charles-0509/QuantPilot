import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from './api'

describe('api client authentication transport', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    document.cookie = 'quantpilot_csrf=; Max-Age=0; Path=/'
  })

  it('sends cookies and mirrors the CSRF cookie on writes', async () => {
    document.cookie = 'quantpilot_csrf=csrf-value; Path=/'
    const fetchMock = vi.spyOn(window, 'fetch').mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ saved: true }),
    } as Response)

    await api('/api/risk-settings', { method: 'PUT', body: '{}' })
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/risk-settings',
      expect.objectContaining({
        credentials: 'include',
        headers: expect.objectContaining({ 'X-CSRF-Token': 'csrf-value' }),
      }),
    )
  })

  it('does not attach CSRF to safe reads', async () => {
    document.cookie = 'quantpilot_csrf=csrf-value; Path=/'
    const fetchMock = vi.spyOn(window, 'fetch').mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ ok: true }),
    } as Response)

    await api('/api/account')
    const headers = fetchMock.mock.calls[0][1]?.headers as Record<
      string,
      string
    >
    expect(headers['X-CSRF-Token']).toBeUndefined()
  })
})

describe('api client error formatting', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('formats FastAPI validation error array with field location and translated message', async () => {
    vi.spyOn(window, 'fetch').mockResolvedValue({
      ok: false,
      status: 422,
      json: async () => ({
        detail: [
          {
            loc: ['body', 'definition', 'symbols'],
            msg: 'Field required',
            type: 'missing',
          },
          {
            loc: ['body', 'definition', 'risk', 'max_positions'],
            msg: 'Input should be less than or equal to 30',
            type: 'less_than_equal',
          },
        ],
      }),
    } as Response)

    await expect(
      api('/api/strategies', { method: 'POST', body: '{}' }),
    ).rejects.toThrow('股票池: 不能为空；最大持仓只数: 数值必须小于或等于 30')
  })

  it('formats string detail correctly', async () => {
    vi.spyOn(window, 'fetch').mockResolvedValue({
      ok: false,
      status: 409,
      json: async () => ({ detail: '该策略仍有持仓，暂不能修改' }),
    } as Response)

    await expect(
      api('/api/strategies/test', { method: 'PUT', body: '{}' }),
    ).rejects.toThrow('该策略仍有持仓，暂不能修改')
  })

  it('attaches a default 95s timeout signal for POST /api/ai/strategy-draft and respects caller signal', async () => {
    const fetchMock = vi.spyOn(window, 'fetch').mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ definition: {} }),
    } as Response)

    await api('/api/ai/strategy-draft', { method: 'POST', body: '{}' })
    const defaultSignal = fetchMock.mock.calls[0][1]?.signal
    expect(defaultSignal).toBeInstanceOf(AbortSignal)

    const controller = new AbortController()
    await api('/api/ai/strategy-draft', {
      method: 'POST',
      body: '{}',
      signal: controller.signal,
    })
    expect(fetchMock.mock.calls[1][1]?.signal).toBe(controller.signal)
  })
})
