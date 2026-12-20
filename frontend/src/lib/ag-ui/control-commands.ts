import type { MainContext } from '@/lib/ag-ui/moldy-agent-input'
import { runHttpRequest, transformHttpEventStream } from '@ag-ui/client'
import type { RunAgentInput } from '@ag-ui/core'
import { lastValueFrom, take, toArray } from 'rxjs'
import { z } from 'zod'
import { apiFetchResponse } from '@/lib/api/client'
import { throwApiError } from '@/lib/api/errors'
import type { ResourceContextReference } from '@/lib/chat/context/resource-context'

type Instruction = { readonly requestId: string; readonly text: string } & (
  | {
      readonly operation: 'steer'
      readonly main?: MainContext
      readonly targetRunId: string
      readonly queueIfCompleted: boolean
      readonly attachmentIds?: readonly string[]
      readonly resourceContext?: { readonly resources: readonly ResourceContextReference[] }
    }
  | { readonly operation: 'child_instruction'; readonly childTaskId: string }
)

const receipt = z.object({
  operation: z.enum(['steer', 'child_instruction']),
  requestId: z.uuid(),
  receiptId: z.uuid(),
  status: z.string(),
  receipt: z.unknown().optional(),
})
const successOutcome = z.object({ type: z.literal('success') })

export async function submitAgUiControl(
  conversationId: string,
  instruction: Instruction,
  signal?: AbortSignal,
) {
  const requestId = instruction.requestId.toLowerCase()
  const scope =
    instruction.operation === 'child_instruction'
      ? `child_instruction:${instruction.childTaskId.toLowerCase()}`
      : 'steer'
  const runId = `mctl1:${scope}:${requestId}`
  const input: RunAgentInput = {
    threadId: conversationId,
    runId,
    protocolVersion: '1.0',
    messages: [],
    tools: [],
    state: {},
    context: [],
    forwardedProps: { moldy: { ...instruction, requestId } },
  }
  const path = `/api/conversations/${encodeURIComponent(conversationId)}/ag-ui/runs`
  const response = await apiFetchResponse(path, {
    method: 'POST',
    headers: { Accept: 'text/event-stream' },
    body: JSON.stringify(input),
    cache: 'no-store',
    signal,
  })
  if (!response.ok) await throwApiError(response, 'UNKNOWN_ERROR')
  const mediaType = response.headers.get('Content-Type')?.split(';')[0]?.trim().toLowerCase()
  if (mediaType !== 'text/event-stream') {
    void response.body?.cancel().catch(() => {})
    throw new Error('Instruction did not return an AG-UI response.')
  }
  const events = await lastValueFrom(
    transformHttpEventStream(runHttpRequest(async () => response)).pipe(take(4), toArray()),
  )
  const [opened, acknowledgement, finished] = events
  if (
    events.length !== 3 ||
    opened?.type !== 'RUN_STARTED' ||
    opened.threadId !== conversationId ||
    opened.runId !== runId ||
    acknowledgement?.type !== 'CUSTOM' ||
    acknowledgement.name !== 'moldy.command_receipt' ||
    finished?.type !== 'RUN_FINISHED' ||
    finished.threadId !== conversationId ||
    finished.runId !== runId ||
    !successOutcome.safeParse(finished.outcome).success
  ) {
    throw new Error('Incomplete AG-UI instruction response.')
  }
  const accepted = receipt.parse(acknowledgement.value)
  if (accepted.requestId !== requestId || accepted.operation !== instruction.operation) {
    throw new Error('AG-UI instruction response belongs to another request.')
  }
  return accepted
}
