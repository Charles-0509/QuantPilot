import { ShieldAlert } from 'lucide-react'
import { Callout } from './UI'
import { formatBrokerLabel, useTradingMode } from './shellContext'

export default function LiveAccountBanner({
  isLive,
  broker,
  accountId,
}: {
  isLive?: boolean
  broker?: string | null
  accountId?: string | null
}) {
  const tradingMode = useTradingMode()
  const activeLive = isLive ?? tradingMode.isLive
  if (!activeLive) return null

  const brokerLabel = formatBrokerLabel(broker ?? tradingMode.broker)
  const resolvedAccountId = accountId ?? tradingMode.accountId
  const accountText = resolvedAccountId
    ? `${brokerLabel} 真实账户 (${resolvedAccountId})`
    : `${brokerLabel} 真实账户`

  return (
    <Callout variant="danger" className="live-account-banner" role="alert">
      <div className="live-account-banner-main">
        <ShieldAlert
          size={18}
          className="live-account-banner-icon"
          aria-hidden="true"
        />
        <span>当前连接 {accountText}，策略下单将影响真实资金。</span>
      </div>
      <span className="live-account-banner-tag">REAL CAPITAL</span>
    </Callout>
  )
}
