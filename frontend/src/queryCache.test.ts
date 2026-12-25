import { QueryClient } from '@tanstack/react-query'
import { describe, expect, it, vi } from 'vitest'
import {
  BROKER_INVALIDATE_KEYS,
  BROKER_REMOVE_KEYS,
  MARKET_DATA_INVALIDATE_KEYS,
  MARKET_DATA_REMOVE_KEYS,
  resetBrokerQueries,
  resetMarketDataQueries,
} from './queryCache'

describe('queryCache reset helpers', () => {
  it('resetMarketDataQueries removes market data keys before invalidating in exact order', () => {
    const client = new QueryClient()
    const calls: Array<{ op: 'remove' | 'invalidate'; key: unknown }> = []
    const removeSpy = vi
      .spyOn(client, 'removeQueries')
      .mockImplementation((filters) => {
        calls.push({ op: 'remove', key: filters?.queryKey })
      })
    const invalidateSpy = vi
      .spyOn(client, 'invalidateQueries')
      .mockImplementation((filters) => {
        calls.push({ op: 'invalidate', key: filters?.queryKey })
        return Promise.resolve()
      })

    resetMarketDataQueries(client)

    expect(removeSpy.mock.calls.map(([arg]) => arg)).toEqual(
      MARKET_DATA_REMOVE_KEYS.map((key) => ({ queryKey: [key] })),
    )
    expect(invalidateSpy.mock.calls.map(([arg]) => arg)).toEqual(
      MARKET_DATA_INVALIDATE_KEYS.map((key) => ({ queryKey: [key] })),
    )
    expect(calls).toEqual([
      ...MARKET_DATA_REMOVE_KEYS.map((key) => ({
        op: 'remove' as const,
        key: [key],
      })),
      ...MARKET_DATA_INVALIDATE_KEYS.map((key) => ({
        op: 'invalidate' as const,
        key: [key],
      })),
    ])
  })

  it('resetBrokerQueries removes broker keys before invalidating active keys and omits defunct keys', () => {
    const client = new QueryClient()
    const calls: Array<{ op: 'remove' | 'invalidate'; key: unknown }> = []
    const removeSpy = vi
      .spyOn(client, 'removeQueries')
      .mockImplementation((filters) => {
        calls.push({ op: 'remove', key: filters?.queryKey })
      })
    const invalidateSpy = vi
      .spyOn(client, 'invalidateQueries')
      .mockImplementation((filters) => {
        calls.push({ op: 'invalidate', key: filters?.queryKey })
        return Promise.resolve()
      })

    resetBrokerQueries(client)

    expect(removeSpy.mock.calls.map(([arg]) => arg)).toEqual(
      BROKER_REMOVE_KEYS.map((key) => ({ queryKey: [key] })),
    )
    expect(invalidateSpy.mock.calls.map(([arg]) => arg)).toEqual(
      BROKER_INVALIDATE_KEYS.map((key) => ({ queryKey: [key] })),
    )
    expect(calls).toEqual([
      ...BROKER_REMOVE_KEYS.map((key) => ({
        op: 'remove' as const,
        key: [key],
      })),
      ...BROKER_INVALIDATE_KEYS.map((key) => ({
        op: 'invalidate' as const,
        key: [key],
      })),
    ])

    for (const defunctKey of ['orders', 'positions', 'quotes']) {
      expect(removeSpy).not.toHaveBeenCalledWith({ queryKey: [defunctKey] })
      expect(invalidateSpy).not.toHaveBeenCalledWith({
        queryKey: [defunctKey],
      })
    }
  })
})
