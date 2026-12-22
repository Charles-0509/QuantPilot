const RAW_ERROR_PREFIX =
  /^(?:ApiError|TypeError|RangeError|SyntaxError|ReferenceError|Error):\s*/i

export function formatErrorMessage(
  error: unknown,
  fallback = '请求失败，请稍后重试',
): string {
  if (error == null) return fallback

  if (typeof error === 'string') {
    const cleaned = error.trim().replace(RAW_ERROR_PREFIX, '').trim()
    return mapKnownNetworkMessage(cleaned) || fallback
  }

  if (error instanceof Error) {
    if (error.name === 'AbortError' || error.name === 'TimeoutError') {
      return '请求超时，请检查服务连接后重试'
    }
    const cleaned = (error.message || '')
      .trim()
      .replace(RAW_ERROR_PREFIX, '')
      .trim()
    return mapKnownNetworkMessage(cleaned) || fallback
  }

  if (
    typeof error === 'object' &&
    'message' in error &&
    typeof (error as { message?: unknown }).message === 'string'
  ) {
    const cleaned = ((error as { message: string }).message || '')
      .trim()
      .replace(RAW_ERROR_PREFIX, '')
      .trim()
    return mapKnownNetworkMessage(cleaned) || fallback
  }

  const cleaned = String(error).trim().replace(RAW_ERROR_PREFIX, '').trim()
  return mapKnownNetworkMessage(cleaned) || fallback
}

function mapKnownNetworkMessage(message: string): string {
  if (!message) return ''
  const lower = message.toLowerCase()
  if (
    lower.includes('signal timed out') ||
    lower.includes('timed out') ||
    lower.includes('timeout')
  ) {
    return '请求超时，请检查服务连接后重试'
  }
  if (
    lower === 'failed to fetch' ||
    lower.includes('networkerror') ||
    lower.includes('load failed')
  ) {
    return '网络连接失败，请检查服务连接后重试'
  }
  return message
}
