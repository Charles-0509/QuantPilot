import { useCallback, useState } from 'react'

export interface UseDirtyFormSyncOptions<TServer> {
  data: TServer | undefined
  isDirty: boolean
  resetKey?: string
  getSnapshot?: (data: TServer) => string
  onSync: (data: TServer) => void
}

export interface UseDirtyFormSyncResult<TServer> {
  hasRemoteUpdate: boolean
  reloadFromServer: () => void
  keepLocalDraft: () => void
  markSynced: (data: TServer) => void
  clearRemoteUpdate: () => void
}

function defaultSnapshot<TServer>(data: TServer): string {
  return JSON.stringify(data)
}

export function useDirtyFormSync<TServer>({
  data,
  isDirty,
  resetKey = '',
  getSnapshot = defaultSnapshot,
  onSync,
}: UseDirtyFormSyncOptions<TServer>): UseDirtyFormSyncResult<TServer> {
  const [prevResetKey, setPrevResetKey] = useState(resetKey)
  const [syncedSnapshot, setSyncedSnapshot] = useState<string | null>(null)
  const [dismissedSnapshot, setDismissedSnapshot] = useState<string | null>(
    null,
  )

  let effectiveSyncedSnapshot = syncedSnapshot
  let effectiveDismissedSnapshot = dismissedSnapshot

  if (resetKey !== prevResetKey) {
    setPrevResetKey(resetKey)
    setSyncedSnapshot(null)
    setDismissedSnapshot(null)
    effectiveSyncedSnapshot = null
    effectiveDismissedSnapshot = null
  }

  const incomingSnapshot = data !== undefined ? getSnapshot(data) : null

  if (data !== undefined && incomingSnapshot !== null) {
    if (!isDirty && incomingSnapshot !== effectiveSyncedSnapshot) {
      setSyncedSnapshot(incomingSnapshot)
      setDismissedSnapshot(null)
      effectiveSyncedSnapshot = incomingSnapshot
      effectiveDismissedSnapshot = null
      onSync(data)
    } else if (isDirty && effectiveSyncedSnapshot === null) {
      setSyncedSnapshot(incomingSnapshot)
      effectiveSyncedSnapshot = incomingSnapshot
    }
  }

  const hasRemoteUpdate = Boolean(
    isDirty &&
    data !== undefined &&
    incomingSnapshot !== null &&
    effectiveSyncedSnapshot !== null &&
    incomingSnapshot !== effectiveSyncedSnapshot &&
    incomingSnapshot !== effectiveDismissedSnapshot,
  )

  const reloadFromServer = useCallback(() => {
    if (data === undefined) return
    const snapshot = getSnapshot(data)
    setSyncedSnapshot(snapshot)
    setDismissedSnapshot(null)
    onSync(data)
  }, [data, getSnapshot, onSync])

  const keepLocalDraft = useCallback(() => {
    if (data === undefined) return
    setDismissedSnapshot(getSnapshot(data))
  }, [data, getSnapshot])

  const markSynced = useCallback(
    (saved: TServer) => {
      setSyncedSnapshot(getSnapshot(saved))
      setDismissedSnapshot(null)
    },
    [getSnapshot],
  )

  const clearRemoteUpdate = useCallback(() => {
    if (data !== undefined) {
      setSyncedSnapshot(getSnapshot(data))
    } else {
      setSyncedSnapshot(null)
    }
    setDismissedSnapshot(null)
  }, [data, getSnapshot])

  return {
    hasRemoteUpdate,
    reloadFromServer,
    keepLocalDraft,
    markSynced,
    clearRemoteUpdate,
  }
}
