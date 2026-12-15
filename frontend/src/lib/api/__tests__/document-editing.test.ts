import { expect, it, vi } from 'vitest'
import { listArtifactVersions } from '../artifacts'
import { apiFetch } from '../client'
import { editorFor, receiveEditorEvents } from '../document-editing'

vi.mock('../client', () => ({ apiFetch: vi.fn() }))

it('keeps older servers and incompatible versions in the reader', () => {
  const md = {
    view: true,
    select: true,
    edit: true,
    max_bytes: 100,
    operations: ['direct_edit'],
    conversions: [],
  }
  const flags = { formats: {}, editor_protocol: 1, editors: { md }, revisions: true }
  expect(editorFor({ formats: {} }, 'md')).toBeUndefined()
  expect(editorFor({ ...flags, editor_protocol: 2 }, 'md')).toBeUndefined()
  expect(editorFor({ ...flags, revisions: false }, 'md')).toBeUndefined()
  expect(editorFor(flags, '.MD')).toEqual(md)
})

it('only accepts valid session messages in sequence and drops late results', () => {
  const session = crypto.randomUUID()
  const result = vi.fn()
  const input = receiveEditorEvents(session, result)
  const msg = {
    type: 'SELECTION_CHANGED',
    protocol: 1,
    session_id: session,
    request_id: crypto.randomUUID(),
    seq: 1,
    payload: { kind: 'text', start: 4, end: 8 },
  }
  for (const invalid of [
    { protocol: 2 },
    { session_id: crypto.randomUUID() },
    { seq: 3 },
    { type: 'EXECUTE' },
    { payload: { kind: 'text', start: 8, end: 4 } },
    { payload: { ...msg.payload, url: 'invalid' } },
  ]) {
    input.receive({ ...msg, ...invalid })
  }
  expect(result).not.toHaveBeenCalled()
  input.receive(msg)
  input.receive(msg)
  expect(result).toHaveBeenCalledWith(msg)
  input.dispose()
  input.receive({ ...msg, seq: 2 })
  expect(result).toHaveBeenCalledTimes(1)
})

it.each(['ok', 'repeat', 'changed'])(
  'reads over 100 versions and detects cursor or head changes (%s)',
  async (mode) => {
    const api = vi.mocked(apiFetch)
    api.mockReset()
    const current = { version_id: 'v101' }
    const items = Array.from({ length: 100 }, (_, i) => ({ version_id: 'v' + (101 - i) }))
    api.mockResolvedValueOnce({ current, items, next_cursor: '2' }).mockResolvedValueOnce({
      current: mode === 'changed' ? { version_id: 'v102' } : current,
      items: [{ version_id: 'v1' }],
      next_cursor: mode === 'repeat' ? '2' : null,
    })
    const page = listArtifactVersions('document', new AbortController().signal)
    if (mode === 'ok') expect((await page).items[100].version_id).toBe('v1')
    else await expect(page).rejects.toThrow('Version history changed')
    expect(api.mock.calls[1][0]).toContain('cursor=2')
  },
)
