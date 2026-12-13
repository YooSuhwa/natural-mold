import { clearRoomLocations } from '@/lib/rooms/room-view-location'

export const ORG_SCOPED_LOCAL_STORAGE_KEYS = [
  'moldy.chatNavigator.expandedAgentIds',
  'moldy.chatNavigator.collapsedAgentIds',
  'moldy.chatNavigator.expandedListScopes',
] as const

export const ORG_SCOPED_SESSION_STORAGE_KEYS = ['fix-initial-message'] as const

export function clearOrgScopedStorage(): void {
  if (typeof window === 'undefined') return
  clearRoomLocations()
  removeKeys(() => window.localStorage, ORG_SCOPED_LOCAL_STORAGE_KEYS)
  removeKeys(() => window.sessionStorage, ORG_SCOPED_SESSION_STORAGE_KEYS, 'moldy.independent-job:')
  clearDocumentHandoffs()
}

export function clearDocumentHandoffs(): void {
  removeKeys(() => window.sessionStorage, [], 'document:')
}

function removeKeys(getStorage: () => Storage, keys: readonly string[], prefix?: string): void {
  try {
    const storage = getStorage()
    for (const key of keys) storage.removeItem(key)
    if (prefix) {
      for (let index = storage.length - 1; index >= 0; index--) {
        const key = storage.key(index)
        if (key?.startsWith(prefix)) storage.removeItem(key)
      }
    }
  } catch {}
}
