export function putBuilderDraft(savedKey: string, value: string | null) {
  try {
    if (value === null) sessionStorage.removeItem(savedKey)
    else sessionStorage.setItem(savedKey, value)
  } catch {}
}

export function getBuilderDraft(savedKey: string) {
  try {
    return sessionStorage.getItem(savedKey)
  } catch {
    return null
  }
}

export function testRequestId(agentId: string, settingsVersion: string) {
  const storageKey = `moldy:settings-test:${agentId}`
  const id = crypto.randomUUID()
  try {
    const [savedVersion, savedId] = sessionStorage.getItem(storageKey)?.split(' ') ?? []
    if (savedId && savedVersion === settingsVersion) return savedId
    sessionStorage.setItem(storageKey, `${settingsVersion} ${id}`)
  } catch {}
  return id
}
