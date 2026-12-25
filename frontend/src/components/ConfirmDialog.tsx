import { useId, useRef, useState, type ReactNode } from 'react'
import { AlertTriangle } from 'lucide-react'
import Modal from './Modal'
import { Badge, Button } from './UI'

export type ConfirmDialogScopeItem = {
  label: string
  value: string
}

export type ConfirmDialogProps = {
  open: boolean
  onClose: () => void
  onConfirm: () => void
  tier?: 'standard' | 'critical'
  tone?: 'danger' | 'warning' | 'default'
  title: string
  description?: ReactNode
  warningBanner?: ReactNode
  badge?: {
    label: string
    tone: 'danger' | 'warning' | 'info' | 'success' | 'neutral'
  }
  scopeItems?: ConfirmDialogScopeItem[]
  confirmPhrase?: string
  confirmPhraseLabel?: string
  confirmPhraseHint?: string
  confirmLabel?: string
  pendingLabel?: string
  cancelLabel?: string
  pending?: boolean
  error?: string | null
  details?: ReactNode
}

export default function ConfirmDialog({
  open,
  onClose,
  onConfirm,
  tier = 'standard',
  tone = tier === 'critical' ? 'danger' : 'danger',
  title,
  description,
  warningBanner,
  badge,
  scopeItems,
  confirmPhrase,
  confirmPhraseLabel,
  confirmPhraseHint = '输入匹配后才会解锁下方危险操作按钮；按 Esc 可安全退出。',
  confirmLabel = '确认',
  pendingLabel = '处理中...',
  cancelLabel = '取消',
  pending = false,
  error,
  details,
}: ConfirmDialogProps) {
  const [typedPhrase, setTypedPhrase] = useState('')
  const [prevKey, setPrevKey] = useState(`${open}:${confirmPhrase ?? ''}`)
  const inputId = useId()
  const inputRef = useRef<HTMLInputElement>(null)
  const cancelRef = useRef<HTMLButtonElement>(null)

  const currentKey = `${open}:${confirmPhrase ?? ''}`
  if (currentKey !== prevKey) {
    setPrevKey(currentKey)
    setTypedPhrase('')
  }

  const isCritical = tier === 'critical'
  const requiredPhrase = isCritical ? (confirmPhrase || '').trim() : ''
  const phraseMatches =
    !isCritical ||
    (requiredPhrase.length > 0 && typedPhrase.trim() === requiredPhrase)
  const confirmDisabled = pending || !phraseMatches
  const phraseLabel = confirmPhraseLabel || `请输入“${requiredPhrase}”以继续`

  const iconColor =
    tone === 'danger' ? '#ff5a65' : tone === 'warning' ? '#f2bd5c' : '#3df6de'
  const calloutClass =
    tone === 'warning'
      ? 'warning-callout modal-impact-box'
      : 'danger-callout modal-impact-box'

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={title}
      icon={<AlertTriangle size={20} color={iconColor} />}
      headerRight={
        badge ? <Badge tone={badge.tone}>{badge.label}</Badge> : undefined
      }
      tone={tone}
      size="md"
      dismissible={!pending}
      initialFocusRef={isCritical ? inputRef : cancelRef}
      footer={
        <>
          <Button
            ref={cancelRef}
            type="button"
            variant="ghost"
            disabled={pending}
            onClick={onClose}
          >
            {cancelLabel}
          </Button>
          <Button
            type="button"
            variant={tone === 'danger' ? 'danger' : 'primary'}
            className={tone === 'danger' ? 'modal-confirm-danger' : ''}
            disabled={confirmDisabled}
            onClick={() => {
              if (!confirmDisabled) onConfirm()
            }}
          >
            {pending ? pendingLabel : confirmLabel}
          </Button>
        </>
      }
    >
      {warningBanner && (
        <div className="warning-callout modal-impact-box" role="alert">
          {warningBanner}
        </div>
      )}
      {description && <div className={calloutClass}>{description}</div>}

      {!!scopeItems?.length && (
        <div className="modal-scope-grid">
          {scopeItems.map((item) => (
            <div key={item.label} className="modal-scope-tile">
              <span className="modal-scope-label">{item.label}</span>
              <strong className="modal-scope-value">{item.value}</strong>
            </div>
          ))}
        </div>
      )}

      {details}

      {isCritical && (
        <div className="field modal-phrase-field">
          <label className="field-label" htmlFor={inputId}>
            {phraseLabel}
          </label>
          <input
            ref={inputRef}
            id={inputId}
            type="text"
            autoComplete="off"
            disabled={pending}
            placeholder={requiredPhrase}
            value={typedPhrase}
            onChange={(event) => setTypedPhrase(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !phraseMatches) {
                event.preventDefault()
              }
            }}
          />
          <span className="field-hint">{confirmPhraseHint}</span>
        </div>
      )}

      {error && (
        <div className="form-error" role="alert">
          {error}
        </div>
      )}
    </Modal>
  )
}
