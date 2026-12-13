'use client'
import { useRef } from 'react'
import { useQueryClient, useMutation } from '@tanstack/react-query'
import { useDocumentCapabilities } from '@/lib/chat/use-document-uploads'
import { apiFetch } from '@/lib/api/client'
import { sha256 } from '@/lib/api/document-session'
import { readDocumentBytes } from '@/lib/api/document-source'
import { listArtifactVersions, artifactKeys } from '@/lib/api/artifacts'
import { conversationKeys } from '@/lib/hooks/use-conversations'
import type { ArtifactSummary } from '@/lib/types'
export function useDocumentConversion(artifact: ArtifactSummary, target: string, upload?: boolean) {
  const cache = useQueryClient()
  const ext = artifact.extension?.toLowerCase() ?? ''
  const caps = useDocumentCapabilities(true).data
  const format = caps?.conversions?.[ext]?.[0]
  const request = useRef<string | null>(null)
  const convert = useMutation({
    mutationFn: async () => {
      if (!format) throw Error('Unsupported conversion')
      const id = request.current ?? crypto.randomUUID()
      request.current = id
      const source_sha256 = upload
        ? await sha256(await readDocumentBytes(artifact, true))
        : artifact.sha256
      const result = await apiFetch<{ artifact_id: string; version_id: string }>(
        '/api/documents/convert',
        {
          method: 'POST',
          body: JSON.stringify({
            source: upload ? 'attachment' : 'artifact',
            source_id: artifact.id,
            source_version_id: upload ? null : artifact.version_id,
            source_sha256,
            target_conversation_id: target,
            request_id: id,
            target_format: format,
            accept_layout_changes: true,
          }),
        },
      )
      const versions = await listArtifactVersions(result.artifact_id, new AbortController().signal)
      await Promise.all([
        cache.invalidateQueries({ queryKey: artifactKeys.all }),
        cache.invalidateQueries({ queryKey: conversationKeys.files(target) }),
      ])
      return versions.current
    },
  })
  const cancel = useMutation({
    mutationFn: async () => {
      const id = request.current
      if (!id) throw Error('Missing conversion')
      const { canceled } = await apiFetch<{ canceled: boolean }>('/api/documents/convert/cancel', {
        method: 'POST',
        body: JSON.stringify({ target_conversation_id: target, request_id: id }),
      })
      if (canceled && request.current === id) {
        request.current = null
        convert.reset()
      }
      return canceled
    },
  })
  function resetConversion() {
    cancel.reset()
    if (convert.data) request.current = null
    convert.reset()
  }
  return { caps, ext, format, convert, cancel, resetConversion }
}
