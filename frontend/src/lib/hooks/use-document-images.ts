'use client'

import { documentKeys } from '@/lib/api/document-keys'
import { useQuery } from '@tanstack/react-query'
import { apiFetch } from '@/lib/api/client'
import type { ArtifactSummary } from '@/lib/types'

const empty = new Map<string, string>()
export function useDocumentImages(artifact: ArtifactSummary, needed: boolean) {
  const enabled = !!artifact.version_id && needed
  const result = useQuery({
    queryKey: documentKeys.images(artifact.id, artifact.version_id),
    enabled,
    retry: false,
    gcTime: 0,
    queryFn: async ({ signal }) => {
      const data = await apiFetch<Record<string, string>>(
        '/api/artifacts/' + artifact.id + '/versions/' + artifact.version_id + '/resources',
        { signal },
      )
      return new Map(Object.entries(data))
    },
  })
  return {
    images: enabled && !result.isError ? (result.data ?? empty) : empty,
    failed: enabled && result.isError,
    loading: enabled && result.isPending,
  }
}
