import { beforeEach, expect, it, vi } from 'vitest'
import { conversationRunSteersApi } from '../conversation-run-steers'
import { apiFetch, apiFetchResponse } from '../client'

vi.mock('../client', () => ({ apiFetch: vi.fn(), apiFetchResponse: vi.fn() }))

beforeEach(() => vi.resetAllMocks())

it.each([
  undefined,
  {
    main_conversation_id: 'b8d9b683-3ec1-4365-8284-724d307db5d7',
    main_generation: 3,
    context_revision: 1,
    checkpoint_id: null,
  },
])('accepts a steer acknowledgement independently of the target chat stream (%j)', async (main) => {
  const conversationId = 'ada8c84c-07ff-4b89-bca3-09e8820e8760'
  const requestId = '68b21e43-fded-4b0a-b2c4-3d62801246ec'
  const targetRunId = '696c9929-9f05-4652-9c0a-b2c36396e0a1'
  const controlId = `mctl1:steer:${requestId}`
  const row = {
    id: '9082ad5a-829f-4cd1-a0d7-174a3b374dc3',
    conversation_id: conversationId,
    client_request_id: requestId,
    run_id: targetRunId,
    sequence: 9,
    text: 'Include citations',
    status: 'pending',
    applied_at: null,
    created_at: '2026-12-01T10:01:01Z',
    queued_input_id: null,
  }
  const events = [
    { type: 'RUN_STARTED', threadId: conversationId, runId: controlId },
    {
      type: 'CUSTOM',
      name: 'moldy.command_receipt',
      value: {
        operation: 'steer',
        requestId,
        receiptId: row.id,
        status: row.status,
        receipt: row,
      },
    },
    {
      type: 'RUN_FINISHED',
      threadId: conversationId,
      runId: controlId,
      outcome: { type: 'success' },
    },
  ]
  vi.mocked(apiFetchResponse).mockResolvedValueOnce(
    new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
      headers: { 'Content-Type': 'text/event-stream' },
    }),
  )

  await expect(
    conversationRunSteersApi.submit(conversationId, {
      runId: targetRunId,
      main,
      requestId,
      text: row.text,
    }),
  ).resolves.toMatchObject(row)
  expect(apiFetchResponse).toHaveBeenCalledTimes(1)
  const [url, options] = vi.mocked(apiFetchResponse).mock.calls[0]
  expect(url).toBe(`/api/conversations/${conversationId}/ag-ui/runs`)
  expect(JSON.parse(String(options?.body))).toMatchObject({
    threadId: conversationId,
    runId: controlId,
    messages: [],
    forwardedProps: {
      moldy: {
        operation: 'steer',
        targetRunId,
        requestId,
        queueIfCompleted: true,
        ...(main ? { main } : {}),
      },
    },
  })
})

it('loads an older window by sequence for the exact encoded conversation', async () => {
  const row = {
    id: 'steer',
    conversation_id: 'conversation/one',
    client_request_id: 'request',
    run_id: 'run/one',
    sequence: 12,
    text: 'Domestic cases only',
    status: 'applied',
    applied_at: '2026-11-27T10:01:02Z',
    created_at: '2026-11-27T10:01:01Z',
    queued_input_id: null,
  }
  vi.mocked(apiFetch).mockResolvedValueOnce([row])
  const signal = new AbortController().signal

  const earlier = await conversationRunSteersApi.listBefore('conversation/one', 13, signal)
  expect(earlier).toEqual([{ ...row, attachment_ids: [], resources: [] }])
  expect(apiFetch).toHaveBeenNthCalledWith(
    1,
    '/api/conversations/conversation%2Fone/steers?before_sequence=13&limit=50',
    { signal },
  )
})

it('sends attachments and references only when the instruction has them', async () => {
  const reference = { kind: 'file', id: '11111111-1111-4111-8111-111111111111' } as const
  const row = {
    id: '9082ad5a-829f-4cd1-a0d7-174a3b374dc3',
    conversation_id: 'conversation',
    client_request_id: '68b21e43-fded-4b0a-b2c4-3d62801246ec',
    run_id: 'run',
    sequence: 1,
    text: 'Use the brief',
    status: 'pending',
    applied_at: null,
    created_at: '2026-11-27T10:01:01Z',
    queued_input_id: null,
    attachment_ids: ['upload-A'],
    resources: [reference],
  }
  vi.mocked(apiFetchResponse).mockImplementation(async (_path, options) => {
    const input = JSON.parse(String(options?.body))
    const requestId = input.forwardedProps.moldy.requestId
    const data = { threadId: input.threadId, runId: input.runId }
    const events = [
      { type: 'RUN_STARTED', ...data },
      {
        type: 'CUSTOM',
        name: 'moldy.command_receipt',
        value: {
          operation: 'steer',
          requestId,
          receiptId: row.id,
          status: row.status,
          receipt: { ...row, client_request_id: requestId },
        },
      },
      { type: 'RUN_FINISHED', ...data, outcome: { type: 'success' } },
    ]
    return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
      headers: { 'Content-Type': 'text/event-stream' },
    })
  })

  const sent = await conversationRunSteersApi.submit('conversation', {
    runId: 'run',
    requestId: row.client_request_id,
    text: row.text,
    attachmentIds: ['upload-A'],
    resourceContext: [reference],
  })
  expect(sent).toEqual(row)
  expect(
    JSON.parse(String(vi.mocked(apiFetchResponse).mock.calls[0][1]?.body)).forwardedProps.moldy,
  ).toMatchObject({ attachmentIds: ['upload-A'], resourceContext: { resources: [reference] } })

  await conversationRunSteersApi.submit('conversation', {
    runId: 'run',
    requestId: 'b3403eb1-57a7-4608-87c6-32a9c048c36c',
    text: row.text,
    attachmentIds: [],
    resourceContext: [],
  })
  expect(
    JSON.parse(String(vi.mocked(apiFetchResponse).mock.calls[1][1]?.body)).forwardedProps.moldy,
  ).not.toHaveProperty('attachmentIds')
  expect(
    JSON.parse(String(vi.mocked(apiFetchResponse).mock.calls[1][1]?.body)).forwardedProps.moldy,
  ).not.toHaveProperty('resourceContext')
})
