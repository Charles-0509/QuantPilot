import type { CSSProperties } from 'react'
import { AlertTriangle } from 'lucide-react'
import { Button, Callout } from './UI'

export default function RemoteUpdateBanner({
  onReload,
  onKeepDraft,
  message = '服务器数据已更新，当前保留未保存草稿。您可以加载最新数据或继续保留本地修改。',
  style,
}: {
  onReload: () => void
  onKeepDraft: () => void
  message?: string
  style?: CSSProperties
}) {
  return (
    <Callout
      variant="warning"
      role="alert"
      className="remote-update-banner"
      style={style}
    >
      <div className="remote-update-message">
        <AlertTriangle size={16} className="remote-update-icon" />
        <span>{message}</span>
      </div>
      <div className="remote-update-actions">
        <Button
          type="button"
          variant="ghost"
          className="button-warning-outline"
          onClick={onReload}
        >
          加载最新数据
        </Button>
        <Button type="button" variant="ghost" onClick={onKeepDraft}>
          保留当前草稿
        </Button>
      </div>
    </Callout>
  )
}
