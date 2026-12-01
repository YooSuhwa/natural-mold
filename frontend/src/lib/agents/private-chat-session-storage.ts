export function putBuilderDraft(savedKey: string, value: string | null) {
  try {
    if (value === null) sessionStorage.removeItem(savedKey)
    else sessionStorage.setItem(savedKey, value)
  } catch {
    // The mounted draft can still retry with its in-memory request id.
  }
}

export function getBuilderDraft(savedKey: string) {
  try {
    return sessionStorage.getItem(savedKey)
  } catch {
    return null
  }
}

export function testRequestId(storageKey: string, fallback: string) {
  try {
    const id = sessionStorage.getItem(storageKey)
    if (id) return id
    sessionStorage.setItem(storageKey, fallback)
  } catch {
    return fallback
  }
  return fallback
}
