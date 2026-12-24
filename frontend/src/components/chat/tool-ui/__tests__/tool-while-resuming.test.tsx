import { HttpAgent } from '@ag-ui/client'
import {
  AssistantRuntimeProvider,
  MessagePrimitive,
  ThreadPrimitive,
  type AssistantRuntime,
} from '@assistant-ui/react'
import { useAgUiRuntime } from '@assistant-ui/react-ag-ui'
import { act } from '@testing-library/react'
import { useEffect } from 'react'
import { afterEach, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '../../../../../tests/test-utils'
import { GenericToolFallback } from '../generic-tool-ui'
import { ToolMessageScope } from '../tool-expansion'

const threadId = '5963aae2-8aa7-47be-865e-95382bb2d596'
const interrupt = {
  id: 'approval',
  reason: 'moldy.tool_approval',
  message: '실행할까요?',
  toolCallId: 'send',
  metadata: {},
}

type Runtime = ReturnType<typeof useAgUiRuntime>

function Chat({ agent, onRuntime }: { agent: HttpAgent; onRuntime: (runtime: Runtime) => void }) {
  const runtime = useAgUiRuntime({
    agent,
    resumeTranscript: 'appended',
    autoCancelPendingToolCalls: false,
  })
  useEffect(() => onRuntime(runtime), [onRuntime, runtime])
  return (
    <AssistantRuntimeProvider runtime={runtime as AssistantRuntime}>
      <ThreadPrimitive.Messages
        components={{
          UserMessage: () => null,
          AssistantMessage: () => (
            <ToolMessageScope>
              <MessagePrimitive.Parts components={{ tools: { Fallback: GenericToolFallback } }} />
            </ToolMessageScope>
          ),
        }}
      />
    </AssistantRuntimeProvider>
  )
}

afterEach(() => vi.unstubAllGlobals())

it('still shows the other calls of an approved answer as running', async () => {
  const encoder = new TextEncoder()
  vi.stubGlobal('fetch', async (url: RequestInfo | URL, init?: RequestInit) => {
    const { runId, resume } = await new Request(url, init).json()
    const started = { type: 'RUN_STARTED', threadId, runId, protocolVersion: '1.0' }
    const call = (toolCallId: string, toolCallName: string) => [
      { type: 'TOOL_CALL_START', toolCallId, toolCallName, parentMessageId: 'answer' },
      { type: 'TOOL_CALL_ARGS', toolCallId, delta: '{"to":"a"}' },
      { type: 'TOOL_CALL_END', toolCallId },
    ]
    const events = resume?.length
      ? [started]
      : [
          started,
          { type: 'TEXT_MESSAGE_START', messageId: 'answer', role: 'assistant' },
          { type: 'TEXT_MESSAGE_END', messageId: 'answer' },
          ...call('send', 'gmail_send'),
          ...call('read', 'sheet_read'),
          {
            type: 'RUN_FINISHED',
            threadId,
            runId,
            outcome: { type: 'interrupt', interrupts: [interrupt] },
          },
        ]
    const body = new ReadableStream({
      start(controller) {
        for (const event of events)
          controller.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`))
        if (!resume?.length) controller.close()
      },
    })
    return new Response(body, { headers: { 'content-type': 'text/event-stream' } })
  })
  const onRuntime = vi.fn<(runtime: Runtime) => void>()
  render(
    <Chat
      agent={new HttpAgent({ threadId, url: 'http://localhost/runs' })}
      onRuntime={onRuntime}
    />,
  )
  const runtime = () => {
    const latest = onRuntime.mock.lastCall?.[0]
    if (!latest) throw new Error('The chat runtime is not ready')
    return latest
  }
  await act(async () =>
    runtime().thread.append({ role: 'user', content: [{ type: 'text', text: '보내 줘' }] }),
  )
  await waitFor(() => expect(runtime().unstable_getPendingInterrupts()).toHaveLength(1))

  act(() => {
    void runtime().unstable_submitInterruptResponses([
      {
        interruptId: 'approval',
        status: 'resolved',
        payload: { decisions: [{ type: 'approve' }] },
      },
    ])
  })
  await waitFor(() => expect(runtime().thread.getState().messages).toHaveLength(3))

  expect(runtime().thread.getState().isRunning).toBe(true)
  expect(screen.queryByText('결과 미확인')).not.toBeInTheDocument()
  expect(screen.getAllByText('호출 중...')).toHaveLength(2)
})
