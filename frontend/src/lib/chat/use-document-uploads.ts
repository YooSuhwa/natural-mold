import { documentKeys } from '@/lib/api/document-keys'
import { useQuery } from '@tanstack/react-query'
import { useMemo } from 'react'
import { apiFetch } from '@/lib/api/client'
import { MoldyAttachmentAdapter, moldyAttachmentAdapter } from './attachment-adapter'

export function useDocumentUploads(enabled: boolean) {
  const { data, isPending } = useQuery({
    queryKey: documentKeys.capabilities,
    enabled,
    queryFn: () => apiFetch<{ formats: Record<string, string> }>('/api/documents/capabilities'),
    retry: false,
    staleTime: 60000,
  })
  return useMemo(() => {
    if (enabled && isPending) return undefined
    if (!enabled || !data || !Object.keys(data.formats).length) return moldyAttachmentAdapter
    const adapter = new MoldyAttachmentAdapter()
    adapter.accept = [
      adapter.accept,
      ...Object.keys(data.formats).map((ext) => '.' + ext),
      ...Object.values(data.formats),
    ].join(',')
    return adapter
  }, [data, enabled, isPending])
}
