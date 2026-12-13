import { useSyncExternalStore } from 'react'

function matchBelow(breakpoint: number) {
  const query = `(max-width: ${breakpoint - 1}px)`
  return {
    subscribe(notify: () => void) {
      const media = window.matchMedia(query)
      media.addEventListener('change', notify)
      return () => media.removeEventListener('change', notify)
    },
    snapshot: () => window.matchMedia(query).matches,
  }
}

const mobile = matchBelow(768)
const compactNavigation = matchBelow(1024)
const serverSnapshot = () => false

export function useIsMobile(layout: 'content' | 'navigation' = 'content'): boolean {
  const media = layout === 'navigation' ? compactNavigation : mobile
  return useSyncExternalStore(media.subscribe, media.snapshot, serverSnapshot)
}
