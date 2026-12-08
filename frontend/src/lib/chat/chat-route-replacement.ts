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

/**
 * `/agents/<agentId>/conversations/<conversationId>` 경로에서 conversationId를
 * 추출한다. agentId가 다르거나 형식이 안 맞으면 null. conversationId는
 * `decodeURIComponent`로 디코드한다(percent-encoded id 대응). 디코드가 실패하면
 * (malformed % sequence) raw 세그먼트를 그대로 돌려준다.
 */
export function conversationIdFromChatPath(pathname: string, agentId: string): string | null {
  const match = /^\/agents\/([^/]+)\/conversations\/([^/]+)$/.exec(pathname)
  if (!match || match[1] !== agentId) return null
  try {
    return decodeURIComponent(match[2])
  } catch {
    return match[2]
  }
}
