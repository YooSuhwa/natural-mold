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

function rangeKey(ref: ResourceContextReference) {
  const selection = 'document_selection' in ref ? ref.document_selection : undefined
  return selection
    ? [selection.run_id, selection.job_id, selection.revision, selection.blocks[0]].join(':')
    : ''
}

function sections(refs: readonly ResourceContextReference[], ref: ResourceContextReference) {
  if (!rangeKey(ref)) return
  const keys = new Set(
    refs
      .filter((item) => resourceContextReferenceKey(item) === resourceContextReferenceKey(ref))
      .map(rangeKey)
      .filter(Boolean),
  )
  const index = [...keys].indexOf(rangeKey(ref))
  if (index < 0 || keys.size < 2) return
  return { index: index + 1, total: keys.size }
}

export function useSelectedRangeLabel() {
  const retries = useContext(DocumentRetries)
  const t = useTranslations('chat.documentJobs')
  return (ref: ResourceContextReference) => {
    const info = sections(retries, ref)
    return info ? t('selectedSection', info) : t('readOnlyRange')
  }
}

export function DocumentRetryActions({
  atLimit,
  selected,
  add,
  replace,
  onChosen,
}: {
  readonly atLimit?: boolean
  readonly selected: readonly ResourceContextReference[]
  readonly add: (reference: ResourceContextReference) => void
  readonly replace?: (current: ResourceContextReference, next: ResourceContextReference) => void
  readonly onChosen?: () => void
}) {
  const refs = useContext(DocumentRetries)
  const t = useTranslations('chat.documentJobs')
  const chosen = new Map(selected.map((ref) => [resourceContextReferenceKey(ref), ref]))
  const unique = new Map(
    refs.map((ref) => [resourceContextReferenceKey(ref) + ':' + rangeKey(ref), ref]),
  )
  const pending = [...unique].filter(([, ref]) => {
    const current = chosen.get(resourceContextReferenceKey(ref))
    if (!current) return true
    if (!replace || !rangeKey(ref) || rangeKey(ref) === rangeKey(current)) return false
    return (
      current.kind === 'file' ||
      (current.kind === 'artifact' &&
        !current.annotations &&
        !current.edit_target_id &&
        !current.working_generation)
    )
  })
  if (!pending.length) return null
  return (
    <div className="flex flex-wrap gap-2">
      {pending.map(([key, ref]) => {
        const current = chosen.get(resourceContextReferenceKey(ref))
        const part = sections(refs, ref)
        const filename = part
          ? t('sectionNumber', { filename: ref.label ?? ref.id, ...part })
          : (ref.label ?? ref.id)
        return (
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="max-w-full"
            key={key}
            disabled={!current && (atLimit || selected.length >= MAX_RESOURCE_CONTEXT_REFERENCES)}
            onClick={() => {
              if (current) replace?.(current, ref)
              else add(ref)
              onChosen?.()
            }}
          >
            <span className="truncate">
              {current
                ? t('replaceRead', { filename })
                : rangeKey(ref)
                  ? t('useRead', { filename })
                  : t('attachAgain', { filename })}
            </span>
          </Button>
        )
      })}
    </div>
  )
}
