import { useQuery } from '@tanstack/react-query'
import { apiFetchBinary } from '@/lib/api/client'
import { documentKeys } from '@/lib/api/document-keys'
import { resolveImageUrl } from '@/lib/utils'
import type { ArtifactSummary } from '@/lib/types'

export function usePdfPreview(artifact: ArtifactSummary) {
  const url = resolveImageUrl(artifact.preview_url) ?? artifact.preview_url
  return useQuery({
    queryKey: documentKeys.pdf(artifact.id, artifact.version_id, url),
    queryFn: async ({ signal }) => {
      const blob = await apiFetchBinary(url, signal)
      if (
        blob.type.split(';')[0] !== 'application/pdf' ||
        !(await blob.slice(0, 1024).text()).includes('%PDF-')
      )
        throw new Error('INVALID_PDF')
      return blob
    },
    retry: false,
    gcTime: 0,
    staleTime: 0,
  })
}
