import { useEffect, useRef, type RefObject } from 'react'

const FOCUSABLE_SELECTOR = [
  'a[href]',
  'button:not(:disabled)',
  'input:not(:disabled)',
  'select:not(:disabled)',
  'textarea:not(:disabled)',
  '[tabindex]:not([tabindex="-1"])',
].join(', ')

let activeScrollLocks = 0
let savedBodyOverflow: string | null = null
const overlayStack: symbol[] = []

export function acquireBodyScrollLock(): () => void {
  if (activeScrollLocks === 0) {
    savedBodyOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
  }
  activeScrollLocks += 1

  let released = false
  return () => {
    if (released) return
    released = true
    activeScrollLocks = Math.max(0, activeScrollLocks - 1)
    if (activeScrollLocks === 0) {
      document.body.style.overflow = savedBodyOverflow ?? ''
      savedBodyOverflow = null
    }
  }
}

export function useBodyScrollLock(locked: boolean) {
  useEffect(() => {
    if (!locked) return
    return acquireBodyScrollLock()
  }, [locked])
}

export type UseFocusTrapOptions = {
  open: boolean
  containerRef: RefObject<HTMLElement | null>
  onClose?: () => void
  dismissible?: boolean
  initialFocusRef?: RefObject<HTMLElement | null>
  returnFocusRef?: RefObject<HTMLElement | null>
  lockScroll?: boolean
}

export function useFocusTrap({
  open,
  containerRef,
  onClose,
  dismissible = true,
  initialFocusRef,
  returnFocusRef,
  lockScroll = true,
}: UseFocusTrapOptions) {
  const previousFocusRef = useRef<HTMLElement | null>(null)
  const wasOpenRef = useRef(false)
  const onCloseRef = useRef(onClose)
  const returnFocusRefLatest = useRef(returnFocusRef)
  const overlayTokenRef = useRef<symbol | null>(null)

  useEffect(() => {
    onCloseRef.current = onClose
  }, [onClose])

  useEffect(() => {
    returnFocusRefLatest.current = returnFocusRef
  }, [returnFocusRef])

  useBodyScrollLock(open && lockScroll)

  useEffect(() => {
    const restoreFocus = () => {
      const previous = previousFocusRef.current
      previousFocusRef.current = null
      const fallback = returnFocusRefLatest.current?.current ?? null
      const target =
        previous && previous !== document.body && previous.isConnected
          ? previous
          : fallback && fallback.isConnected
            ? fallback
            : null
      target?.focus()
    }

    if (open) {
      if (!wasOpenRef.current) {
        previousFocusRef.current =
          document.activeElement instanceof HTMLElement
            ? document.activeElement
            : null
        wasOpenRef.current = true
      }

      const target =
        initialFocusRef?.current ??
        containerRef.current?.querySelector<HTMLElement>(FOCUSABLE_SELECTOR) ??
        containerRef.current
      target?.focus()
      return
    }

    if (wasOpenRef.current) {
      wasOpenRef.current = false
      restoreFocus()
    }
  }, [open, containerRef, initialFocusRef])

  useEffect(() => {
    return () => {
      if (wasOpenRef.current) {
        wasOpenRef.current = false
        const previous = previousFocusRef.current
        previousFocusRef.current = null
        const fallback = returnFocusRefLatest.current?.current ?? null
        const target =
          previous && previous !== document.body && previous.isConnected
            ? previous
            : fallback && fallback.isConnected
              ? fallback
              : null
        target?.focus()
      }
    }
  }, [])

  useEffect(() => {
    if (!open) return

    const token = Symbol('overlay')
    overlayTokenRef.current = token
    overlayStack.push(token)

    const handleKeyDown = (event: KeyboardEvent) => {
      if (overlayStack[overlayStack.length - 1] !== token) return

      if (event.key === 'Escape') {
        if (dismissible && onCloseRef.current) {
          event.preventDefault()
          onCloseRef.current()
        }
        return
      }

      if (event.key !== 'Tab') return
      const container = containerRef.current
      if (!container) return

      const focusables = Array.from(
        container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
      ).filter((el) => !el.hasAttribute('disabled') && el.tabIndex !== -1)

      if (focusables.length === 0) {
        event.preventDefault()
        container.focus()
        return
      }

      const first = focusables[0]
      const last = focusables[focusables.length - 1]
      const active = document.activeElement

      if (event.shiftKey) {
        if (
          active === first ||
          active === container ||
          !container.contains(active)
        ) {
          event.preventDefault()
          last.focus()
        }
      } else if (active === last || !container.contains(active)) {
        event.preventDefault()
        first.focus()
      }
    }

    window.addEventListener('keydown', handleKeyDown)
    return () => {
      window.removeEventListener('keydown', handleKeyDown)
      const index = overlayStack.lastIndexOf(token)
      if (index !== -1) {
        overlayStack.splice(index, 1)
      }
      if (overlayTokenRef.current === token) {
        overlayTokenRef.current = null
      }
    }
  }, [open, dismissible, containerRef])
}
