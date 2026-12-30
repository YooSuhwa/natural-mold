import type { RunAgentInput } from '@ag-ui/core'
import { expect, vi } from 'vitest'
import { z } from 'zod'
import {
  queuedInput,
  queueList,
} from '@/lib/chat/message-queue/__tests__/server-message-queue-test-fixtures'
import docxApproval from './docx-approval.json'

export const threadId = 'a904bd9b-33fa-4160-9caf-d34f9e52134c'
const firstPhysicalRunId = 'd7205d63-102b-4127-bcaf-665934361a10'
const inputId = 'cd015c24-c6c0-4519-81f8-a0cdf2b8b421'
export const storedAnswerId = 'a308c6bd-d3ce-453b-914d-849ea287f196'
const resumedPhysicalRunId = '8b35686a-4212-4ccd-85ae-e5712ee52e01'
export const question = '합성 보고서 전송을 준비해줘'
export const answer = '승인이 반영되었습니다.'
export const docxInterruptId = docxApproval.interrupt.id
export const docxIssuerId = docxApproval.parentMessageId
const storedIssuerId = '3795601e-a896-4fad-8f91-43bc064d67d7'
const toolDecision = z.object({
  decisions: z.tuple([z.object({ type: z.enum(['approve', 'edit', 'reject']) })]),
})

export const nativeQuestion = {
  question: '선택을 비워두면 기본 형식으로 진행합니다.',
  mode: 'option_list',
  options: [{ id: 'table', label: '표로 정리' }],
  minSelections: 0,
  maxSelections: 1,
}

export const nativeId = 'd620d4e91a63c684077ae8cbb246f7b9'
export const confirmName = '선택 확인 (0)'
const nativeResponseSchema = {
  $schema: 'https://json-schema.org/draft/2020-12/schema',
  type: 'object',
  required: ['decisions'],
  additionalProperties: false,
  properties: {
    decisions: {
      type: 'array',
      minItems: 1,
      maxItems: 1,
      items: false,
      prefixItems: [
        {
          type: 'object',
          additionalProperties: false,
          required: ['type', 'message'],
          properties: { type: { const: 'respond' }, message: { type: 'string' } },
        },
      ],
    },
  },
}

function fileWriteApproval() {
  const { responseSchema } = docxApproval.interrupt
  const { decisions } = responseSchema.properties
  const action = {
    name: 'write_file',
    args: { file_path: '/runtime/report.md', content: '합성 보고서 내용' },
  }
  const edit = {
    type: 'object',
    required: ['type', 'edited_action'],
    additionalProperties: false,
    properties: {
      type: { const: 'edit' },
      edited_action: {
        type: 'object',
        required: ['args'],
        additionalProperties: false,
        properties: { name: { const: action.name }, args: { type: 'object' } },
      },
    },
  }
  return {
    ...docxApproval.interrupt,
    message: '보고서 파일을 저장할까요?',
    responseSchema: {
      ...responseSchema,
      properties: {
        decisions: {
          ...decisions,
          prefixItems: [{ oneOf: [...decisions.prefixItems[0].oneOf, edit] }],
        },
      },
    },
    metadata: {
      moldy: {
        action_requests: [action],
        review_configs: [
          { action_name: action.name, allowed_decisions: ['approve', 'edit', 'reject'] },
        ],
      },
    },
  }
}

