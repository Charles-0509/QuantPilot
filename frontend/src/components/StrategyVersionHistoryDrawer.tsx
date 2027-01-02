import { type RefObject, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Code2, History, LoaderCircle, RotateCcw, X } from 'lucide-react'
import { api, formatTime } from '../api'
import { formatErrorMessage } from '../errors'
import type { RuleDefinition, Strategy, StrategyVersion } from '../types'
import ConfirmDialog from './ConfirmDialog'
import Drawer from './Drawer'
import { Badge, Button, Callout, Empty, ErrorPanel, Loading } from './UI'
import {
  computeVersionDiffGroups,
  countRuleConditions,
} from './strategyDraftDiff'

export interface StrategyVersionHistoryDrawerProps {
  open: boolean
  onClose: () => void
  strategyId: string
  currentVersion: number
  currentDefinition: RuleDefinition
  isTemplate: boolean
  isDirty: boolean
  initialVersion?: number | null
  returnFocusRef?: RefObject<HTMLElement | null>
  onRestored: (restored: Strategy, sourceVersion: number) => void
}

export default function StrategyVersionHistoryDrawer({
  open,
  onClose,
  strategyId,
  currentVersion,
  currentDefinition,
  isTemplate,
  isDirty,
  initialVersion,
  returnFocusRef,
  onRestored,
}: StrategyVersionHistoryDrawerProps) {
  const queryClient = useQueryClient()
  const closeBtnRef = useRef<HTMLButtonElement>(null)
  const [selectedVersionNum, setSelectedVersionNum] = useState<number | null>(
    initialVersion ?? null,
  )
  const [prevOpenKey, setPrevOpenKey] = useState(
    `${open}:${strategyId}:${initialVersion ?? ''}`,
  )
  const [showRawJson, setShowRawJson] = useState(false)
  const [confirmDirtyOpen, setConfirmDirtyOpen] = useState(false)
  const [restoreError, setRestoreError] = useState('')

  const openKey = `${open}:${strategyId}:${initialVersion ?? ''}`
  if (openKey !== prevOpenKey) {
    setPrevOpenKey(openKey)
    if (open) {
      setSelectedVersionNum(initialVersion ?? null)
      setShowRawJson(false)
      setRestoreError('')
      setConfirmDirtyOpen(false)
    }
  }

  const versionsQuery = useQuery({
    queryKey: ['strategy-versions', strategyId],
    queryFn: () =>
      api<StrategyVersion[]>(`/api/strategies/${strategyId}/versions`),
    enabled: open && Boolean(strategyId),
  })

  const versions = useMemo(
    () => [...(versionsQuery.data ?? [])].sort((a, b) => b.version - a.version),
    [versionsQuery.data],
  )

  const selectedVersion = useMemo(() => {
    if (versions.length === 0) return null
    if (selectedVersionNum !== null) {
      const matched = versions.find(
        (item) => item.version === selectedVersionNum,
      )
      if (matched) return matched
    }
    return (
      versions.find((item) => item.version !== currentVersion) ?? versions[0]
    )
  }, [versions, selectedVersionNum, currentVersion])

  const diffGroups = useMemo(() => {
    if (!selectedVersion) return []
    return computeVersionDiffGroups(
      currentDefinition,
      selectedVersion.definition,
    )
  }, [currentDefinition, selectedVersion])

  const restoreMutation = useMutation({
    mutationFn: (version: number) =>
      api<Strategy>(`/api/strategies/${strategyId}/restore/${version}`, {
        method: 'POST',
      }),
    onSuccess: (restored, sourceVersion) => {
      setRestoreError('')
      setConfirmDirtyOpen(false)
      queryClient.invalidateQueries({ queryKey: ['strategy', strategyId] })
      queryClient.invalidateQueries({ queryKey: ['strategies'] })
      queryClient.invalidateQueries({
        queryKey: ['strategy-versions', strategyId],
      })
      onRestored(restored, sourceVersion)
    },
    onError: (err) => {
      setConfirmDirtyOpen(false)
      setRestoreError(formatErrorMessage(err, '恢复历史版本失败，请稍后重试'))
    },
  })

  const isSelectedCurrent =
    selectedVersion !== null && selectedVersion.version === currentVersion

  const handleRestoreClick = () => {
    if (!selectedVersion || isSelectedCurrent || isTemplate) return
    if (restoreMutation.isPending) return
    setRestoreError('')
    if (isDirty) {
      setConfirmDirtyOpen(true)
      return
    }
    restoreMutation.mutate(selectedVersion.version)
  }

  return (
    <>
      <Drawer
        open={open}
        onClose={() => {
          if (!restoreMutation.isPending) onClose()
        }}
        side="right"
        ariaLabelledBy="version-history-drawer-title"
        initialFocusRef={closeBtnRef}
        returnFocusRef={returnFocusRef}
        backdropClassName="json-drawer-backdrop"
        panelClassName="json-drawer-panel version-history-drawer-panel"
      >
        <div className="json-drawer-header">
          <div>
            <h2
              id="version-history-drawer-title"
              style={{ display: 'flex', alignItems: 'center', gap: 8 }}
            >
              <History size={16} aria-hidden="true" />
              <span>版本历史</span>
              <Badge tone="info">当前 v{currentVersion}</Badge>
            </h2>
            <p>选择历史快照与当前已保存版本对比，支持一键生成新版本恢复</p>
          </div>
          <Button
            ref={closeBtnRef}
            type="button"
            variant="ghost"
            className="icon-button"
            aria-label="关闭版本历史"
            title="关闭"
            onClick={onClose}
            disabled={restoreMutation.isPending}
          >
            <X size={16} />
          </Button>
        </div>
        <div className="json-drawer-body version-history-body">
          {versionsQuery.isLoading ? (
            <Loading label="正在加载版本历史" />
          ) : versionsQuery.error ? (
            <ErrorPanel
              title="暂时无法加载版本历史"
              error={versionsQuery.error}
              onRetry={() => versionsQuery.refetch()}
              retrying={versionsQuery.isFetching}
            />
          ) : versions.length === 0 ? (
            <Empty
              title="暂无历史版本记录"
              detail="每次保存策略规则都会自动生成一个不可变快照。"
            />
          ) : (
            <div className="version-history-grid">
              <div
                className="version-history-list"
                role="listbox"
                aria-label="策略版本列表"
              >
                {versions.map((item) => {
                  const isCurrent = item.version === currentVersion
                  const isSelected = selectedVersion?.version === item.version
                  const ruleCount = countRuleConditions(item.definition)
                  return (
                    <button
                      key={item.id}
                      type="button"
                      role="option"
                      aria-selected={isSelected}
                      className={`version-history-item${isSelected ? ' active' : ''}`}
                      onClick={() => {
                        setSelectedVersionNum(item.version)
                        setRestoreError('')
                      }}
                    >
                      <div className="version-history-item-head">
                        <strong>v{item.version}</strong>
                        {isCurrent && <Badge tone="success">当前版本</Badge>}
                      </div>
                      <div className="version-history-item-meta">
                        <span>{formatTime(item.created_at)}</span>
                        <span>
                          {item.definition.symbols.join(', ') || '—'} ·{' '}
                          {item.definition.timeframe} · {ruleCount} 条规则
                        </span>
                      </div>
                    </button>
                  )
                })}
              </div>

              {selectedVersion && (
                <div className="version-history-detail">
                  <div className="version-history-detail-head">
                    <div>
                      <h3>
                        v{selectedVersion.version}
                        {isSelectedCurrent
                          ? '（当前已保存版本）'
                          : ` 与当前 v${currentVersion} 的差异`}
                      </h3>
                      <p className="field-hint">
                        保存于 {formatTime(selectedVersion.created_at)}
                      </p>
                    </div>
                    <div className="inline-actions">
                      <Button
                        type="button"
                        variant="ghost"
                        onClick={() => setShowRawJson((prev) => !prev)}
                      >
                        <Code2 size={14} />
                        {showRawJson ? '结构化对比' : '原始 JSON'}
                      </Button>
                      {!isSelectedCurrent && (
                        <Button
                          type="button"
                          variant="primary"
                          disabled={isTemplate || restoreMutation.isPending}
                          onClick={handleRestoreClick}
                        >
                          {restoreMutation.isPending ? (
                            <LoaderCircle className="spin" size={14} />
                          ) : (
                            <RotateCcw size={14} />
                          )}
                          {restoreMutation.isPending
                            ? '正在恢复...'
                            : '恢复此版本'}
                        </Button>
                      )}
                    </div>
                  </div>

                  {isTemplate && !isSelectedCurrent && (
                    <Callout variant="info">
                      内置模板保持只读，请先点击“复制并编辑”创建自定义策略后再恢复历史版本。
                    </Callout>
                  )}

                  {restoreError && (
                    <Callout variant="danger" role="alert">
                      {restoreError}
                    </Callout>
                  )}

                  {showRawJson ? (
                    <pre className="json-preview">
                      {JSON.stringify(selectedVersion.definition, null, 2)}
                    </pre>
                  ) : isSelectedCurrent ? (
                    <Callout variant="info">
                      该快照即为当前正在使用的已保存版本（v{currentVersion}）。
                    </Callout>
                  ) : diffGroups.length === 0 ? (
                    <Callout variant="info">
                      v{selectedVersion.version} 与当前版本 v{currentVersion}{' '}
                      的规则配置完全一致。
                    </Callout>
                  ) : (
                    <div className="version-diff-groups">
                      {diffGroups.map((group) => (
                        <div key={group.key} className="version-diff-group">
                          <h4>{group.title}</h4>
                          <div className="draft-preview-table-wrap">
                            <table className="draft-preview-table">
                              <thead>
                                <tr>
                                  <th>字段</th>
                                  <th>当前 v{currentVersion}</th>
                                  <th className="draft-preview-proposed-head">
                                    目标 v{selectedVersion.version}
                                  </th>
                                </tr>
                              </thead>
                              <tbody>
                                {group.items.map((item) => (
                                  <tr key={item.field}>
                                    <td className="draft-preview-field">
                                      {item.label}
                                    </td>
                                    <td className="draft-preview-before">
                                      {item.before}
                                    </td>
                                    <td className="draft-preview-after">
                                      {item.after}
                                    </td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      </Drawer>
      <ConfirmDialog
        open={confirmDirtyOpen}
        onClose={() => {
          if (!restoreMutation.isPending) setConfirmDirtyOpen(false)
        }}
        onConfirm={() => {
          if (selectedVersion) {
            restoreMutation.mutate(selectedVersion.version)
          }
        }}
        tier="standard"
        tone="warning"
        title="覆盖未保存修改并恢复历史版本？"
        description={
          selectedVersion
            ? `当前编辑器中有未保存的修改。恢复 v${selectedVersion.version} 将丢弃本地未保存草稿并生成新的策略版本。`
            : ''
        }
        confirmLabel="放弃草稿并恢复"
        pendingLabel="正在恢复..."
        pending={restoreMutation.isPending}
      />
    </>
  )
}
