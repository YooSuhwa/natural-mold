import { expect, it, vi } from 'vitest'
import { conversationRunSteersApi } from '../conversation-run-steers'
import { apiFetch } from '../client'

vi.mock('../client', () => ({ apiFetch: vi.fn() }))

it('loads an older window by sequence and submits text to the exact encoded run', async () => {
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
  vi.mocked(apiFetch).mockResolvedValueOnce([row]).mockResolvedValueOnce(row)
  const signal = new AbortController().signal

  const earlier = await conversationRunSteersApi.listBefore('conversation/one', 13, signal)
  // An older server sends neither field.
  expect(earlier).toEqual([{ ...row, attachment_ids: [], resources: [] }])
  expect(apiFetch).toHaveBeenNthCalledWith(
    1,
    '/api/conversations/conversation%2Fone/steers?before_sequence=13&limit=50',
    { signal },
  )
  await conversationRunSteersApi.submit('conversation/one', {
    runId: 'run/one',
    requestId: 'request',
    text: row.text,
  })
  expect(apiFetch).toHaveBeenNthCalledWith(
    2,
    '/api/conversations/conversation%2Fone/runs/run%2Fone/steers',
    {
      method: 'POST',
      body: JSON.stringify({
        client_request_id: 'request',
        text: row.text,
        queue_if_completed: true,
      }),
    },
  )
})

it('sends attachments and references only when the instruction has them', async () => {
  const reference = { kind: 'file', id: '11111111-1111-4111-8111-111111111111' } as const
  const row = {
    id: 'steer',
    conversation_id: 'conversation',
    client_request_id: 'request',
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
  vi.mocked(apiFetch).mockReset().mockResolvedValue(row)

  const sent = await conversationRunSteersApi.submit('conversation', {
    runId: 'run',
    requestId: 'request',
    text: row.text,
    attachmentIds: ['upload-A'],
    resourceContext: [reference],
  })
  expect(sent).toEqual(row)
  expect(JSON.parse(String(vi.mocked(apiFetch).mock.calls[0][1]?.body))).toEqual({
    client_request_id: 'request',
    text: row.text,
    queue_if_completed: true,
    attachments: [{ id: 'upload-A' }],
    resource_context: [reference],
  })

  await conversationRunSteersApi.submit('conversation', {
    runId: 'run',
    requestId: 'request-2',
    text: row.text,
    attachmentIds: [],
    resourceContext: [],
  })
  expect(JSON.parse(String(vi.mocked(apiFetch).mock.calls[1][1]?.body))).toEqual({
    client_request_id: 'request-2',
    text: row.text,
    queue_if_completed: true,
  })
})
