import { useId, useRef, type KeyboardEvent } from 'react'

export type UseTablistOptions<T extends string> = {
  ids: readonly T[]
  activeId: T
  onSelect: (id: T) => void
  idPrefix?: string
}

export function getTabElementId(prefix: string, id: string) {
  return `${prefix}-tab-${id}`
}

export function getTabPanelElementId(prefix: string, id: string) {
  return `${prefix}-panel-${id}`
}

export function useTablist<T extends string>({
  ids,
  activeId,
  onSelect,
  idPrefix,
}: UseTablistOptions<T>) {
  const generatedId = useId()
  const prefix = idPrefix ?? generatedId
  const tabRefs = useRef<Map<T, HTMLButtonElement | null>>(new Map())

  const moveFocusAndSelect = (targetIndex: number) => {
    const nextId = ids[targetIndex]
    if (nextId === undefined) return
    tabRefs.current.get(nextId)?.focus()
    onSelect(nextId)
  }

  const getTabProps = (id: T) => {
    const active = id === activeId
    return {
      id: getTabElementId(prefix, id),
      role: 'tab' as const,
      'aria-selected': active,
      'aria-controls': getTabPanelElementId(prefix, id),
      tabIndex: active ? 0 : -1,
      ref: (node: HTMLButtonElement | null) => {
        if (node) {
          tabRefs.current.set(id, node)
        } else {
          tabRefs.current.delete(id)
        }
      },
      onClick: () => onSelect(id),
      onKeyDown: (event: KeyboardEvent<HTMLButtonElement>) => {
        if (ids.length === 0) return
        const currentIndex = ids.indexOf(id)
        if (currentIndex === -1) return

        if (event.key === 'ArrowRight') {
          event.preventDefault()
          moveFocusAndSelect((currentIndex + 1) % ids.length)
        } else if (event.key === 'ArrowLeft') {
          event.preventDefault()
          moveFocusAndSelect((currentIndex - 1 + ids.length) % ids.length)
        } else if (event.key === 'Home') {
          event.preventDefault()
          moveFocusAndSelect(0)
        } else if (event.key === 'End') {
          event.preventDefault()
          moveFocusAndSelect(ids.length - 1)
        }
      },
    }
  }

  const getPanelProps = (id: T) => ({
    id: getTabPanelElementId(prefix, id),
    role: 'tabpanel' as const,
    'aria-labelledby': getTabElementId(prefix, id),
  })

  return {
    prefix,
    getTabProps,
    getPanelProps,
  }
}
