import { createHash, webcrypto } from 'node:crypto'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { csrfStore } from '@/lib/auth/csrf'
import { beginOrgSwitch, finishOrgSwitch } from '@/lib/org-scope/org-scope-signal'
import { type RoomFileVersion } from '@/lib/types/room-file'
import { roomFilesApi } from '../room-files'

const room = '009a2d77-7196-431a-9b6f-bb6a176df45d'
const assignment = 'ef03cedb-2ec4-4673-a100-fe398ea31a66'
const command = '5449b0d4-3816-46e7-9804-b1466d161716'
const body = '공개할 본문'
const version: RoomFileVersion = {
  id: 'b56c84a8-86a9-4cd5-b513-fbc0993c2974',
  file_id: 'e2a7d4b9-e904-4422-9253-af2a1d83c34c',
  version: 1,
  name: '공용.md',
  media_type: 'text/markdown',
  byte_size: Buffer.byteLength(body),
  sha256: createHash('sha256').update(body).digest('hex'),
  created_at: '2026-12-03T05:24:30Z',
}
const shared = {
  ...version,
  source_kind: 'reference',
  author: null,
  related_assignment_id: null,
  can_revoke: false,
}
const base = `http://localhost:8001/api/rooms/${room}/files`
const fetcher = vi.fn<typeof fetch>()

beforeEach(() => {
  fetcher.mockReset()
  vi.stubGlobal('fetch', fetcher)
  vi.stubGlobal('crypto', webcrypto)
  csrfStore.set('room-file-test')
})
afterEach(() => {
  csrfStore.clear()
  vi.unstubAllGlobals()
})

it('reads only the visible version projection from the selected room or assignment', async () => {
  fetcher.mockResolvedValueOnce(Response.json({ items: [version] }))
  fetcher.mockResolvedValueOnce(
    Response.json({ items: [{ ...shared, source_conversation_id: room }] }),
  )
  await expect(roomFilesApi.candidates(room, assignment)).resolves.toEqual({ items: [version] })
  expect(fetcher.mock.calls[0][0]).toBe(`${base}/candidates?assignment_id=${assignment}&cv=2`)
  expect(fetcher.mock.calls[0][1]).toMatchObject({ cache: 'no-store', credentials: 'include' })
  await expect(roomFilesApi.list(room)).rejects.toThrow()
})

it('previews the exact protected candidate bytes and publishes the selected version and hash', async () => {
  fetcher.mockResolvedValueOnce(new Response(body))
  fetcher.mockResolvedValueOnce(Response.json(shared))
  await expect(roomFilesApi.preview(room, version, true)).resolves.toBe(body)
  await roomFilesApi.publish(room, version, command)
  expect(fetcher.mock.calls[0][0]).toBe(`${base}/candidates/${version.id}/preview?cv=2`)
  const [path, init] = fetcher.mock.calls[1]
  expect(path).toBe(`${base}/candidates/${version.id}/publish`)
  expect(new Headers(init?.headers).get('X-CSRF-Token')).toBe('room-file-test')
  expect(JSON.parse(String(init?.body))).toEqual({
    client_request_id: command,
    sha256: version.sha256,
  })
})

it('rejects mismatched bytes, malformed UTF-8, and withdrawn versions before returning content', async () => {
  fetcher.mockResolvedValueOnce(new Response(body))
  await expect(
    roomFilesApi.download(room, { ...version, sha256: '0'.repeat(64) }),
  ).rejects.toMatchObject({ status: 409 })
  const bytes = Uint8Array.of(255)
  const invalid = {
    ...version,
    byte_size: 1,
    sha256: createHash('sha256').update(bytes).digest('hex'),
  }
  fetcher.mockResolvedValueOnce(new Response(bytes))
  await expect(roomFilesApi.preview(room, invalid, false)).rejects.toMatchObject({ status: 415 })
  fetcher.mockResolvedValueOnce(
    Response.json({ detail: { code: 'ROOM_FILE_UNAVAILABLE' } }, { status: 404 }),
  )
  await expect(roomFilesApi.preview(room, version, false)).rejects.toMatchObject({ status: 404 })
})

it('registers a successor under a stable command ID, then withdraws just that version', async () => {
  const bytes = new TextEncoder().encode(body)
  const file = Object.assign(new File([body], version.name), {
    arrayBuffer: async () => bytes.buffer,
  })
  fetcher.mockResolvedValueOnce(Response.json(shared))
  await roomFilesApi.register(room, file, command, version)
  const [path, init] = fetcher.mock.calls[0]
  expect(path).toBe(base)
  const headers = new Headers(init?.headers)
  expect(headers.get('X-Room-File-Id')).toBe(version.file_id)
  expect(headers.get('X-Expected-Version')).toBe('1')
  expect(headers.get('X-Room-Filename')).toBe(encodeURIComponent(version.name))
  expect(headers.get('X-Client-Request-Id')).toBe(command)
  expect(headers.get('Content-Type')).toBe('text/markdown')
  expect(Array.from(new Uint8Array(init?.body as ArrayBuffer))).toEqual(Array.from(bytes))
  fetcher.mockResolvedValueOnce(new Response(null, { status: 204 }))
  await roomFilesApi.withdraw(room, version.id, command)
  expect(fetcher.mock.calls[1][0]).toBe(`${base}/${version.id}`)
  expect(fetcher.mock.calls[1][1]?.method).toBe('DELETE')
  expect(new Headers(fetcher.mock.calls[1][1]?.headers).get('X-Client-Request-Id')).toBe(command)
})

it('refuses unsupported uploads and drops a file prepared under a retired organization', async () => {
  await expect(
    roomFilesApi.register(room, new File(['markup'], 'page.html'), command),
  ).rejects.toMatchObject({ status: 415 })
  const file = Object.assign(new File([body], version.name), {
    arrayBuffer: async () => {
      beginOrgSwitch()
      finishOrgSwitch()
      return new TextEncoder().encode(body).buffer
    },
  })
  await expect(roomFilesApi.register(room, file, command)).rejects.toMatchObject({
    name: 'AbortError',
  })
  expect(fetcher).not.toHaveBeenCalled()
})

it('renames the reviewed version under the same file without sending or reading its bytes', async () => {
  const renamed = { ...shared, id: assignment, name: '수정된 이름.md', version: 3 }
  fetcher.mockResolvedValueOnce(Response.json(renamed))
  await expect(roomFilesApi.rename(room, version, '새 이름.md', command)).resolves.toEqual(renamed)
  const [path, request] = fetcher.mock.calls[0]
  expect(path).toBe(`${base}/${version.id}/rename`)
  expect(request?.method).toBe('POST')
  expect(JSON.parse(String(request?.body))).toEqual({
    name: '새 이름.md',
    expected_version: 1,
    client_request_id: command,
  })
})
