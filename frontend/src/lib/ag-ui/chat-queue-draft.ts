import type { ComposerRuntimeState } from '@assistant-ui/react'

export type QueueDraft = Pick<ComposerRuntimeState, 'text' | 'quote' | 'runConfig'> & {
  attachments: readonly { id: string }[]
}

type Acceptance = {
  draft: QueueDraft
  conversationId: string | null
  policy: string | null | undefined
}
type Snapshot = 'idle' | 'sending' | Acceptance

export function createQueueDraftState() {
  let snapshot: Snapshot = 'idle'
  const listeners = new Set<() => void>()
  function publish(next: Snapshot) {
    snapshot = next
    for (const notify of listeners) notify()
  }

  return {
    subscribe(notify: () => void) {
      listeners.add(notify)
      return () => {
        listeners.delete(notify)
      }
    },
    getSnapshot: () => snapshot,
    begin() {
      if (snapshot !== 'idle') return false
      publish('sending')
      return true
    },
    finish(receipt?: Acceptance) {
      publish(receipt ?? 'idle')
    },
    consume(receipt: Acceptance) {
      if (snapshot !== receipt) return false
      publish('idle')
      return true
    },
  }
}
