'use client'

import { createContext, useContext, type ReactNode } from 'react'
import { FileTextIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { useDocumentEvidence } from '@/lib/hooks/use-document-status'
import { Popover, PopoverContent, PopoverTitle, PopoverTrigger } from '@/components/ui/popover'
import { EvidenceConversation, EvidenceLinks } from './document-evidence'

export const CitationMessage = createContext<string | undefined>(undefined)

function CitedDocument({
  conversation,
  message,
  marker,
}: {
  conversation: string
  message: string
  marker: string
}) {
  const t = useTranslations('chat.documentJobs')
  const evidence = useDocumentEvidence(conversation, message, true)
  if (evidence.isFetching) return <span role="status">{t('loadingSources')}</span>
  if (evidence.isError) return <span role="alert">{t('unavailable')}</span>
  return <EvidenceLinks evidence={evidence} marker={marker} />
}

export function DocumentCitation({ children }: { children?: ReactNode }) {
  const conversation = useContext(EvidenceConversation)
  const message = useContext(CitationMessage)
  const t = useTranslations('chat.documentJobs')
  const literal = typeof children === 'string' ? children : ''
  const parts = /^\[doc([1-9][0-9]{0,5})(?::([^\[\]\n]{1,100}))?\]$/.exec(literal)
  if (!conversation || !parts) return <sup>{children}</sup>
  const [, num, location] = parts
  const label = t('documentNumber', { number: num })
  const page = location?.match(/^p([0-9]+)$/)?.[1]
  const description = page ? t('page', { page }) : location
  const text = description ? label + ' · ' + description : label
  if (!message) return <sup className="text-muted-foreground">{text}</sup>
  return (
    <Popover>
      <PopoverTrigger className="inline-flex max-w-full items-center rounded-md border border-border bg-muted px-1.5 align-middle text-xs font-medium leading-5 text-muted-foreground hover:text-foreground">
        <span className="truncate">{text}</span>
      </PopoverTrigger>
      <PopoverContent className="w-72 space-y-2 wrap-anywhere p-3 text-sm" side="top">
        <PopoverTitle className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
          <FileTextIcon aria-hidden="true" className="size-3.5" />
          {t('answerSources')}
        </PopoverTitle>
        <CitedDocument conversation={conversation} message={message} marker={literal} />
      </PopoverContent>
    </Popover>
  )
}
