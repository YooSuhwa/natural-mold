import { useQuery } from '@tanstack/react-query'
import { artifactKeys, getArtifactArrayBuffer } from '@/lib/api/artifacts'
import { resolveImageUrl } from '@/lib/utils'
import type { ArtifactSummary } from '@/lib/types'

export function useArtifactArrayBuffer(artifact: ArtifactSummary) {
  const privateUpload = !artifact.version_id && !artifact.conversation_id
  const query = useQuery({
    queryKey: artifactKeys.binary(artifact.id, artifact.version_id),
    queryFn: async (ctx) => {
      const url = resolveImageUrl(artifact.preview_url) ?? artifact.preview_url
      return getArtifactArrayBuffer(url, privateUpload ? ctx.signal : undefined)
    },
    ...(privateUpload ? { gcTime: 0, retry: false, staleTime: 0 } : { staleTime: 30_000 }),
  })
  return privateUpload && query.isFetching ? { ...query, data: undefined, isLoading: true } : query
}
