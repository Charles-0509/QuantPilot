import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type PropsWithChildren } from 'react'
import { AlertCircle, CheckCircle2, Info, X } from 'lucide-react'

export type ToastTone = 'success' | 'error' | 'info'

export interface ToastItem {
  id: number
  tone: ToastTone
  message: string
}

interface ToastContextValue {
  showToast: (message: string, tone?: ToastTone, durationMs?: number) => number
  success: (message: string, durationMs?: number) => number
  error: (message: string, durationMs?: number) => number
  info: (message: string, durationMs?: number) => number
  dismissToast: (id: number) => void
}

const noopContext: ToastContextValue = {
  showToast: () => 0,
  success: () => 0,
  error: () => 0,
  info: () => 0,
  dismissToast: () => {},
}

const ToastContext = createContext<ToastContextValue>(noopContext)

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

  const showToast = useCallback((message: string, tone: ToastTone = 'info', durationMs?: number) => {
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
  }, [])

  useEffect(() => {
    return () => {
      timersRef.current.forEach((timer) => window.clearTimeout(timer))
      timersRef.current.clear()
    }
  }, [])

  const value = useMemo<ToastContextValue>(() => ({
    showToast,
    success: (message, durationMs) => showToast(message, 'success', durationMs),
    error: (message, durationMs) => showToast(message, 'error', durationMs),
    info: (message, durationMs) => showToast(message, 'info', durationMs),
    dismissToast,
  }), [showToast, dismissToast])

  return (
    <ToastContext.Provider value={value}>
      {children}
      {toasts.length > 0 && (
        <div className="toast-viewport" aria-live="polite" aria-relevant="additions removals">
          {toasts.map((toast) => (
            <div
              key={toast.id}
              className={`toast-item toast-${toast.tone}`}
              role={toast.tone === 'error' ? 'alert' : 'status'}
            >
              <span className="toast-icon" aria-hidden="true">
                {toast.tone === 'error' ? <AlertCircle size={16} /> : toast.tone === 'success' ? <CheckCircle2 size={16} /> : <Info size={16} />}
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
      )}
    </ToastContext.Provider>
  )
}

export function useToast() {
  return useContext(ToastContext)
}
