import { useCallback, useEffect, useRef } from 'react'

export interface UseUnsavedChangesGuardOptions {
  isDirty: boolean
  title?: string
  description?: string
  confirmLabel?: string
  cancelLabel?: string
}

export interface UnsavedChangesDialogProps {
  isDirty: boolean
  consumeBypass: () => boolean
  title: string
  description: string
  confirmLabel: string
  cancelLabel: string
}

export interface UseUnsavedChangesGuardResult {
  allowNextNavigation: () => void
  dialogProps: UnsavedChangesDialogProps
}

const DEFAULT_TITLE = '确认离开当前页面'
const DEFAULT_DESCRIPTION =
  '当前有未保存的修改，离开页面将丢失这些更改。确定要放弃修改并继续吗？'

export function useUnsavedChangesGuard({
  isDirty,
  title = DEFAULT_TITLE,
  description = DEFAULT_DESCRIPTION,
  confirmLabel = '放弃更改',
  cancelLabel = '继续编辑',
}: UseUnsavedChangesGuardOptions): UseUnsavedChangesGuardResult {
  const bypassRef = useRef(false)

  useEffect(() => {
    if (!isDirty) {
      bypassRef.current = false
      return
    }
    const handleBeforeUnload = (event: BeforeUnloadEvent) => {
      if (bypassRef.current) return
      event.preventDefault()
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', handleBeforeUnload)
    return () => window.removeEventListener('beforeunload', handleBeforeUnload)
  }, [isDirty])

  const allowNextNavigation = useCallback(() => {
    bypassRef.current = true
  }, [])

  const consumeBypass = useCallback(() => {
    if (bypassRef.current) {
      bypassRef.current = false
      return true
    }
    return false
  }, [])

  return {
    allowNextNavigation,
    dialogProps: {
      isDirty,
      consumeBypass,
      title,
      description,
      confirmLabel,
      cancelLabel,
    },
  }
}
