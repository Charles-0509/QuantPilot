import { useRef, type ReactNode, type RefObject } from 'react'
import { createPortal } from 'react-dom'
import { useFocusTrap } from './useFocusTrap'

export type DrawerProps = {
  open: boolean
  onClose: () => void
  side?: 'left' | 'right'
  id?: string
  ariaLabel?: string
  ariaLabelledBy?: string
  dismissible?: boolean
  initialFocusRef?: RefObject<HTMLElement | null>
  returnFocusRef?: RefObject<HTMLElement | null>
  backdropClassName?: string
  panelClassName?: string
  children: ReactNode
}

export default function Drawer({
  open,
  onClose,
  side = 'right',
  id,
  ariaLabel,
  ariaLabelledBy,
  dismissible = true,
  initialFocusRef,
  returnFocusRef,
  backdropClassName,
  panelClassName,
  children,
}: DrawerProps) {
  const panelRef = useRef<HTMLElement>(null)

  useFocusTrap({
    open,
    containerRef: panelRef,
    onClose,
    dismissible,
    initialFocusRef,
    returnFocusRef,
  })

  if (!open) return null

  const backdropClass = [
    'drawer-backdrop',
    `drawer-backdrop--${side}`,
    backdropClassName,
  ]
    .filter(Boolean)
    .join(' ')

  const panelClass = ['drawer-panel', `drawer-panel--${side}`, panelClassName]
    .filter(Boolean)
    .join(' ')

  return createPortal(
    <div
      className={backdropClass}
      role="presentation"
      onClick={(event) => {
        if (event.target === event.currentTarget && dismissible) {
          onClose()
        }
      }}
    >
      <aside
        ref={panelRef}
        id={id}
        className={panelClass}
        role="dialog"
        aria-modal="true"
        aria-label={ariaLabel}
        aria-labelledby={ariaLabelledBy}
        tabIndex={-1}
      >
        {children}
      </aside>
    </div>,
    document.body,
  )
}
