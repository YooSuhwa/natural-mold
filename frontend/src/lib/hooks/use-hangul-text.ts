'use client'

import { artifactKeys } from '@/lib/api/artifacts'
import { ApiError } from '@/lib/api/client'
import { useQuery, skipToken } from '@tanstack/react-query'
import { documentKeys } from '@/lib/api/document-keys'
import { getAttachmentTextPreview } from '@/lib/chat/attachment-preview'

export function useHangulText(id: string, enabled = true) {
  return useQuery({
    queryKey: documentKeys.hangulText(id),
    enabled,
    queryFn: ({ signal }) => getAttachmentTextPreview(id, signal),
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
  })
}

export function useHangulAccess(id: string, text: boolean) {
  const extraction = useHangulText(id, text)
  const original = useQuery({
    queryKey: artifactKeys.binary(id, ''),
    queryFn: skipToken,
    gcTime: 0,
  })
  const denied = [original.error, extraction.error].find(
    (error) => error instanceof ApiError && [401, 403, 404, 410].includes(error.status),
  )
  return { extraction, denied }
}
