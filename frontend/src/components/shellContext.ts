import { createContext, useContext } from 'react'

export type WsConnectionState = 'connected' | 'reconnecting' | 'disconnected'

export const WsStatusContext = createContext<WsConnectionState>('disconnected')
export const WsReconnectContext = createContext<() => void>(() => {})

export function useWsStatus() {
  return useContext(WsStatusContext)
}

export function wsAwareRefetchInterval(
  wsState: WsConnectionState,
  fallbackMs: number,
  connectedMs: number | false = false,
): number | false {
  return wsState === 'connected' ? connectedMs : fallbackMs
}

export function useWsAwareRefetchInterval(
  fallbackMs: number,
  connectedMs: number | false = false,
): number | false {
  const wsState = useWsStatus()
  return wsAwareRefetchInterval(wsState, fallbackMs, connectedMs)
}

export function useWsReconnect() {
  return useContext(WsReconnectContext)
}
