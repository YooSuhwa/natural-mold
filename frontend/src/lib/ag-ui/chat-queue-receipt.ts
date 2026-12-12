import type { ServerMessageQueueController } from '@/lib/chat/message-queue/server-message-queue-contract'
import { conversationGateFailure } from '@/lib/chat-runs/conversation-gate-error'
import {
  CONNECTION_REQUIRED_OPERATION,
  connectionRequiredQueueError,
} from '@/lib/chat/connection-required-signal'

export function waitForChatQueueReceipt(
  queue: ServerMessageQueueController,
  requestId: string,
  signal: AbortSignal,
): Promise<void> {
  return new Promise((resolve, reject) => {
    const check = () => {
      const { lastOperation } = queue.getSnapshot()
      const ours = 'requestId' in lastOperation && lastOperation.requestId === requestId
      if (!signal.aborted && ours && lastOperation.kind === 'reconciling') return
      unsubscribe()
      signal.removeEventListener('abort', check)
      if (signal.aborted) reject(signal.reason)
      else if (
        ours &&
        (lastOperation.kind === 'queued' ||
          lastOperation.kind === 'settled' ||
          lastOperation.kind === 'applied')
      )
        resolve()
      else if (
        ours &&
        lastOperation.kind === 'failed' &&
        lastOperation.message === CONNECTION_REQUIRED_OPERATION
      )
        reject(connectionRequiredQueueError())
      else {
        const gate =
          ours && lastOperation.kind === 'failed' && conversationGateFailure(lastOperation.message)
        reject(
          gate
            ? Object.assign(new Error('The chat input was rejected.'), { code: gate.code })
            : new Error('The chat input has not been confirmed.'),
        )
      }
    }
    const unsubscribe = queue.subscribe(check)
    signal.addEventListener('abort', check, { once: true })
    check()
  })
}
