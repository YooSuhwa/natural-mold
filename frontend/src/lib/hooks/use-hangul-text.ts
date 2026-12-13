'use client'

import { useQuery } from '@tanstack/react-query'
import { documentKeys } from '@/lib/api/document-keys'
import { getAttachmentTextPreview } from '@/lib/chat/attachment-preview'

export function useHangulText(id: string) {
  return useQuery({
    queryKey: documentKeys.hangulText(id),
    queryFn: () => getAttachmentTextPreview(id),
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
  })
}
