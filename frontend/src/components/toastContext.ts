import { createContext, useContext } from 'react'

export type ToastTone = 'success' | 'error' | 'info'

export interface ToastItem {
  id: number
  tone: ToastTone
  message: string
}

export interface ToastContextValue {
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

export const ToastContext = createContext<ToastContextValue>(noopContext)

export function useToast() {
  return useContext(ToastContext)
}
