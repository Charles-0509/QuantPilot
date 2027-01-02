export function needsStrategyActivationDialog({
  isLive,
  isDirty = false,
  hasSymbolOverride = false,
}: {
  isLive: boolean
  isDirty?: boolean
  hasSymbolOverride?: boolean
}): boolean {
  return isLive || isDirty || hasSymbolOverride
}
