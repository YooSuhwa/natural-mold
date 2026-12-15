'use client'

import { useState, type ReactNode } from 'react'
import { useHangulAccess, useHangulText } from '@/lib/hooks/use-hangul-text'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { ApiErrorState } from '@/components/shared/api-error-state'

export function HangulAttachmentPreview({ id, children }: { id: string; children: ReactNode }) {
  return (
    <UploadView key={id} id={id}>
      {children}
    </UploadView>
  )
}

function UploadView({ id, children }: { id: string; children: ReactNode }) {
  const t = useTranslations('chat.rightRail.artifacts')
  const [text, setText] = useState(false)
  const { extraction, denied } = useHangulAccess(id, text)
  if (denied) return <ApiErrorState error={denied} />
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-xs text-muted-foreground">{t('documentPreview.tableWarning')}</span>
        <Button type="button" variant="outline" size="sm" onClick={() => setText((old) => !old)}>
          {text ? t('documentPreview.layout') : t('documentPreview.extracted')}
        </Button>
      </div>
      {text ? <TextBody query={extraction} /> : children}
    </div>
  )
}

export function ExtractedText({ id }: { id: string }) {
  const query = useHangulText(id)
  return <TextBody query={query} />
}

function TextBody({ query }: { query: ReturnType<typeof useHangulText> }) {
  const t = useTranslations('chat.rightRail.artifacts')
  if (query.isError)
    return <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />
  if (query.isFetching || !query.data) return <p role="status">{t('documentPreview.loading')}</p>
  return (
    <div className="moldy-muted-panel max-h-96 overflow-auto p-4 text-sm">
      <pre className="font-sans whitespace-pre-wrap break-words">{query.data.text}</pre>
      {query.data.truncated && <p>{t('truncated')}</p>}
    </div>
  )
}
