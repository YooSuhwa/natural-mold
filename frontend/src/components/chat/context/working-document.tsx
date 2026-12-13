'use client'
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { DialogShell } from '@/components/shared/dialog-shell'
import { apiFetchBinary } from '@/lib/api/client'
import { decodeSource, sha256 } from '@/lib/api/document-session'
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
  const proposal = doc?.proposal
  const converting = proposal?.validation?.operation === 'agent_convert'
  const diff = useQuery({
    queryKey: ['working-draft', doc?.id, proposal?.proposal_id],
    gcTime: 0,
    retry: false,
    enabled: open && !!doc && !!proposal,
    queryFn: async ({ signal }) => {
      if (!doc || !proposal) throw Error('Missing proposal')
      const before =
        converting && proposal.validation?.target_format !== 'docx'
          ? null
          : await apiFetchBinary(
              '/api/artifacts/' + doc.id + '/content?full_text=true&version_id=' + doc.version_id,
              signal,
            )
      const after = await apiFetchBinary(proposal.preview_url, signal)
      const bytes = await after.arrayBuffer()
      if ((await sha256(bytes)) !== proposal.digest) throw Error('Unverified revision')
      return {
        before: before
          ? decodeSource(await before.arrayBuffer()).text
          : doc.name + ' v' + doc.version_number,
        after:
          converting && !['csv', 'md'].includes(proposal.validation?.target_format ?? '')
            ? proposal.validation?.filename
            : decodeSource(bytes).text,
      }
    },
  })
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
              <p>
                {proposal.validation?.target_format === 'md'
                  ? t('textLoss')
                  : proposal.validation?.target_format === 'csv'
                    ? t('csvLoss')
                    : t('layoutLoss')}
              </p>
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
                    <pre className="whitespace-pre-wrap break-words text-sm">{body}</pre>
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
