export const SYSTEM_TIME_ZONE = 'Asia/Shanghai'

const hasExplicitZone = /(?:Z|[+-]\d{2}:?\d{2})$/i

export function parseUtcDate(value: string | number | Date): Date {
  if (value instanceof Date) return value
  if (typeof value === 'number') return new Date(value)
  const normalized = hasExplicitZone.test(value) ? value : `${value}Z`
  return new Date(normalized)
}

export function formatShanghaiDateTime(value: string | number | Date): string {
  const date = parseUtcDate(value)
  if (Number.isNaN(date.getTime())) return '—'
  return new Intl.DateTimeFormat('zh-CN', {
    timeZone: SYSTEM_TIME_ZONE,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hourCycle: 'h23',
  }).format(date)
}

export function formatShanghaiDateTimeInput(
  value: string | number | Date | null | undefined,
): string {
  if (value == null || value === '') return ''
  const date = parseUtcDate(value)
  if (Number.isNaN(date.getTime())) return ''
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: SYSTEM_TIME_ZONE,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(date)
  const get = (type: string) =>
    parts.find((part) => part.type === type)?.value ?? ''
  const year = get('year')
  const month = get('month')
  const day = get('day')
  const hour = get('hour')
  const minute = get('minute')
  if (!year || !month || !day || !hour || !minute) return ''
  return `${year}-${month}-${day}T${hour}:${minute}`
}

const shanghaiInputPattern =
  /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?$/

export function parseShanghaiDateTimeInput(
  value: string | null | undefined,
): string | null {
  if (!value) return null
  const trimmed = value.trim()
  if (!trimmed) return null
  const match = shanghaiInputPattern.exec(trimmed)
  if (!match) return null
  const [, year, month, day, hour, minute, second = '00'] = match
  const date = new Date(
    `${year}-${month}-${day}T${hour}:${minute}:${second}+08:00`,
  )
  if (Number.isNaN(date.getTime())) return null
  if (
    formatShanghaiDateTimeInput(date) !==
    `${year}-${month}-${day}T${hour}:${minute}`
  ) {
    return null
  }
  return date.toISOString()
}

export function formatUtcTimeShort(
  value: string | number | Date | null | undefined,
): string {
  if (value == null || value === '') return ''
  const date = parseUtcDate(value)
  if (Number.isNaN(date.getTime())) return ''
  const hour = String(date.getUTCHours()).padStart(2, '0')
  const minute = String(date.getUTCMinutes()).padStart(2, '0')
  return `${hour}:${minute}`
}

export function formatShanghaiDate(value: string | number | Date): string {
  const date = parseUtcDate(value)
  if (Number.isNaN(date.getTime())) return '—'
  return new Intl.DateTimeFormat('zh-CN', {
    timeZone: SYSTEM_TIME_ZONE,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(date)
}

export function shanghaiDateOffset(days: number): string {
  const shanghaiToday = new Intl.DateTimeFormat('en-CA', {
    timeZone: SYSTEM_TIME_ZONE,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(new Date())
  const date = new Date(`${shanghaiToday}T00:00:00Z`)
  date.setUTCDate(date.getUTCDate() + days)
  return date.toISOString().slice(0, 10)
}

export function formatShanghaiChartTick(unixSeconds: number): string {
  const date = new Date(unixSeconds * 1000)
  return new Intl.DateTimeFormat('zh-CN', {
    timeZone: SYSTEM_TIME_ZONE,
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).format(date)
}

/** Daily bars are stamped at New York midnight; label them by their US trading date. */
export function formatTradingDate(
  unixSeconds: number,
  withYear = true,
): string {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'America/New_York',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).formatToParts(new Date(unixSeconds * 1000))
  const get = (type: string) =>
    parts.find((part) => part.type === type)?.value ?? ''
  return withYear
    ? `${get('year')}/${get('month')}/${get('day')}`
    : `${get('month')}/${get('day')}`
}
