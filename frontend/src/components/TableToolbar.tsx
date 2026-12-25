import type { ReactNode } from 'react'
import {
  ArrowDownWideNarrow,
  ArrowUpNarrowWide,
  Download,
  Search,
} from 'lucide-react'
import { Button } from './UI'

export type TableFilterOption = {
  value: string
  label: string
}

export type TableFilterConfig = {
  id: string
  label: string
  value: string
  options: TableFilterOption[]
  onChange: (value: string) => void
}

export type TableSortConfig = {
  label?: string
  value: string
  direction?: 'asc' | 'desc'
  options: TableFilterOption[]
  onChange: (value: string) => void
  onToggleDirection?: () => void
}

export default function TableToolbar({
  searchValue,
  onSearchChange,
  searchPlaceholder = '搜索...',
  searchAriaLabel = '搜索表格',
  filters = [],
  sort,
  onExportCsv,
  exportLabel = '导出 CSV',
  exportDisabled = false,
  summary,
  rightExtra,
}: {
  searchValue?: string
  onSearchChange?: (value: string) => void
  searchPlaceholder?: string
  searchAriaLabel?: string
  filters?: TableFilterConfig[]
  sort?: TableSortConfig
  onExportCsv?: () => void
  exportLabel?: string
  exportDisabled?: boolean
  summary?: string
  rightExtra?: ReactNode
}) {
  return (
    <div className="table-toolbar">
      <div className="table-toolbar-controls">
        {onSearchChange && (
          <label className="table-toolbar-search">
            <Search size={14} aria-hidden="true" />
            <input
              type="text"
              aria-label={searchAriaLabel}
              placeholder={searchPlaceholder}
              value={searchValue ?? ''}
              onChange={(event) => onSearchChange(event.target.value)}
            />
          </label>
        )}
        {filters.map((filter) => (
          <select
            key={filter.id}
            aria-label={filter.label}
            className="table-toolbar-select"
            value={filter.value}
            onChange={(event) => filter.onChange(event.target.value)}
          >
            {filter.options.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        ))}
        {sort && (
          <div className="table-toolbar-sort">
            <select
              aria-label={sort.label || '排序方式'}
              className="table-toolbar-select"
              value={sort.value}
              onChange={(event) => sort.onChange(event.target.value)}
            >
              {sort.options.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
            {sort.onToggleDirection && (
              <Button
                type="button"
                variant="ghost"
                className="table-toolbar-dir-btn"
                title={
                  sort.direction === 'asc'
                    ? '当前升序，点击切换降序'
                    : '当前降序，点击切换升序'
                }
                aria-label={
                  sort.direction === 'asc' ? '切换为降序' : '切换为升序'
                }
                onClick={sort.onToggleDirection}
              >
                {sort.direction === 'asc' ? (
                  <ArrowUpNarrowWide size={14} />
                ) : (
                  <ArrowDownWideNarrow size={14} />
                )}
              </Button>
            )}
          </div>
        )}
        {onExportCsv && (
          <Button
            type="button"
            variant="ghost"
            className="table-toolbar-export"
            disabled={exportDisabled}
            onClick={onExportCsv}
          >
            <Download size={14} />
            {exportLabel}
          </Button>
        )}
        {rightExtra}
      </div>
      {summary && <span className="table-toolbar-summary">{summary}</span>}
    </div>
  )
}
