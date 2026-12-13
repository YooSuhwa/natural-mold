'use client'
import { OpenConversion } from '@/components/artifacts/open-conversion'
import { conversionNotice } from '@/lib/chat/document-conversion-notice'
import { PdfReview } from '../artifacts/providers/pdf-preview'
import { HangulPages } from '../artifacts/providers/hwp-preview'
import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { DialogShell } from '@/components/shared/dialog-shell'
import { useDocumentDiff } from '@/lib/hooks/use-document-diff'
import { useWorkingDocument } from '@/lib/hooks/use-working-document'

export function WorkingDocumentBar({
  working,
  paused,
}: {
  working: ReturnType<typeof useWorkingDocument>
  paused: boolean
}) {
  const { doc, action } = working
  const [open, setOpen] = useState(false)
  const t = useTranslations('chat.documentRevision')
  const { proposal, converting, diff } = useDocumentDiff(doc, open)
  const result = action.data
  if (!doc) return null
  return (
    <div className="flex flex-wrap items-center gap-1 px-2 text-xs">
      <span className="min-w-0 truncate">
        {t(doc.edit_target_id ? 'selectedWork' : 'working', {
          name: doc.name,
          number: doc.version_number,
        })}
      </span>
      {(!doc.current || paused) && (
        <span className="text-muted-foreground">{t(!doc.current ? 'historical' : 'paused')}</span>
      )}
      {result &&
        !proposal &&
        ((result.source === doc.id && result.sourceVersion === doc.version_id) ||
          (result.id === doc.id && result.version === doc.version_id)) && (
          <>
            <OpenConversion cid={result.cid} id={result.id} version={result.version} />
            <OpenConversion
              cid={result.cid}
              id={result.source}
              version={result.sourceVersion}
              original
            />
          </>
        )}
      {proposal && (
        <Button type="button" size="sm" onClick={() => setOpen(true)}>
          {converting ? t('reviewConversion') : t('agentReview')}
        </Button>
      )}
      <Button
        type="button"
        size="sm"
        variant="ghost"
        disabled={action.isPending}
        onClick={() => action.mutate('detach')}
      >
        {t('detach')}
      </Button>
      {action.isError && <span role="alert">{t('conflict')}</span>}
      {proposal && open && (
        <DialogShell open size="xl" height="tall" onOpenChange={setOpen}>
          <DialogShell.Header
            title={doc.name}
            description={converting ? t('reviewConversion') : t('agentReview')}
          />
          <DialogShell.Body>
            {converting && (
              <p>{t(conversionNotice(doc.name, proposal.validation?.target_format))}</p>
            )}
            {diff.isError || action.isError ? <span role="alert">{t('error')}</span> : null}
            {diff.data && !diff.isError && (
              <div className="grid gap-3 md:grid-cols-2">
                {(
                  [
                    ['originalText', diff.data.before],
                    ['editedText', diff.data.after],
                  ] as const
                ).map(([k, body]) => (
                  <section key={k} className="min-w-0">
                    <h4 className="font-semibold">{t(k)}</h4>
                    {k === 'editedText' && diff.data?.pdf && body && (
                      <PdfReview key={proposal.proposal_id} data={diff.data.pdf} name={body} />
                    )}
                    {k === 'editedText' && diff.data?.hangul && body ? (
                      <HangulPages
                        key={proposal.proposal_id}
                        title={body}
                        binary={{ data: diff.data.hangul }}
                      />
                    ) : (
                      <pre className="whitespace-pre-wrap break-words text-sm">{body}</pre>
                    )}
                  </section>
                ))}
              </div>
            )}
          </DialogShell.Body>
          <DialogShell.Footer>
            <Button
              type="button"
              variant="outline"
              disabled={action.isPending}
              onClick={() => action.mutate('cancel', { onSuccess: () => setOpen(false) })}
            >
              {t('cancel')}
            </Button>
            <Button
              type="button"
              disabled={!diff.isSuccess || action.isPending}
              onClick={() => action.mutate('confirm', { onSuccess: () => setOpen(false) })}
            >
              {converting ? t('createCopy') : t('confirm')}
            </Button>
          </DialogShell.Footer>
        </DialogShell>
      )}
    </div>
  )
}
