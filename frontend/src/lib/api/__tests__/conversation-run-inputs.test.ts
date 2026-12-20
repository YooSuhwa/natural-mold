import { beforeEach, describe, expect, it, vi } from 'vitest'

const { apiFetch } = vi.hoisted(() => ({ apiFetch: vi.fn() }))

vi.mock('../client', () => ({ apiFetch }))

import { conversationRunInputsApi } from '../conversation-run-inputs'

const pendingInput = {
  id: 'input/one',
  conversation_id: 'conversation/one',
  run_id: null,
  client_request_id: 'request-1',
  source: 'chat',
  status: 'pending',
  priority: 0,
  position: 1,
  revision: 3,
  input_payload: { messages: [{ role: 'user', content: 'queued' }] },
  resource_context: [],
  attachment_ids: ['attachment-1'],
  checkpoint_id: null,
  claimed_at: null,
  created_at: '2026-09-06T00:00:00',
  updated_at: '2026-09-06T00:00:01',
}

describe('conversationRunInputsApi', () => {
  beforeEach(() => {
    apiFetch.mockReset()
  })

  it('distinguishes a feature from a versioned target and rejects mixed references', async () => {
    const target = {
      kind: 'agent',
      id: '30e27f7e-b276-4eec-a124-e432d341ccd3',
      revision: 'r1',
      position: 1,
    }
    const feature = { kind: 'feature', operation: 'task.start', position: 0 }
    const list = (refs: unknown[]) => ({
      queue_paused: false,
      items: [{ ...pendingInput, selection_refs: refs }],
    })
    apiFetch.mockResolvedValueOnce(list([feature, target]))
    expect(
      (await conversationRunInputsApi.list('conversation/one')).items[0].selection_refs,
    ).toEqual([feature, target])
    for (const invalid of [
      { ...feature, id: target.id },
      { kind: 'agent', position: 1 },
      { ...target, position: 256 },
    ]) {
      apiFetch.mockResolvedValueOnce(list([invalid]))
      await expect(conversationRunInputsApi.list('conversation/one')).rejects.toThrow()
    }
  })

  it('parses the authoritative queue list when the response is valid', async () => {
    apiFetch.mockResolvedValue({ queue_paused: false, items: [pendingInput] })

    const result = await conversationRunInputsApi.list('conversation/one')

    expect(apiFetch).toHaveBeenCalledWith('/api/conversations/conversation%2Fone/run-inputs')
    expect(result.items[0]?.attachment_ids).toEqual(['attachment-1'])
  })

  it('sends revisioned edit, delete, reorder, and promotion mutations', async () => {
    apiFetch
      .mockResolvedValueOnce(pendingInput)
      .mockResolvedValueOnce({ ...pendingInput, status: 'canceled' })
      .mockResolvedValueOnce([pendingInput])
      .mockResolvedValueOnce({ ...pendingInput, priority: 100 })

    await conversationRunInputsApi.edit('conversation/one', 'input/one', {
      expectedRevision: 3,
      input: { messages: [{ role: 'user', content: 'edited' }] },
    })
    await conversationRunInputsApi.remove('conversation/one', 'input/one', 4)
    await conversationRunInputsApi.reorder('conversation/one', [
      { id: 'input/two', revision: 2 },
      { id: 'input/one', revision: 4 },
    ])
    await conversationRunInputsApi.promote('conversation/one', 'input/one', 5)

    expect(apiFetch.mock.calls).toEqual([
      [
        '/api/conversations/conversation%2Fone/run-inputs/input%2Fone',
        {
          method: 'PATCH',
          body: JSON.stringify({
            expected_revision: 3,
            input: { messages: [{ role: 'user', content: 'edited' }] },
          }),
        },
      ],
      [
        '/api/conversations/conversation%2Fone/run-inputs/input%2Fone?expected_revision=4',
        { method: 'DELETE' },
      ],
      [
        '/api/conversations/conversation%2Fone/run-inputs/reorder',
        {
          method: 'POST',
          body: JSON.stringify({
            ordered_input_ids: ['input/two', 'input/one'],
            expected_revisions: { 'input/two': 2, 'input/one': 4 },
          }),
        },
      ],
      [
        '/api/conversations/conversation%2Fone/run-inputs/input%2Fone/promote',
        { method: 'POST', body: JSON.stringify({ expected_revision: 5 }) },
      ],
    ])
  })

  it('rejects malformed queue responses at the API boundary', async () => {
    apiFetch.mockResolvedValue({ queue_paused: false, items: [{ ...pendingInput, revision: 0 }] })

    const result = conversationRunInputsApi.list('conversation/one')

    await expect(result).rejects.toMatchObject({ name: 'ZodError' })
  })

  it('parses only bounded public resource references outside the sanitized input payload', async () => {
    const reference = {
      kind: 'artifact',
      id: '11111111-1111-4111-8111-111111111111',
      version_id: '22222222-2222-4222-8222-222222222222',
      label: 'Pinned report',
    } as const
    apiFetch.mockResolvedValue({
      queue_paused: false,
      items: [{ ...pendingInput, resource_context: [reference] }],
    })

    const result = await conversationRunInputsApi.list('conversation/one')

    expect(result.items[0]?.resource_context).toEqual([reference])
    expect(result.items[0]?.input_payload).not.toHaveProperty('resource_context')
  })

  it('rejects private, path-bearing, or non-artifact version references', async () => {
    apiFetch.mockResolvedValue({
      queue_paused: false,
      items: [
        {
          ...pendingInput,
          resource_context: [
            {
              kind: 'file',
              id: '11111111-1111-4111-8111-111111111111',
              version_id: '22222222-2222-4222-8222-222222222222',
              path: '/tmp/private',
            },
          ],
        },
      ],
    })

    await expect(conversationRunInputsApi.list('conversation/one')).rejects.toMatchObject({
      name: 'ZodError',
    })
  })

  it('resumes the durable queue through its explicit owner-scoped endpoint', async () => {
    apiFetch.mockResolvedValue({ queue_paused: false, items: [pendingInput] })

    const result = await conversationRunInputsApi.resume('conversation/one')

    expect(apiFetch).toHaveBeenCalledWith(
      '/api/conversations/conversation%2Fone/run-inputs/resume',
      { method: 'POST' },
    )
    expect(result.queue_paused).toBe(false)
  })
})

