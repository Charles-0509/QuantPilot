import type { PortfolioSnapshot } from '../types'

export function portfolioReady(snapshot?: PortfolioSnapshot) {
  return snapshot?.status === 'ok' && Boolean(snapshot.account)
}
