'use client'

import { useQuery } from '@tanstack/react-query'
import { useTranslations } from 'next-intl'
import { conversationRunKeys } from '@/lib/hooks/use-conversation-runs'
import { readAgUiPartialResponse } from '@/lib/ag-ui/read-partial-response'

export function RecoveredPartialResponse({
  conversationId,
  runId,
}: {
  readonly conversationId: string
  readonly runId: string
}) {
  const t = useTranslations('chat.page')
  const replay = useQuery({
    queryKey: conversationRunKeys.partialOutput(conversationId, runId),
    queryFn: ({ signal }) => readAgUiPartialResponse(conversationId, runId, signal),
    gcTime: 0,
    retry: false,
  })
  return (
    <section className="mb-2 space-y-1" aria-label={t('partialOutput')}>
      <h4 className="moldy-ui-caption font-medium">{t('partialOutput')}</h4>
      <p className="whitespace-pre-wrap break-words moldy-ui-caption">
        {replay.isPending
          ? t('partialOutputLoading')
          : replay.isError || !replay.data
            ? t('partialOutputUnavailable')
            : replay.data}
      </p>
    </section>
  )
}
