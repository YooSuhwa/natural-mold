export const CHAT_ROUTE_REPLACED_EVENT = 'moldy:chat-route-replaced'
export const CHAT_ROUTE_CLEARED_EVENT = 'moldy:chat-route-cleared'

export interface ChatRouteReplacedDetail {
  readonly pathname: string
}

export function isChatRouteReplacedEvent(
  event: Event,
): event is CustomEvent<ChatRouteReplacedDetail> {
  if (event.type !== CHAT_ROUTE_REPLACED_EVENT) return false
  const detail = (event as CustomEvent<unknown>).detail
  return (
    typeof detail === 'object' &&
    detail !== null &&
    'pathname' in detail &&
    typeof detail.pathname === 'string'
  )
}

export function replaceChatRouteWithoutRemount(path: string): void {
  if (typeof window === 'undefined') return
  window.history.replaceState(null, '', path)
  const pathname = new URL(path, window.location.href).pathname
  window.dispatchEvent(
    new CustomEvent<ChatRouteReplacedDetail>(CHAT_ROUTE_REPLACED_EVENT, {
      detail: { pathname },
    }),
  )
}

export function clearChatRouteReplacement(): void {
  if (typeof window === 'undefined') return
  window.dispatchEvent(new Event(CHAT_ROUTE_CLEARED_EVENT))
}

export function conversationIdFromChatPath(pathname: string, agentId: string): string | null {
  const match = /^\/agents\/([^/]+)\/conversations\/([^/]+)$/.exec(pathname)
  if (!match || match[1] !== agentId) return null
  try {
    return decodeURIComponent(match[2])
  } catch {
    return match[2]
  }
}
