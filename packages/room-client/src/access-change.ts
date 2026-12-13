import { beginOrgSwitch } from './org-scope-signal'
import { csrfStore } from './csrf'

const key = 'moldy.access.changed'
let revision = 0
export function accessRevision() {
  return revision
}
let channel: BroadcastChannel | null = null

function accessChannel() {
  if (typeof window === 'undefined' || !window.BroadcastChannel) return null
  try {
    channel ??= new window.BroadcastChannel(key)
    return channel
  } catch {
    return null
  }
}

export function notifyAccessChange() {
  revision++
  const bus = accessChannel()
  if (bus) {
    bus.postMessage('changed')
    return
  }
  try {
    window.localStorage.setItem(key, String(Date.now()))
    window.localStorage.removeItem(key)
  } catch {
    // Storage can be disabled by the browser.
  }
}

export function guardAccessChanges(discard: () => void) {
  const bus = accessChannel()
  let leaving = false
  function cover() {
    document.documentElement.style.visibility = 'hidden'
  }
  function restart() {
    if (leaving) return
    leaving = true
    revision++
    cover()
    beginOrgSwitch()
    csrfStore.clear()
    try {
      discard()
    } finally {
      window.location.reload()
    }
  }
  function restore(event: PageTransitionEvent) {
    if (event.persisted) restart()
  }
  function changed(event: StorageEvent) {
    if (event.key === key && event.newValue !== null) restart()
  }
  bus?.addEventListener('message', restart)
  if (!bus) {
    try {
      // WebKit registers this document for storage events on first access.
      window.localStorage.getItem(key)
    } catch {}
  }
  window.addEventListener('storage', changed)
  window.addEventListener('pagehide', cover)
  window.addEventListener('pageshow', restore)
  return () => {
    bus?.removeEventListener('message', restart)
    window.removeEventListener('storage', changed)
    window.removeEventListener('pagehide', cover)
    window.removeEventListener('pageshow', restore)
  }
}
