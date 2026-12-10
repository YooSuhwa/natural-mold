const resetters = new Set<() => void>()

export function registerOrgScopeReset(reset: () => void): void {
  resetters.add(reset)
}

export function resetOrgScopedModuleState(): void {
  for (const reset of resetters) reset()
}
