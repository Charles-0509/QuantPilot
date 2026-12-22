import { useSearchParams } from 'react-router-dom'

export function useUrlTab<T extends string>(
  validTabs: readonly T[],
  defaultTab: T,
  paramName = 'tab',
): [T, (next: T) => void] {
  const [searchParams, setSearchParams] = useSearchParams()
  const raw = searchParams.get(paramName)
  const activeTab =
    raw && (validTabs as readonly string[]).includes(raw)
      ? (raw as T)
      : defaultTab

  const setTab = (next: T) => {
    const nextParams = new URLSearchParams(searchParams)
    nextParams.set(paramName, next)
    setSearchParams(nextParams)
  }

  return [activeTab, setTab]
}
