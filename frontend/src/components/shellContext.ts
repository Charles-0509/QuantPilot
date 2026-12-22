import { createContext, useContext } from 'react'

export type WsConnectionState = 'connected' | 'reconnecting' | 'disconnected'

export const WsStatusContext = createContext<WsConnectionState>('disconnected')

export function useWsStatus() {
  return useContext(WsStatusContext)
}
