import type { ArtifactTextContent } from '@/lib/types'

export async function getAttachmentTextPreview(uploadId: string): Promise<ArtifactTextContent> {
  const { getUploadTextContent } = await import('@/lib/api/uploads')
  return getUploadTextContent(uploadId)
}
