import type { KeyboardEvent } from 'react'

export function escapeWithin(dismiss: ((container: HTMLElement) => void) | undefined) {
  return {
    onKeyDown(event: KeyboardEvent<HTMLElement>) {
      if (
        !dismiss ||
        event.key !== 'Escape' ||
        event.defaultPrevented ||
        !event.currentTarget.contains(event.target as Node)
      )
        return
      event.preventDefault()
      event.stopPropagation()
      dismiss(event.currentTarget)
    },
  }
}