export function installChatApi({
  activeRunId = null,
  delayNativeCheckpoint = false,
  editableFile = false,
  textOnly = false,
  withSteer = false,
}: {
  activeRunId?: string | null
  delayNativeCheckpoint?: boolean
  editableFile?: boolean
  textOnly?: boolean
  withSteer?: boolean
} = {}) {
  let physicalRunId = firstPhysicalRunId

  const toolCallId = delayNativeCheckpoint ? 'ask-call' : docxApproval.toolCallId
  let expired = false
  let hasDecisionEvidence = true

  const approval = editableFile ? fileWriteApproval() : docxApproval.interrupt
  const selectedTool = delayNativeCheckpoint
    ? { name: 'ask_user', args: nativeQuestion }
    : approval.metadata.moldy.action_requests[0]
  const slot = () =>
    delayNativeCheckpoint
      ? {
          id: pendingId,
          reason: 'moldy.ask_user',
          message: nativeQuestion.question,
          responseSchema: nativeResponseSchema,
          ...(expired ? { expiresAt: '2025-01-01T00:00:00Z' } : {}),
          metadata: {
            moldy: {
              type: 'ask_user',
              ...nativeQuestion,
              ...(expired ? { actionable: false } : {}),
            },
          },
        }
      : { ...approval, id: pendingId, expiresAt: '2099-01-01T00:00:00Z' }
  const observedRunningCheckpoint = vi.fn()
  const observedInterruption = vi.fn()
  const observedCompletedSnapshot = vi.fn()
  const appliedResponses: NonNullable<RunAgentInput['resume']>[number]['payload'][] = []

  let phase: 'empty' | 'running' | 'interrupted' | 'completed' = activeRunId ? 'running' : 'empty'
  let selectedRunId = activeRunId
  const streamReads: string[] = []
  let pendingId = delayNativeCheckpoint ? nativeId : docxInterruptId
  let userId = activeRunId ? 'previous-user-question' : ''
  const commands: RunAgentInput[] = []
  const writes: string[] = []
  const snapshotReads = vi.fn()
  const user = () => ({ id: userId, role: 'user', content: question })
  const requestingTool = {
    id: delayNativeCheckpoint ? 'assistant-calling' : docxApproval.parentMessageId,
    role: 'assistant',
    content: '',
    toolCalls: [
      {
        id: toolCallId,
        type: 'function',
        function: { name: selectedTool.name, arguments: JSON.stringify(selectedTool.args) },
      },
    ],
  }
  const doneMessage = { id: 'assistant-done', role: 'assistant', content: answer }

  const steerMessages = [
    { id: 'assistant-first', role: 'assistant', content: '첫 답변입니다.' },
    {
      id: '77a0e0ea-6c73-5eeb-b1fe-8be479e5a6d3',
      role: 'user',
      name: 'moldy_steer',
      content: '표로 정리해줘',
    },
  ]
  let finishStream: (() => void) | undefined
  function snapshot() {
    const pending = phase === 'interrupted'
    const active = phase === 'running'
    const resume = commands[1]?.resume?.[0]
    const decision = toolDecision.safeParse(resume?.payload)
    const completedTool =
      phase === 'completed' &&
      !delayNativeCheckpoint &&
      resume?.interruptId === pendingId &&
      decision.success
    const toolResult = {
      id: 'completed-tool-response',
      role: 'tool',
      toolCallId,
      content:
        decision.success && decision.data.decisions[0].type === 'reject'
          ? 'User rejected the tool call for `execute_in_skill`. The tool was not executed.'
          : 'A synthetic document was created.',
    }
    const messages = completedTool
      ? [user(), requestingTool, toolResult, doneMessage]
      : phase === 'empty'
        ? []
        : active
          ? [user()]
          : [user(), ...(withSteer ? steerMessages : []), pending ? requestingTool : doneMessage]
    const acceptedId = selectedRunId
    return {
      threadId,
      protocolVersion: '1.0',
      projectionVersion: '1',
      checkpointId: completedTool ? 'checkpoint-B' : acceptedId ? 'checkpoint-A' : null,
      activeTipMessageId: messages.at(-1)?.id ?? null,
      runId: acceptedId,
      latestPhysicalRunId: acceptedId ? physicalRunId : null,
      runStatus: acceptedId ? phase : null,
      activeRunId: active ? selectedRunId : null,
      physicalRunId: active ? physicalRunId : null,
      interruptRunId: pending ? acceptedId : null,
      physicalInterruptRunId: pending ? physicalRunId : null,
      messages,
      interrupts: pending ? [slot()] : [],
      approvalDecisions:
        completedTool && hasDecisionEvidence
          ? [
              {
                messageId: requestingTool.id,
                toolCallId,
                physicalRunId: firstPhysicalRunId,
                interruptId: resume.interruptId,
                actionIndex: 0,
                decision: decision.data.decisions[0].type,
              },
            ]
          : [],
      activities: [],
      subagents: [],
      cursor: null,
      messageLinks: messages.map((message, index) => ({
        messageId: message.id,
        uiMessageId:
          index === 0
            ? '60735f5d-d6e9-4cca-b050-46e6d47be6ea'
            : message.id === requestingTool.id
              ? storedIssuerId
              : message.id === toolResult.id
                ? null
                : storedAnswerId,
        parentMessageId: messages[index - 1]?.id ?? null,
        runId: completedTool && index < 2 ? commands[0].runId : acceptedId,
        physicalRunId: completedTool && index < 2 ? firstPhysicalRunId : physicalRunId,
        checkpointId: completedTool && index >= 2 ? 'checkpoint-B' : 'checkpoint-A',
        parentCheckpointId: completedTool && index >= 2 ? 'checkpoint-A' : null,
      })),
    }
  }

  function streamResponse(runId: string, interrupt: boolean) {
    const run = { threadId, runId: runId }
    const events = [
      { type: 'RUN_STARTED', ...run, protocolVersion: '1.0' },
      ...(interrupt
        ? [
            {
              type: 'TOOL_CALL_START',
              toolCallId,
              toolCallName: selectedTool.name,
              parentMessageId: requestingTool.id,
            },
            { type: 'TOOL_CALL_ARGS', toolCallId, delta: JSON.stringify(selectedTool.args) },
            { type: 'TOOL_CALL_END', toolCallId },
          ]
        : [
            ...(withSteer
              ? steerMessages.flatMap((msg) => [
                  { type: 'TEXT_MESSAGE_START', messageId: msg.id, role: msg.role, name: msg.name },
                  { type: 'TEXT_MESSAGE_CONTENT', messageId: msg.id, delta: msg.content },
                  { type: 'TEXT_MESSAGE_END', messageId: msg.id },
                ])
              : []),
            { type: 'TEXT_MESSAGE_START', messageId: doneMessage.id, role: 'assistant' },
            { type: 'TEXT_MESSAGE_CONTENT', messageId: doneMessage.id, delta: answer },
            { type: 'TEXT_MESSAGE_END', messageId: doneMessage.id },
          ]),
      {
        type: 'RUN_FINISHED',
        ...run,
        outcome: interrupt ? { type: 'interrupt', interrupts: [slot()] } : { type: 'success' },
      },
    ]
    const encode = (event: (typeof events)[number]) => 'data: ' + JSON.stringify(event) + '\n\n'
    const body = withSteer
      ? new ReadableStream<Uint8Array>({
          start(controller) {
            const encoder = new TextEncoder()
            for (const event of events.slice(0, -1))
              controller.enqueue(encoder.encode(encode(event)))
            finishStream = () => {
              controller.enqueue(encoder.encode(encode(events[events.length - 1])))
              controller.close()
            }
          },
        })
      : events.map(encode).join('')
    return new Response(body, {
      headers: {
        'Content-Type': 'text/event-stream',
        'X-Run-Id': runId,
        'X-Moldy-Run-Id': physicalRunId,
        ...(commands.length === 1 && { 'X-Moldy-Input-Id': inputId }),
      },
    })
  }

  async function fetchFixture(input: RequestInfo | URL, init?: RequestInit) {
    const address = new URL(
      input instanceof Request ? input.url : String(input),
      'http://localhost',
    )
    const path = address.pathname
    const method = init?.method ?? 'GET'
    if (method !== 'GET') writes.push(path)
    if (method === 'GET' && path.endsWith('/ag-ui/snapshot')) {
      snapshotReads()
      if (delayNativeCheckpoint && phase === 'running') observedRunningCheckpoint()
      if (delayNativeCheckpoint && phase === 'interrupted') observedInterruption()
      if (phase === 'completed') observedCompletedSnapshot()
      return Response.json(snapshot())
    }
    if (method === 'GET' && path.endsWith('/ag-ui/stream')) {
      const runId = address.searchParams.get('runId')
      if (!runId || runId !== selectedRunId) return new Response(null, { status: 404 })
      streamReads.push(runId)
      if (delayNativeCheckpoint && phase === 'running') return streamResponse(runId, true)
      phase = 'completed'
      return streamResponse(runId, false)
    }
    if (method === 'GET' && path.endsWith('/run-inputs'))
      return Response.json(
        queueList(
          address.searchParams.get('input_id') === inputId
            ? [
                queuedInput({
                  id: inputId,
                  conversation_id: threadId,
                  attachment_ids: [],
                  input_payload: {
                    messages: [user()],
                  },
                }),
              ]
            : [],
        ),
      )
    if (method === 'GET' && path.endsWith('/child-tasks'))
      return Response.json({
        items: [],
        next_offset: null,
        enabled: true,
        allow_legacy_details: false,
      })
    if (method === 'POST' && path.endsWith('/followup-suggestion'))
      return Response.json({ suggestion: null })
    if (method !== 'POST' || path !== '/api/conversations/' + threadId + '/ag-ui/runs') {
      return Response.json({ detail: 'Unconfigured test endpoint' }, { status: 404 })
    }
    expect(init?.credentials).toBe('include')
    expect(new Headers(init?.headers).get('X-CSRF-Token')).toBe('synthetic-csrf')
    const command: RunAgentInput = JSON.parse(String(init?.body))
    expect(command.runId).not.toMatch(/\d/)
    expect(command.messages.map(({ id }) => id)).toEqual(command.messages.map(() => command.runId))
    commands.push(command)
    const isFirst = commands.length === 1
    if (isFirst) userId = command.messages.at(-1)?.id ?? ''
    if (delayNativeCheckpoint && !isFirst) {
      if (phase !== 'interrupted' || command.resume?.[0]?.interruptId !== pendingId)
        return Response.json({ detail: 'Interrupt is not currently actionable' }, { status: 409 })
      appliedResponses.push(command.resume[0].payload)
    }
    selectedRunId = command.runId
    if (!isFirst) physicalRunId = resumedPhysicalRunId
    const interrupted = isFirst && !textOnly
    phase = interrupted ? (delayNativeCheckpoint ? 'running' : 'interrupted') : 'completed'
    return streamResponse(command.runId, interrupted)
  }
  vi.stubGlobal('fetch', vi.fn(fetchFixture))
  return {
    finishStream: () => finishStream?.(),
    commands,
    streamReads,
    writes,
    observedRunningCheckpoint,
    appliedResponses,
    observedInterruption,
    observedCompletedSnapshot,
    withholdDecisionEvidence() {
      hasDecisionEvidence = false
    },
    commitInterrupt: (expiredAtCommit = false) => {
      expired = expiredAtCommit
      phase = 'interrupted'
    },
    snapshotReads,
    rotateApproval: () => {
      pendingId = 'current-approved-identity'
    },
  }
}
