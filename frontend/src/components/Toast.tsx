import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type PropsWithChildren,
} from 'react'
import { createPortal } from 'react-dom'
import { AlertCircle, CheckCircle2, Info, X } from 'lucide-react'
import {
  ToastContext,
  type ToastContextValue,
  type ToastItem,
  type ToastTone,
} from './toastContext'

export function ToastProvider({ children }: PropsWithChildren) {
  const [toasts, setToasts] = useState<ToastItem[]>([])
  const nextIdRef = useRef(1)
  const timersRef = useRef<Map<number, number>>(new Map())

  const dismissToast = useCallback((id: number) => {
    const timer = timersRef.current.get(id)
    if (timer !== undefined) {
      window.clearTimeout(timer)
      timersRef.current.delete(id)
    }
    setToasts((prev) => prev.filter((item) => item.id !== id))
  }, [])

  const showToast = useCallback(
    (message: string, tone: ToastTone = 'info', durationMs?: number) => {
      const id = nextIdRef.current++
      const timeout = durationMs ?? (tone === 'error' ? 6000 : 4000)
      setToasts((prev) => [...prev.slice(-3), { id, tone, message }])
      if (timeout > 0) {
        const timer = window.setTimeout(() => {
          timersRef.current.delete(id)
          setToasts((prev) => prev.filter((item) => item.id !== id))
        }, timeout)
        timersRef.current.set(id, timer)
      }
      return id
    },
    [],
  )

  useEffect(() => {
    const timers = timersRef.current
    return () => {
      timers.forEach((timer) => window.clearTimeout(timer))
      timers.clear()
    }
  }, [])

  const value = useMemo<ToastContextValue>(
    () => ({
      showToast,
      success: (message, durationMs) =>
        showToast(message, 'success', durationMs),
      error: (message, durationMs) => showToast(message, 'error', durationMs),
      info: (message, durationMs) => showToast(message, 'info', durationMs),
      dismissToast,
    }),
    [showToast, dismissToast],
  )

  const viewport =
    toasts.length > 0 ? (
      <div
        className="toast-viewport"
        aria-live="polite"
        aria-relevant="additions removals"
      >
        {toasts.map((toast) => (
          <div
            key={toast.id}
            className={`toast-item toast-${toast.tone}`}
            role={toast.tone === 'error' ? 'alert' : 'status'}
          >
            <span className="toast-icon" aria-hidden="true">
              {toast.tone === 'error' ? (
                <AlertCircle size={16} />
              ) : toast.tone === 'success' ? (
                <CheckCircle2 size={16} />
              ) : (
                <Info size={16} />
              )}
            </span>
            <p className="toast-message">{toast.message}</p>
            <button
              type="button"
              className="toast-close"
              aria-label="关闭提示"
              onClick={() => dismissToast(toast.id)}
            >
              <X size={14} />
            </button>
          </div>
        ))}
      </div>
    ) : null

  return (
    <ToastContext.Provider value={value}>
      {children}
      {viewport && typeof document !== 'undefined'
        ? createPortal(viewport, document.body)
        : viewport}
    </ToastContext.Provider>
  )
}
