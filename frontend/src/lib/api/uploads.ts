import { apiFetch, apiUpload } from './client'
import type { ArtifactTextContent, UploadResponse } from '@/lib/types'

export async function uploadFile(file: File, signal?: AbortSignal): Promise<UploadResponse> {
  const fd = new FormData()
  fd.append('file', file)
  return apiUpload<UploadResponse>('/api/uploads', fd, signal)
}

export function getUploadTextContent(
  uploadId: string,
  signal?: AbortSignal,
): Promise<ArtifactTextContent> {
  return apiFetch<ArtifactTextContent>(`/api/uploads/${uploadId}/content`, { signal })
}
