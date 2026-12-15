import type { ArtifactTextContent } from '@/lib/types'

export async function getAttachmentTextPreview(
  uploadId: string,
  signal?: AbortSignal,
): Promise<ArtifactTextContent> {
  const { getUploadTextContent } = await import('@/lib/api/uploads')
  return getUploadTextContent(uploadId, signal)
}
