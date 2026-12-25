import type { QueryClient } from '@tanstack/react-query'

export const MARKET_DATA_REMOVE_KEYS = [
  'bars',
  'watch-quotes',
  'market-detail',
  'performance',
] as const

export const MARKET_DATA_INVALIDATE_KEYS = [
  'market-data-info',
  'broker-config',
  'connection',
] as const

export const BROKER_REMOVE_KEYS = [
  'dashboard',
  'portfolio',
  ...MARKET_DATA_REMOVE_KEYS,
  'risk-actions',
  'signals',
  'engine',
] as const

export const BROKER_INVALIDATE_KEYS = [
  'broker-config',
  'connection-config',
  'connection',
  'dashboard',
  'engine',
  'risk-settings',
  'bars',
  'signals',
  'market-data-info',
] as const

function resetQueries(
  client: QueryClient,
  removeKeys: readonly string[],
  invalidateKeys: readonly string[],
) {
  for (const key of removeKeys) {
    client.removeQueries({ queryKey: [key] })
  }
  for (const key of invalidateKeys) {
    client.invalidateQueries({ queryKey: [key] })
  }
}

export function resetMarketDataQueries(client: QueryClient) {
  resetQueries(client, MARKET_DATA_REMOVE_KEYS, MARKET_DATA_INVALIDATE_KEYS)
}

export function resetBrokerQueries(client: QueryClient) {
  resetQueries(client, BROKER_REMOVE_KEYS, BROKER_INVALIDATE_KEYS)
}
