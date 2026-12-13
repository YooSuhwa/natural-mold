'use client'

import { createContext, useContext } from 'react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import {
  MAX_RESOURCE_CONTEXT_REFERENCES,
  resourceContextReferenceKey,
  type ResourceContextReference,
} from '@/lib/chat/context/resource-context'

export const DocumentRetries = createContext<readonly ResourceContextReference[]>([])

export function DocumentRetryActions({
  selected,
  add,
}: {
  readonly selected: readonly ResourceContextReference[]
  readonly add: (reference: ResourceContextReference) => void
}) {
  const refs = useContext(DocumentRetries)
  const t = useTranslations('chat.documentJobs')
  const keys = new Set(selected.map(resourceContextReferenceKey))
  const pending = refs.filter((ref) => !keys.has(resourceContextReferenceKey(ref)))
  if (!pending.length) return null
  return (
    <div className="flex flex-wrap gap-2">
      {pending.map((ref) => (
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="max-w-full"
          key={resourceContextReferenceKey(ref)}
          disabled={selected.length >= MAX_RESOURCE_CONTEXT_REFERENCES}
          onClick={() => add(ref)}
        >
          <span className="truncate">
            {t('document_selection' in ref && ref.document_selection ? 'useRead' : 'attachAgain', {
              filename: ref.label ?? ref.id,
            })}
          </span>
        </Button>
      ))}
    </div>
  )
}
