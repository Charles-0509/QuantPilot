import { useId, useRef, type ReactNode, type RefObject } from 'react'
import { createPortal } from 'react-dom'
import { X } from 'lucide-react'
import { useFocusTrap } from './useFocusTrap'

export type ModalProps = {
  open: boolean
  onClose: () => void
  title: ReactNode
  subtitle?: ReactNode
  icon?: ReactNode
  headerRight?: ReactNode
  footer?: ReactNode
  tone?: 'default' | 'danger' | 'warning'
  size?: 'sm' | 'md' | 'lg'
  dismissible?: boolean
  initialFocusRef?: RefObject<HTMLElement | null>
  children: ReactNode
}

export default function Modal({
  open,
  onClose,
  title,
  subtitle,
  icon,
  headerRight,
  footer,
  tone = 'default',
  size = 'md',
  dismissible = true,
  initialFocusRef,
  children,
}: ModalProps) {
  const titleId = useId()
  const dialogRef = useRef<HTMLElement>(null)

  useFocusTrap({
    open,
    containerRef: dialogRef,
    onClose,
    dismissible,
    initialFocusRef,
  })

  if (!open) return null

  const panelClass = [
    'modal-panel',
    `modal-panel--${size}`,
    tone !== 'default' ? `modal-panel--${tone}` : '',
  ]
    .filter(Boolean)
    .join(' ')

  return createPortal(
    <div
      className="modal-backdrop"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && dismissible) {
          onClose()
        }
      }}
    >
      <section
        ref={dialogRef}
        className={panelClass}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
      >
        <header className="modal-header">
          <div className="modal-header-main">
            {icon && (
              <span className="modal-header-icon" aria-hidden="true">
                {icon}
              </span>
            )}
            <div className="modal-header-copy">
              <h2 id={titleId} className="modal-title">
                {title}
              </h2>
              {subtitle && <p className="modal-subtitle">{subtitle}</p>}
            </div>
          </div>
          <div className="modal-header-actions">
            {headerRight}
            <button
              type="button"
              className="modal-close"
              aria-label="关闭弹窗"
              disabled={!dismissible}
              onClick={() => {
                if (dismissible) onClose()
              }}
            >
              <X size={16} />
            </button>
          </div>
        </header>
        <div className="modal-body">{children}</div>
        {footer && <footer className="modal-footer">{footer}</footer>}
      </section>
    </div>,
    document.body,
  )
}
