import type { DocumentCapabilities } from '@/lib/api/document-editing'
import { documentKeys } from '@/lib/api/document-keys'
import { useQuery } from '@tanstack/react-query'
import { useMemo } from 'react'
import { apiFetch } from '@/lib/api/client'
import { MoldyAttachmentAdapter, moldyAttachmentAdapter } from './attachment-adapter'

export function useDocumentCapabilities(enabled: boolean) {
  return useQuery({
    queryKey: documentKeys.capabilities,
    enabled,
    queryFn: () => apiFetch<DocumentCapabilities>('/api/documents/capabilities'),
    retry: false,
    staleTime: 60000,
  })
}

export function useDocumentUploads(
  enabled: boolean,
  conversationId?: string,
  accessRevision?: string,
) {
  const { data, isPending } = useDocumentCapabilities(enabled)
  return useMemo(() => {
    if (enabled && isPending) return undefined
    const scope = conversationId && accessRevision ? { conversationId, accessRevision } : undefined
    const adapter = new MoldyAttachmentAdapter(scope)
    if (!enabled || !data || !Object.keys(data.formats).length)
      return scope ? adapter : moldyAttachmentAdapter
    adapter.accept = [
      adapter.accept,
      ...Object.keys(data.formats).map((ext) => '.' + ext),
      ...Object.values(data.formats),
    ].join(',')
    return adapter
  }, [data, enabled, isPending, conversationId, accessRevision])
}
