'use client'

import { useState, useRef } from 'react'
import { useQueryClient, useMutation } from '@tanstack/react-query'
import { useTranslations } from 'next-intl'
import { useWorkingDocument } from '@/lib/hooks/use-working-document'
import { Button } from '@/components/ui/button'
import { DialogShell } from '@/components/shared/dialog-shell'
import { useDocumentCapabilities } from '@/lib/chat/use-document-uploads'
import { apiFetch, ApiError } from '@/lib/api/client'
import { sha256 } from '@/lib/api/document-session'
import { readDocumentBytes } from '@/lib/api/document-source'
import { listArtifactVersions, artifactKeys } from '@/lib/api/artifacts'
import { conversationKeys } from '@/lib/hooks/use-conversations'
import { ArtifactPreview } from '@/components/chat/artifacts/artifact-preview'
import type { ArtifactSummary } from '@/lib/types'

function BindForConversion({ cid, artifact }: { cid: string; artifact: ArtifactSummary }) {
  const t = useTranslations('chat.documentRevision')
  const { loaded, action } = useWorkingDocument(cid)
  if (!loaded || !artifact.version_id) return null
  const version = artifact.version_id
  return (
    <>
      <Button
        size="sm"
        variant="outline"
        disabled={action.isPending}
        onClick={() => action.mutate({ id: artifact.id, version_id: version })}
      >
        {t('useForConversion')}
      </Button>
      {action.isError && <span role="alert">{t('conflict')}</span>}
    </>
  )
}
export function ConvertDocument({
  artifact,
  upload,
  target,
}: {
  artifact: ArtifactSummary
  upload?: boolean
  target: string
}) {
  const [open, setOpen] = useState(false)
  const cache = useQueryClient()
  const t = useTranslations('chat.documentRevision')
  const ext = artifact.extension?.toLowerCase() ?? ''
  const caps = useDocumentCapabilities(true).data
  const format = caps?.conversions?.[ext]?.[0]
  const request = useRef<string | null>(null)
  const convert = useMutation({
    mutationFn: async () => {
      if (!format) throw Error('Unsupported conversion')
      request.current ??= crypto.randomUUID()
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
            request_id: request.current,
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
  if (!format || artifact.size_bytes > 4 * 1024 ** 2) return null
  const label = t('convertTo', { format: format.toUpperCase() })
  const result = convert.data
  const close = () => {
    if (convert.isPending) return
    if (result) request.current = null
    convert.reset()
    setOpen(false)
  }
  const warning =
    format === 'csv' ? t('csvLoss') : format === 'md' ? t('textLoss') : t('layoutLoss')
  return (
    <>
      <Button variant="outline" size="sm" onClick={() => setOpen(true)}>
        {label}
      </Button>
      {!upload &&
        target === artifact.conversation_id &&
        caps?.read_v2 &&
        (ext === 'pdf' || (['hwpx', 'hwp', 'xlsx'].includes(ext) && caps.formats[ext])) && (
          <BindForConversion cid={target} artifact={artifact} />
        )}
      {open && (
        <DialogShell
          open
          onOpenChange={(value) => {
            if (!value) close()
          }}
          size="lg"
          height={result ? 'tall' : 'auto'}
        >
          <DialogShell.Header
            title={result?.display_name ?? label}
            description={result ? t('converted') : artifact.display_name}
          />
          <DialogShell.Body>
            {result ? <ArtifactPreview artifact={result} /> : <p className="text-sm">{warning}</p>}
            {convert.isPending && <p role="status">{t('converting')}</p>}
            {convert.isError && (
              <p role="alert">
                {convert.error instanceof ApiError && convert.error.status === 409
                  ? t('conflict')
                  : convert.error instanceof ApiError &&
                      convert.error.message === 'PDF_INCOMPLETE_TEXT'
                    ? t('incompleteText')
                    : t('convertFailed')}
              </p>
            )}
          </DialogShell.Body>
          <DialogShell.Footer>
            <Button disabled={convert.isPending} variant="outline" onClick={close}>
              {result ? t('closeConversion') : t('cancel')}
            </Button>
            {!result && (
              <Button disabled={convert.isPending} onClick={() => convert.mutate()}>
                {t('createCopy')}
              </Button>
            )}
          </DialogShell.Footer>
        </DialogShell>
      )}
    </>
  )
}
