'use client'
import { useRef, useState } from 'react'
import { useQueryClient, useMutation } from '@tanstack/react-query'
import { useDocumentCapabilities } from '@/lib/chat/use-document-uploads'
import { apiFetch } from '@/lib/api/client'
import { sha256 } from '@/lib/api/document-session'
import { readDocumentBytes } from '@/lib/api/document-source'
import { versionSummary } from './use-document-revisions'
import { listArtifactVersions, artifactKeys } from '@/lib/api/artifacts'
import { conversationKeys } from '@/lib/hooks/use-conversations'
import type { ArtifactSummary } from '@/lib/types'
export function useDocumentConversion(artifact: ArtifactSummary, target: string, upload?: boolean) {
  const cache = useQueryClient()
  const ext = artifact.extension?.toLowerCase() ?? ''
  const caps = useDocumentCapabilities(true).data
  const formats = caps?.conversions?.[ext] ?? []
  const [choice, select] = useState('')
  const format = choice || formats[0]
  const [sheet, setSheet] = useState<string | null>(null)
  const requestKey = JSON.stringify([format, sheet])
  const requests = useRef(new Map<string, string>())
  const convert = useMutation({
    mutationFn: async () => {
      if (!format || !formats.includes(format)) throw Error('Unsupported conversion')
      if (format === 'csv' && sheet === null) throw Error('Select one worksheet')
      const id = requests.current.get(requestKey) ?? crypto.randomUUID()
      requests.current.set(requestKey, id)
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
            sheet_name: format === 'csv' && sheet ? sheet : undefined,
            accept_layout_changes: true,
          }),
        },
      )
      const versions = await listArtifactVersions(result.artifact_id, new AbortController().signal)
      await Promise.all([
        cache.invalidateQueries({ queryKey: artifactKeys.all }),
        cache.invalidateQueries({ queryKey: conversationKeys.files(target) }),
      ])
      if (versions.current.version_id === result.version_id) return versions.current
      const created = versions.items.find((item) => item.version_id === result.version_id)
      if (!created) throw new Error('Missing converted version')
      return versionSummary(versions.current, created)
    },
  })
  const cancel = useMutation({
    mutationFn: async () => {
      const id = requests.current.get(requestKey)
      if (!id) throw Error('Missing conversion')
      const { canceled } = await apiFetch<{ canceled: boolean }>('/api/documents/convert/cancel', {
        method: 'POST',
        body: JSON.stringify({ target_conversation_id: target, request_id: id }),
      })
      if (canceled && requests.current.get(requestKey) === id) {
        requests.current.delete(requestKey)
        convert.reset()
      }
      return canceled
    },
  })
  function resetConversion() {
    cancel.reset()
    setSheet(null)
    if (convert.data) requests.current.delete(requestKey)
    convert.reset()
  }
  return { sheet, setSheet, caps, ext, formats, format, select, convert, cancel, resetConversion }
}
