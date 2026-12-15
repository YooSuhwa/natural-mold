'use client'

import { OpenConversion } from './open-conversion'
import { ApiError } from '@/lib/api/client'
import { useDocumentConversion } from '@/lib/hooks/use-document-conversion'
import { conversionNotice } from '@/lib/chat/document-conversion-notice'
import { useState } from 'react'
import { SheetChoices } from '@/components/chat/artifacts/providers/xlsx-preview'
import { useTranslations } from 'next-intl'
import { useWorkingDocument } from '@/lib/hooks/use-working-document'
import { Button } from '@/components/ui/button'
import { DialogShell } from '@/components/shared/dialog-shell'
import { ArtifactPreview } from '@/components/chat/artifacts/artifact-preview'
import type { ArtifactSummary } from '@/lib/types'

function ConnectDocument({ cid, artifact }: { cid: string; artifact: ArtifactSummary }) {
  const t = useTranslations('chat.documentRevision')
  const { loaded, action, doc } = useWorkingDocument(cid)
  if (!loaded || !artifact.version_id) return null
  const version = artifact.version_id
  const connected =
    doc?.id === artifact.id &&
    doc.version_id === version &&
    doc.current &&
    doc.policy === 'follow' &&
    !doc.edit_target_id
  return (
    <>
      <Button
        size="sm"
        variant="outline"
        disabled={action.isPending || connected}
        onClick={() => action.mutate({ id: artifact.id, version_id: version })}
      >
        {connected ? t('connectedVersion', { number: doc.version_number }) : t('useInChat')}
      </Button>
      {action.isError && <span role="alert">{t('conflict')}</span>}
    </>
  )
}
function conversionError(error: unknown) {
  if (error instanceof ApiError) {
    if (error.status === 409) return 'conflict'
    if (error.status === 503 || error.status === 504) return 'conversionUnavailable'
    if (error.message === 'PDF_INCOMPLETE_TEXT') return 'incompleteText'
  }
  return 'convertFailed'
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
  const t = useTranslations('chat.documentRevision')
  const { sheet, setSheet, caps, ext, formats, format, select, convert, cancel, resetConversion } =
    useDocumentConversion(artifact, target, upload)
  if (!formats.length || artifact.size_bytes > 4 * 1024 ** 2) return null
  const label = t('convertTo', { format: format.toUpperCase() })
  const result = convert.data
  const close = () => {
    if (convert.isPending || cancel.isPending) return
    resetConversion()
    setOpen(false)
  }
  const warning = t(conversionNotice(artifact.display_name, format))
  return (
    <>
      {formats.map((output) => (
        <Button
          key={output}
          variant="outline"
          size="sm"
          onClick={() => {
            select(output)
            setOpen(true)
          }}
        >
          {t('convertTo', { format: output.toUpperCase() })}
        </Button>
      ))}
      {!upload &&
        target === artifact.conversation_id &&
        caps?.read_v2 &&
        (ext === 'pdf' ||
          (['hwpx', 'hwp', 'xlsx', 'docx', 'pptx'].includes(ext) && caps.formats[ext])) && (
          <ConnectDocument cid={target} artifact={artifact} />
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
            {!result && format === 'csv' && (
              <SheetChoices
                artifact={artifact}
                selected={sheet}
                onSelect={setSheet}
                disabled={convert.isPending || cancel.isPending}
              />
            )}
            {convert.isPending && <p role="status">{t('converting')}</p>}
            {cancel.isSuccess && (
              <p role="status">{cancel.data ? t('conversionStopped') : t('conversionSaved')}</p>
            )}
            {cancel.isError && <p role="alert">{t('stopFailed')}</p>}
            {convert.isError && !cancel.isPending && (
              <p role="alert">{t(conversionError(convert.error))}</p>
            )}
          </DialogShell.Body>
          <DialogShell.Footer>
            <Button
              disabled={cancel.isPending}
              variant="outline"
              onClick={() => (convert.isPending ? cancel.mutate() : close())}
            >
              {convert.isPending
                ? t('stopConversion')
                : result || cancel.data
                  ? t('closeConversion')
                  : t('cancel')}
            </Button>
            {result && !upload && (
              <OpenConversion
                cid={target}
                id={result.id}
                version={result.version_id}
                close={close}
              />
            )}
            {!result && (
              <Button
                disabled={
                  convert.isPending || cancel.isPending || (format === 'csv' && sheet === null)
                }
                onClick={() => {
                  cancel.reset()
                  convert.mutate()
                }}
              >
                {t('createCopy')}
              </Button>
            )}
          </DialogShell.Footer>
        </DialogShell>
      )}
    </>
  )
}
