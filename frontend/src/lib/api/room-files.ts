import {
  ROOM_FILE_MAX_BYTES,
  isRoomFileName,
  roomFileList,
  roomCandidateFileList,
  publicRoomFileVersion,
  type RoomFileVersion,
} from '@/lib/types/room-file'
import { withOrgScopeSignal } from '@/lib/org-scope/org-scope-signal'
import { apiFetch, apiFetchResponse } from './client'
import { ApiError, throwApiError } from './errors'

const filesPath = (roomId: string) => `/api/rooms/${encodeURIComponent(roomId)}/files`

function decodeText(bytes: ArrayBuffer): string {
  try {
    const text = new TextDecoder('utf-8', { fatal: true }).decode(bytes)
    if (!text.includes('\0')) return text
  } catch {
    // Reject undecodable bytes even when the OS labeled the file as text.
  }
  throw new ApiError(415, 'ROOM_FILE_UNSUPPORTED', 'Invalid UTF-8 text')
}

async function readJson(path: string, options: RequestInit = {}): Promise<unknown> {
  const signal = withOrgScopeSignal(path, options.signal)
  const result = await apiFetch<unknown>(path, { ...options, cache: 'no-store', signal })
  signal?.throwIfAborted()
  return result
}

async function readVersion(
  path: string,
  version: RoomFileVersion,
  signal?: AbortSignal,
): Promise<ArrayBuffer> {
  const scoped = withOrgScopeSignal(path, signal)
  const response = await apiFetchResponse(path, { cache: 'no-store', signal: scoped })
  if (!response.ok) await throwApiError(response, 'ROOM_FILE_UNAVAILABLE')
  const bytes = await response.arrayBuffer()
  if (bytes.byteLength === version.byte_size && bytes.byteLength <= ROOM_FILE_MAX_BYTES) {
    const digest = await crypto.subtle.digest('SHA-256', bytes)
    scoped?.throwIfAborted()
    const hash = Array.from(new Uint8Array(digest), (byte) =>
      byte.toString(16).padStart(2, '0'),
    ).join('')
    if (hash === version.sha256) return bytes
  }
  throw new ApiError(409, 'ROOM_FILE_VERSION_MISMATCH', 'File version changed')
}

export const roomFilesApi = {
  async list(roomId: string, signal?: AbortSignal) {
    return roomFileList.parse(await readJson(filesPath(roomId), { signal }))
  },
  async candidates(
    roomId: string,
    assignmentId: string,
    signal?: AbortSignal,
    exactAttempt = false,
  ) {
    const params = new URLSearchParams({ assignment_id: assignmentId })
    if (exactAttempt) params.set('exact_attempt', 'true')
    return roomCandidateFileList.parse(
      await readJson(`${filesPath(roomId)}/candidates?${params}`, { signal }),
    )
  },
  async preview(
    roomId: string,
    version: RoomFileVersion,
    candidate: boolean,
    signal?: AbortSignal,
  ) {
    const base = filesPath(roomId) + (candidate ? '/candidates' : '')
    const bytes = await readVersion(
      `${base}/${encodeURIComponent(version.id)}/preview`,
      version,
      signal,
    )
    return decodeText(bytes)
  },
  async download(roomId: string, version: RoomFileVersion, signal?: AbortSignal): Promise<Blob> {
    const path = `${filesPath(roomId)}/${encodeURIComponent(version.id)}/download`
    const bytes = await readVersion(path, version, signal)
    decodeText(bytes)
    return new Blob([bytes], { type: version.media_type })
  },
  async register(
    roomId: string,
    file: File,
    clientRequestId: string,
    previous?: RoomFileVersion,
    signal?: AbortSignal,
  ): Promise<RoomFileVersion> {
    const path = filesPath(roomId)
    const scoped = withOrgScopeSignal(path, signal)
    const name = file.name.normalize('NFC')
    const mediaType = name.toLowerCase().endsWith('.md') ? 'text/markdown' : 'text/plain'
    const mime = file.type
      .toLowerCase()
      .split(';')
      .map((part) => part.trim())
    if (
      !isRoomFileName(name) ||
      (mime[0] && mime[0] !== mediaType) ||
      mime.length > 2 ||
      (mime.length === 2 && mime[1] !== 'charset=utf-8')
    ) {
      throw new ApiError(415, 'ROOM_FILE_UNSUPPORTED', 'Unsupported file')
    }
    if (file.size > ROOM_FILE_MAX_BYTES) {
      throw new ApiError(413, 'ROOM_FILE_TOO_LARGE', 'File exceeds the room limit')
    }
    const body = await file.arrayBuffer()
    decodeText(body)
    scoped?.throwIfAborted()
    const headers = new Headers({
      'Content-Type': mediaType,
      'X-Room-Filename': encodeURIComponent(name),
      'X-Client-Request-Id': clientRequestId,
    })
    if (previous) {
      headers.set('X-Room-File-Id', previous.file_id)
      headers.set('X-Expected-Version', String(previous.version))
    }
    return publicRoomFileVersion.parse(
      await readJson(path, { method: 'POST', body, headers, signal: scoped }),
    )
  },
  async publish(
    roomId: string,
    reviewed: RoomFileVersion,
    clientRequestId: string,
    signal?: AbortSignal,
  ): Promise<RoomFileVersion> {
    const path = `${filesPath(roomId)}/candidates/${encodeURIComponent(reviewed.id)}/publish`
    const body = JSON.stringify({ client_request_id: clientRequestId, sha256: reviewed.sha256 })
    return publicRoomFileVersion.parse(await readJson(path, { method: 'POST', body, signal }))
  },
  async rename(
    roomId: string,
    previous: RoomFileVersion,
    name: string,
    clientRequestId: string,
    signal?: AbortSignal,
  ): Promise<RoomFileVersion> {
    const path = `${filesPath(roomId)}/${encodeURIComponent(previous.id)}/rename`
    const body = JSON.stringify({
      client_request_id: clientRequestId,
      expected_version: previous.version,
      name: name.normalize('NFC'),
    })
    return publicRoomFileVersion.parse(await readJson(path, { method: 'POST', body, signal }))
  },
  async withdraw(roomId: string, versionId: string, clientRequestId: string, signal?: AbortSignal) {
    const path = `${filesPath(roomId)}/${encodeURIComponent(versionId)}`
    await readJson(path, {
      method: 'DELETE',
      headers: { 'X-Client-Request-Id': clientRequestId },
      signal,
    })
  },
}