it('binds the same action to retries and distinguishes null predecessor from apply', async () => {
  apiFetch.mockReset()
  apiFetch.mockResolvedValue(pendingInput)
  const actionId = crypto.randomUUID()
  const input = { messages: [{ role: 'user', id: pendingInput.id, content: 'updated' }] }
  for (let attempt = 0; attempt < 2; attempt++) {
    await conversationRunInputsApi.edit('conversation/one', pendingInput.id, {
      actionId,
      expectedRevision: 3,
      input,
    })
    expect(JSON.parse(apiFetch.mock.calls[attempt][1].body)).toEqual({
      action_id: actionId,
      expected_revision: 3,
      input,
    })
  }
  const next = crypto.randomUUID()
  await conversationRunInputsApi.promote('conversation/one', pendingInput.id, 4, undefined, {
    actionId: next,
    expectedPredecessorRunId: null,
  })
  expect(JSON.parse(apiFetch.mock.calls[2][1].body)).toEqual({
    action_id: next,
    expected_revision: 4,
    expected_predecessor_run_id: null,
  })
  const apply = crypto.randomUUID()
  await conversationRunInputsApi.promote('conversation/one', pendingInput.id, 4, 'current', {
    actionId: apply,
  })
  expect(JSON.parse(apiFetch.mock.calls[3][1].body)).toEqual({
    action_id: apply,
    expected_revision: 4,
    target_run_id: 'current',
  })
})
