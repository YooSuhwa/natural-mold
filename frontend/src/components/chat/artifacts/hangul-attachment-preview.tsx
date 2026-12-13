'use client'

import { useState, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { documentKeys } from '@/lib/api/document-keys'
import { getAttachmentTextPreview } from '@/lib/chat/attachment-preview'

export function HangulAttachmentPreview({ id, children }: { id: string; children: ReactNode }) {
  const t = useTranslations('chat.rightRail.artifacts')
  const [text, setText] = useState(false)
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-xs text-muted-foreground">{t('documentPreview.tableWarning')}</span>
        <Button type="button" variant="outline" size="sm" onClick={() => setText((old) => !old)}>
          {text ? t('documentPreview.layout') : t('documentPreview.extracted')}
        </Button>
      </div>
      {text ? <ExtractedText id={id} /> : children}
    </div>
  )
}

function ExtractedText({ id }: { id: string }) {
  const t = useTranslations('chat.rightRail.artifacts')
  const query = useQuery({
    queryKey: documentKeys.hangulText(id),
    queryFn: () => getAttachmentTextPreview(id),
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
  })
  if (query.isError)
    return <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />
  if (!query.data) return <p role="status">{t('documentPreview.loading')}</p>
  return (
    <div className="moldy-muted-panel max-h-96 overflow-auto p-4 text-sm">
      <pre className="font-sans whitespace-pre-wrap break-words">{query.data.text}</pre>
      {query.data.truncated && <p>{t('truncated')}</p>}
    </div>
  )
}
