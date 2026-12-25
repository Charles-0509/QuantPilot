import { act, renderHook } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { useDirtyFormSync } from './useDirtyFormSync'

type ServerRecord = {
  id: string
  name: string
  revision: number
}

describe('useDirtyFormSync', () => {
  it('syncs initial server data and clean refetches automatically', () => {
    const onSync = vi.fn()
    const initial: ServerRecord = { id: '1', name: 'v1', revision: 1 }

    const { result, rerender } = renderHook(
      ({ data, isDirty }: { data?: ServerRecord; isDirty: boolean }) =>
        useDirtyFormSync({ data, isDirty, onSync }),
      { initialProps: { data: initial, isDirty: false } },
    )

    expect(onSync).toHaveBeenCalledTimes(1)
    expect(onSync).toHaveBeenCalledWith(initial)
    expect(result.current.hasRemoteUpdate).toBe(false)

    // Same snapshot refetch does not re-sync
    rerender({ data: { ...initial }, isDirty: false })
    expect(onSync).toHaveBeenCalledTimes(1)
    expect(result.current.hasRemoteUpdate).toBe(false)

    // Different snapshot while clean auto-syncs
    const updated: ServerRecord = { id: '1', name: 'v2', revision: 2 }
    rerender({ data: updated, isDirty: false })
    expect(onSync).toHaveBeenCalledTimes(2)
    expect(onSync).toHaveBeenLastCalledWith(updated)
    expect(result.current.hasRemoteUpdate).toBe(false)
  })

  it('preserves dirty draft on refetch, surfaces hasRemoteUpdate only when snapshot differs, and supports keep/reload', () => {
    const onSync = vi.fn()
    const v1: ServerRecord = { id: '1', name: 'v1', revision: 1 }

    const { result, rerender } = renderHook(
      ({ data, isDirty }: { data?: ServerRecord; isDirty: boolean }) =>
        useDirtyFormSync({ data, isDirty, onSync }),
      { initialProps: { data: v1, isDirty: false } },
    )
    expect(onSync).toHaveBeenCalledTimes(1)

    // User edits form -> isDirty becomes true; identical refetch does not overwrite or warn
    rerender({ data: { ...v1 }, isDirty: true })
    expect(onSync).toHaveBeenCalledTimes(1)
    expect(result.current.hasRemoteUpdate).toBe(false)

    // Background refetch brings newer server version while dirty
    const v2: ServerRecord = { id: '1', name: 'v2', revision: 2 }
    rerender({ data: v2, isDirty: true })
    expect(onSync).toHaveBeenCalledTimes(1)
    expect(result.current.hasRemoteUpdate).toBe(true)

    // User keeps local draft -> banner dismisses for v2
    act(() => {
      result.current.keepLocalDraft()
    })
    expect(result.current.hasRemoteUpdate).toBe(false)
    expect(onSync).toHaveBeenCalledTimes(1)

    // Another newer server version v3 re-surfaces the banner
    const v3: ServerRecord = { id: '1', name: 'v3', revision: 3 }
    rerender({ data: v3, isDirty: true })
    expect(result.current.hasRemoteUpdate).toBe(true)

    // User explicitly reloads latest server data
    act(() => {
      result.current.reloadFromServer()
    })
    expect(onSync).toHaveBeenCalledTimes(2)
    expect(onSync).toHaveBeenLastCalledWith(v3)
    expect(result.current.hasRemoteUpdate).toBe(false)
  })

  it('clears pending remote update on markSynced and resets cleanly when resetKey changes', () => {
    const onSync = vi.fn()
    const v1: ServerRecord = { id: '1', name: 'v1', revision: 1 }
    const v2: ServerRecord = { id: '1', name: 'v2', revision: 2 }
    const other: ServerRecord = { id: '2', name: 'other', revision: 1 }

    const { result, rerender } = renderHook(
      ({
        data,
        isDirty,
        resetKey,
      }: {
        data?: ServerRecord
        isDirty: boolean
        resetKey: string
      }) => useDirtyFormSync({ data, isDirty, resetKey, onSync }),
      { initialProps: { data: v1, isDirty: false, resetKey: '1' } },
    )

    rerender({ data: v2, isDirty: true, resetKey: '1' })
    expect(result.current.hasRemoteUpdate).toBe(true)

    // Save completes with v2 -> markSynced clears banner
    act(() => {
      result.current.markSynced(v2)
    })
    expect(result.current.hasRemoteUpdate).toBe(false)

    // Switch to another entity via resetKey
    rerender({ data: other, isDirty: false, resetKey: '2' })
    expect(onSync).toHaveBeenLastCalledWith(other)
    expect(result.current.hasRemoteUpdate).toBe(false)
  })
})
