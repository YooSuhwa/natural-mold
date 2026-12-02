import type { KeyboardEvent } from 'react'

export function focusAdjacentRoom(
  event: KeyboardEvent<HTMLAnchorElement>,
  group: Element | null = event.currentTarget.parentElement,
) {
  const { key, currentTarget } = event
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
  if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(key)) return
  const links = Array.from(group?.querySelectorAll<HTMLAnchorElement>('a[data-room-link]') ?? [])
  const index = links.indexOf(currentTarget)
  if (index < 0) return
  event.preventDefault()
  const next = {
    ArrowDown: Math.min(index + 1, links.length - 1),
    ArrowUp: Math.max(index - 1, 0),
    Home: 0,
    End: links.length - 1,
  }[key]
  if (next !== undefined) links[next]?.focus()
}
