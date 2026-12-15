import type { ArtifactSummary } from '@/lib/types'
import { apiFetchBinary } from './client'

export async function readDocumentBytes(
  artifact: ArtifactSummary,
  upload: boolean,
  signal?: AbortSignal,
): Promise<ArrayBuffer> {
  const id = encodeURIComponent(artifact.id)
  if (!upload && !artifact.version_id) throw new Error('Missing document version')
  const params = new URLSearchParams({ version_id: artifact.version_id, full_text: 'true' })
  const path = upload ? '/api/uploads/' + id : '/api/artifacts/' + id + '/content?' + params
  const blob = await apiFetchBinary(path, signal)
  if (blob.size !== artifact.size_bytes || (!upload && blob.type.split(';')[0] !== 'text/plain')) {
    throw new Error('Incomplete document source')
  }
  const bytes = await blob.arrayBuffer()
  signal?.throwIfAborted()
  return bytes
}

export async function readDocumentSource(
  artifact: ArtifactSummary,
  upload: boolean,
  signal?: AbortSignal,
) {
  const bytes = await readDocumentBytes(artifact, upload, signal)
  return new TextDecoder('utf-8', { ignoreBOM: true }).decode(bytes)
}

export async function copyDocumentSource(
  artifact: ArtifactSummary,
  upload: boolean,
  signal: AbortSignal,
) {
  if (typeof ClipboardItem !== 'undefined' && navigator.clipboard.write) {
    const source = readDocumentSource(artifact, upload, signal).then((text) => {
      signal.throwIfAborted()
      return new Blob([text], { type: 'text/plain' })
    })
    await navigator.clipboard.write([new ClipboardItem({ 'text/plain': source })])
  } else {
    const text = await readDocumentSource(artifact, upload, signal)
    signal.throwIfAborted()
    await navigator.clipboard.writeText(text)
  }
}
