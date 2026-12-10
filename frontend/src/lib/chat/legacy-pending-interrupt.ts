import type { Message } from '@/lib/types'

export function hasHydratedSingleActionInterrupt(
  messages: readonly Message[],
  interruptId: string,
): boolean {
  return messages.some((message) =>
    (message.tool_calls ?? []).some(
      (call) => call.args.hitl_interrupt_id === interruptId && call.args.hitl_total_actions === 1,
    ),
  )
}
