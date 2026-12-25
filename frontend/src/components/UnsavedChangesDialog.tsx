import { useContext } from 'react'
import { UNSAFE_DataRouterContext, useBlocker } from 'react-router-dom'
import ConfirmDialog from './ConfirmDialog'
import type { UnsavedChangesDialogProps } from '../hooks/useUnsavedChangesGuard'

function DataRouterUnsavedChangesDialog({
  isDirty,
  consumeBypass,
  title,
  description,
  confirmLabel,
  cancelLabel,
}: UnsavedChangesDialogProps) {
  const blocker = useBlocker(({ currentLocation, nextLocation }) => {
    if (consumeBypass()) return false
    if (!isDirty) return false
    return (
      currentLocation.pathname !== nextLocation.pathname ||
      currentLocation.search !== nextLocation.search
    )
  })

  const open = blocker.state === 'blocked'

  return (
    <ConfirmDialog
      open={open}
      onClose={() => {
        if (blocker.state === 'blocked') blocker.reset()
      }}
      onConfirm={() => {
        if (blocker.state === 'blocked') blocker.proceed()
      }}
      tier="standard"
      tone="warning"
      title={title}
      description={description}
      confirmLabel={confirmLabel}
      cancelLabel={cancelLabel}
    />
  )
}

export default function UnsavedChangesDialog(props: UnsavedChangesDialogProps) {
  const dataRouterContext = useContext(UNSAFE_DataRouterContext)
  if (!dataRouterContext) return null
  return <DataRouterUnsavedChangesDialog {...props} />
}
