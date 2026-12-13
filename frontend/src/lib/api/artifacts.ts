import { apiFetch, apiFetchBinary } from './client'
import type {
  ArtifactLibraryPage,
  ArtifactLibraryParams,
  ArtifactLibraryStats,
  ArtifactSummary,
  ArtifactTextContent,
} from '@/lib/types'

function appendParam(params: URLSearchParams, key: string, value: unknown): void {
  if (value === undefined || value === null || value === '') return
  params.set(key, String(value))
}

function withQuery(path: string, values: Record<string, unknown>): string {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(values)) appendParam(params, key, value)
  const query = params.toString()
  return query ? `${path}?${query}` : path
}

export const artifactKeys = {
  all: ['artifacts'] as const,
  conversation: (conversationId: string | null | undefined) =>
    ['artifacts', 'conversation', conversationId ?? 'none'] as const,
  content: (artifactId: string | null | undefined, versionId: string | null | undefined) =>
    ['artifacts', 'content', artifactId ?? 'none', versionId ?? 'none'] as const,
  binary: (artifactId: string, versionId: string | null | undefined) =>
    ['artifact-binary', artifactId, versionId] as const,
  library: (params: ArtifactLibraryParams) => ['artifacts', 'library', params] as const,
  stats: ['artifacts', 'stats'] as const,
  recent: (limit: number) => ['artifacts', 'recent', limit] as const,
}

export function listConversationArtifacts(conversationId: string): Promise<ArtifactSummary[]> {
  return apiFetch<ArtifactSummary[]>(`/api/conversations/${conversationId}/artifacts`)
}

export function getArtifactTextContent(
  artifactId: string,
  versionId?: string,
): Promise<ArtifactTextContent> {
  return apiFetch<ArtifactTextContent>(
    withQuery(`/api/artifacts/${artifactId}/content`, { version_id: versionId }),
  )
}

export async function getArtifactArrayBuffer(
  url: string,
  signal?: AbortSignal,
): Promise<ArrayBuffer> {
  const blob = await apiFetchBinary(url, signal)
  return blob.arrayBuffer()
}

export function listArtifactLibrary(
  params: ArtifactLibraryParams = {},
): Promise<ArtifactLibraryPage> {
  return apiFetch<ArtifactLibraryPage>(
    withQuery('/api/artifacts', {
      q: params.q,
      agent_id: params.agent_id,
      conversation_id: params.conversation_id,
      kind: params.kind,
      favorite: params.favorite,
      limit: params.limit,
      cursor: params.cursor,
    }),
  )
}

export function getArtifactLibraryStats(): Promise<ArtifactLibraryStats> {
  return apiFetch<ArtifactLibraryStats>('/api/artifacts/stats')
}

export function listRecentArtifacts(limit = 20): Promise<ArtifactSummary[]> {
  return apiFetch<ArtifactSummary[]>(withQuery('/api/artifacts/recent', { limit }))
}

export function setArtifactFavorite(
  artifactId: string,
  isFavorite: boolean,
): Promise<ArtifactSummary> {
  return apiFetch<ArtifactSummary>(`/api/artifacts/${artifactId}`, {
    method: 'PATCH',
    body: JSON.stringify({ is_favorite: isFavorite }),
  })
}

export function recordArtifactOpened(artifactId: string): Promise<ArtifactSummary> {
  return apiFetch<ArtifactSummary>(`/api/artifacts/${artifactId}/opened`, {
    method: 'POST',
    body: JSON.stringify({}),
  })
}

type AttachmentResult = {
  created_at: string
  id: string
  filename: string
  mime_type: string
  title: string | null
  conversation_id: string
}
export type VersionResult = Pick<
  ArtifactSummary,
  'version_id' | 'version_number' | 'mime_type' | 'size_bytes' | 'sha256'
> & { original_filename: string; is_current: boolean }
type DocumentPage<T> = { items: T[]; next_cursor: string | null }

export function searchDocumentAttachments(q: string, signal: AbortSignal) {
  return apiFetch<DocumentPage<AttachmentResult>>(
    withQuery('/api/documents/attachments', { q, limit: 100 }),
    { signal },
  )
}

function versionPage(id: string, signal: AbortSignal, cursor?: string) {
  return apiFetch<
    DocumentPage<VersionResult> & {
      current: ArtifactSummary
      revisions_enabled: boolean
      read_enabled: boolean
    }
  >(withQuery(`/api/artifacts/${id}/versions`, { limit: 100, cursor }), { signal })
}

export async function listArtifactVersions(id: string, signal: AbortSignal) {
  const first = await versionPage(id, signal)
  let cursor = first.next_cursor
  const items = [...first.items]
  while (cursor) {
    const next = await versionPage(id, signal, cursor)
    if (
      next.current.version_id !== first.current.version_id ||
      (next.next_cursor && !(Number(next.next_cursor) < Number(cursor)))
    )
      throw new Error('Version history changed')
    items.push(...next.items)
    cursor = next.next_cursor
  }
  return { ...first, items, next_cursor: null }
}

export function getRevisionFields(id: string, version: string, signal: AbortSignal) {
  return apiFetch<{ items: Array<{ path: string; value: string }> }>(
    `/api/artifacts/${id}/versions/${version}/fields`,
    { signal },
  )
}

export type RevisionMode = 'edit' | 'restore' | 'copy'
export interface RevisionProposal {
  proposal_id: string
  request_id: string
  base_version_id: string
  digest: string
  mode: RevisionMode
  preview_url: string
  validation?: {
    paths?: string[]
    preserved_fields?: number
    operation?: string
    filename?: string
    target_format?: string
  }
}

export function requestRevision(
  current: ArtifactSummary,
  selected: ArtifactSummary,
  mode: RevisionMode,
  before: string,
  value: string,
  path?: string,
  targetConversationId?: string,
) {
  return apiFetch<RevisionProposal>(`/api/artifacts/${current.id}/proposals`, {
    method: 'POST',
    body: JSON.stringify({
      request_id: crypto.randomUUID(),
      target_conversation_id: targetConversationId ?? current.conversation_id,
      base_version_id: mode === 'copy' ? selected.version_id : current.version_id,
      mode,
      restore_version_id: mode === 'restore' ? selected.version_id : undefined,
      changes: mode === 'edit' ? [{ op: 'replace', before, value, path: path || undefined }] : [],
    }),
  })
}

export function finishRevision(id: string, proposal: RevisionProposal, commit: boolean) {
  const url = `/api/artifacts/${id}/proposals/${proposal.proposal_id}`
  if (!commit) return apiFetch<void>(url, { method: 'DELETE' })
  const { request_id, base_version_id, digest } = proposal
  return apiFetch<{ artifact_id: string; version_id: string; version_number: number }>(
    url + '/commit',
    {
      method: 'POST',
      body: JSON.stringify({ request_id, base_version_id, digest }),
    },
  )
}
