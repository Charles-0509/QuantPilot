import { createContext, useContext } from 'react'

export type WsConnectionState = 'connected' | 'reconnecting' | 'disconnected'

export const WsStatusContext = createContext<WsConnectionState>('disconnected')
export const WsReconnectContext = createContext<() => void>(() => {})

export function useWsStatus() {
  return useContext(WsStatusContext)
}

export function useWsReconnect() {
  return useContext(WsReconnectContext)
}
