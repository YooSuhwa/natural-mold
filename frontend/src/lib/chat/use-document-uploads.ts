import { useQuery } from '@tanstack/react-query'
import { useMemo } from 'react'
import { apiFetch } from '@/lib/api/client'
import { MoldyAttachmentAdapter, moldyAttachmentAdapter } from './attachment-adapter'

export function useDocumentUploads(enabled: boolean) {
  const { data } = useQuery({
    queryKey: ['document-capabilities'],
    enabled,
    queryFn: () => apiFetch<{ formats: Record<string, string> }>('/api/documents/capabilities'),
    staleTime: 60000,
  })
  return useMemo(() => {
    if (!enabled || !data || !Object.keys(data.formats).length) return moldyAttachmentAdapter
    const adapter = new MoldyAttachmentAdapter()
    adapter.accept = [
      adapter.accept,
      ...Object.keys(data.formats).map((ext) => '.' + ext),
      ...Object.values(data.formats),
    ].join(',')
    return adapter
  }, [data, enabled])
}
