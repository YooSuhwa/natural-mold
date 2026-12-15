import type { ArtifactSummary } from '@/lib/types'
import { listArtifactVersions } from './artifacts'
import { apiFetch } from './client'
import { uploadFile } from './uploads'
import { EDITOR_PROTOCOL } from './document-editing'
import { readDocumentBytes } from './document-source'
import pin from './text-engine.json'

export async function sha256(bytes: ArrayBuffer) {
  const hash = await crypto.subtle.digest('SHA-256', bytes)
  return Array.from(new Uint8Array(hash), (n) => n.toString(16).padStart(2, '0')).join('')
}

export function decodeSource(bytes: ArrayBuffer) {
  const source = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(bytes)
  const crlf = source.includes('\r\n')
  if (source.includes('\0') || /\r(?!\n)/.test(source) || (crlf && /(^|[^\r])\n/.test(source))) {
    throw Error('Unsupported text encoding')
  }
  const bom = source.startsWith('\uFEFF') ? '\uFEFF' : ''
  const text = source.slice(bom.length).replaceAll('\r\n', '\n')
  return {
    text,
    encode: (value: string) =>
      new TextEncoder().encode(bom + (crlf ? value.replaceAll('\n', '\r\n') : value)),
  }
}

export async function loadTextEngine(signal: AbortSignal) {
  const response = await fetch('/document-engines/' + pin.build + '/text.js', {
    signal,
    credentials: 'same-origin',
    redirect: 'error',
  })
  if (!response.ok) throw Error('Editor unavailable')
  const bytes = await response.arrayBuffer()
  if ((await sha256(bytes)) !== pin.script) throw Error('Editor mismatch')
  const code = new TextDecoder().decode(bytes)
  if (/<\/script/i.test(code)) throw Error('Invalid editor bundle')
  return `<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"><style>html,body,#root,.source{margin:0;height:100%}</style><div id="root"></div><script>${code}</script>`
}

type Session = {
  session_id: string
  engine_build: string
  expires_at: string
  operations: string[]
}

export function closeSession(id: string, session: string) {
  return apiFetch<void>(`/api/artifacts/${id}/edit-sessions/${session}`, {
    method: 'DELETE',
  }).catch(() => undefined)
}

export type ImageChoice = { file: File; path: string }
export type DocumentImage = { attachment_id: string; path: string; sha256: string }

export function validImages(items: ImageChoice[]) {
  return (
    items.length <= 16 &&
    new Set(items.map((i) => i.path)).size === items.length &&
    items.reduce((n, item) => n + item.file.size, 0) <= 4 * 1024 ** 2 &&
    items.every(
      ({ path, file }) =>
        path.length <= 256 &&
        !/[:\\?#%]/.test(path) &&
        path.split('/').every((part) => part !== '' && part !== '.' && part !== '..') &&
        path.split('/').at(-1) === file.name &&
        file.size > 0 &&
        /^(image\/(png|jpeg|webp|gif))$/.test(file.type),
    )
  )
}

export async function uploadImages(items: ImageChoice[], signal: AbortSignal) {
  if (!validImages(items)) throw Error('Unsupported image selection')
  const result: DocumentImage[] = []
  for (const { path, file } of items) {
    const digest = await sha256(await file.arrayBuffer())
    const uploaded = await uploadFile(file, signal)
    if (uploaded.filename !== file.name || uploaded.size_bytes !== file.size)
      throw Error('Unexpected upload')
    result.push({ attachment_id: uploaded.id, path, sha256: digest })
  }
  return result
}

export async function openDocument(
  original: ArtifactSummary,
  target: string,
  intent: 'resume' | 'new' | null,
  requestId: string,
  signal: AbortSignal,
  resources?: DocumentImage[],
) {
  const frame = await loadTextEngine(signal)
  let artifact = original
  if (intent) {
    const bytes = await readDocumentBytes(original, true, signal)
    decodeSource(bytes)
    const copy = await apiFetch<{ artifact_id: string }>('/api/documents/working-copies', {
      method: 'POST',
      signal,
      body: JSON.stringify({
        source_attachment_id: original.id,
        resources,
        target_conversation_id: target,
        expected_sha256: await sha256(bytes),
        intent,
        request_id: requestId,
      }),
    })
    artifact = (await listArtifactVersions(copy.artifact_id, signal)).current
  }
  const bytes = await readDocumentBytes(artifact, false, signal)
  if ((await sha256(bytes)) !== artifact.sha256) throw Error('Document mismatch')
  const source = decodeSource(bytes)
  const session = await apiFetch<Session>(`/api/artifacts/${artifact.id}/edit-sessions`, {
    method: 'POST',
    signal,
    body: JSON.stringify({
      base_version_id: artifact.version_id,
      client_protocol: EDITOR_PROTOCOL,
    }),
  })
  if (
    session.engine_build !== pin.build ||
    !session.operations.includes('direct_edit') ||
    signal.aborted
  ) {
    void closeSession(artifact.id, session.session_id)
    throw Error('Editor unavailable')
  }
  return { artifact, source, session, frame, target }
}

export type OpenDocument = Awaited<ReturnType<typeof openDocument>>
