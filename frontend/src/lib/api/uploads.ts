import { apiFetch, apiUpload } from './client'
import type { ArtifactTextContent, UploadResponse } from '@/lib/types'

export type UploadScope = { readonly conversationId: string; readonly accessRevision: string }

export async function uploadFile(
  file: File,
  signal?: AbortSignal,
  scope?: UploadScope,
): Promise<UploadResponse> {
  const fd = new FormData()
  fd.append('file', file)
  if (scope) {
    fd.append('moldy_conversation_id', scope.conversationId)
    fd.append('moldy_access_revision', scope.accessRevision)
  }
  return apiUpload<UploadResponse>('/api/uploads', fd, signal)
}

export function getUploadTextContent(
  uploadId: string,
  signal?: AbortSignal,
): Promise<ArtifactTextContent> {
  return apiFetch<ArtifactTextContent>(`/api/uploads/${uploadId}/content`, { signal })
}
