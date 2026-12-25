import type { PortfolioSnapshot } from '../types'

export function portfolioReady(snapshot?: PortfolioSnapshot) {
  return snapshot?.status === 'ok' && Boolean(snapshot.account)
}

export function isUnconfiguredSnapshot(snapshot?: PortfolioSnapshot) {
  return (
    snapshot?.status === 'unavailable' &&
    (snapshot.errors || []).some((message) => message.includes('未配置'))
  )
}
