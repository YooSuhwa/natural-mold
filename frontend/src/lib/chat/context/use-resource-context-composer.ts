'use client'

import {
  isMoldyBranchSwitchedEvent,
  MOLDY_BRANCH_SWITCHED_EVENT,
} from '@/lib/chat/branch-switch-events'
import { useAui, useAuiState } from '@assistant-ui/react'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { composerRefsSchema } from '@/lib/ag-ui/composer-refs'
import { noteKey, withDocumentNotes, type DocumentNote } from './document-annotations'

import {
  MAX_RESOURCE_CONTEXT_REFERENCES,
  addResourceContextReference,
  mergeResourceContextMetadata,
  removeResourceContextReference,
  resourceContextMetadata,
  resourceContextReferencesSchema,
  type AddResourceContextResult,
  type ResourceContextReference,
} from './resource-context'

const NO_NOTES: readonly DocumentNote[] = []
const EMPTY_CUSTOM: Readonly<Record<string, unknown>> = {}
const EMPTY_REFERENCES: readonly ResourceContextReference[] = []

export function mergeWorkingReference(
  refs: readonly ResourceContextReference[],
  working?: ResourceContextReference,
  limit = MAX_RESOURCE_CONTEXT_REFERENCES,
) {
  if (!working || working.kind !== 'artifact') return refs
  const docs = refs.filter((r) => r.kind === 'artifact' || r.kind === 'file')
  if (!docs.length) return refs.length < limit ? [...refs, working] : refs
  if (
    docs.length !== 1 ||
    docs[0].kind !== 'artifact' ||
    docs[0].document_selection ||
    docs[0].id !== working.id ||
    docs[0].version_id !== working.version_id
  )
    return refs
  const pinned = docs[0]
  return refs.map((ref) =>
    ref !== pinned
      ? ref
      : pinned.annotations
        ? { ...working, annotations: pinned.annotations }
        : working,
  )
}

export function useResourceContextComposer(
  resetKey?: string | number | null,
  initialReferences: readonly ResourceContextReference[] = EMPTY_REFERENCES,
  working?: ResourceContextReference,
  initialNotes: readonly DocumentNote[] = NO_NOTES,
): {
  readonly notes: readonly DocumentNote[]
  readonly atLimit: boolean
  readonly regular: readonly ResourceContextReference[]
  readonly setNotes: (notes: readonly DocumentNote[]) => boolean
  readonly addNote: (note: DocumentNote) => AddResourceContextResult
  readonly references: readonly ResourceContextReference[]
  readonly add: (reference: ResourceContextReference) => AddResourceContextResult
  readonly remove: (reference: ResourceContextReference) => void
  readonly clear: () => void
  readonly update: (reference: ResourceContextReference, next: ResourceContextReference) => void
} {
  const aui = useAui()
  const [selection, setSelection] = useState<{
    readonly resetKey: typeof resetKey
    readonly refs: readonly ResourceContextReference[]
    readonly notes: readonly DocumentNote[]
  }>(() => ({ resetKey, refs: initialReferences, notes: initialNotes }))
  const sameDraft = Object.is(selection.resetKey, resetKey)
  const regular = sameDraft ? selection.refs : EMPTY_REFERENCES
  const notes = sameDraft ? selection.notes : NO_NOTES
  const references = useMemo(() => withDocumentNotes(regular, notes), [regular, notes])
  useEffect(() => {
    function dropOldQuotes(event: Event) {
      if (!isMoldyBranchSwitchedEvent(event)) return
      setSelection((previous) => {
        const refs = previous.refs.filter(
          (ref) =>
            !(
              ref.kind === 'conversation' &&
              ref.message_id &&
              ref.id === event.detail.conversationId
            ),
        )
        const kept = previous.notes.filter((n) => n.sourceId !== event.detail.conversationId)
        return refs.length === previous.refs.length && kept.length === previous.notes.length
          ? previous
          : { ...previous, refs, notes: kept }
      })
    }
    window.addEventListener(MOLDY_BRANCH_SWITCHED_EVENT, dropOldQuotes)
    return () => window.removeEventListener(MOLDY_BRANCH_SWITCHED_EVENT, dropOldQuotes)
  }, [])
  const runConfigCustom = useAuiState((state) => state.composer.runConfig.custom ?? EMPTY_CUSTOM)
  const slots = useMemo(() => {
    const inline = composerRefsSchema.safeParse(runConfigCustom.moldy_refs)
    return MAX_RESOURCE_CONTEXT_REFERENCES - (inline.success ? inline.data.bindings.length : 0)
  }, [runConfigCustom.moldy_refs])
  const atLimit = references.length >= slots
  const outbound = mergeWorkingReference(references, working, slots)
  const selectedKey = JSON.stringify(
    outbound.length ? resourceContextMetadata(outbound).resource_context : [],
  )
  const configuredKey = JSON.stringify(runConfigCustom.resource_context ?? null)

  useEffect(() => {
    if (outbound.length === 0 || selectedKey === configuredKey) return
    aui.composer.setRunConfig({
      custom: mergeResourceContextMetadata(runConfigCustom, outbound),
    })
  }, [aui, configuredKey, outbound, runConfigCustom, selectedKey])

  const setNotes = useCallback(
    (next: readonly DocumentNote[]) => {
      const refs = withDocumentNotes(regular, next)
      if (refs.length > slots) return false
      if (refs.length && !resourceContextReferencesSchema.safeParse(refs).success) return false
      setSelection({ resetKey, refs: regular, notes: next })
      return true
    },
    [resetKey, regular, slots],
  )
  const addNote = useCallback(
    (note: DocumentNote): AddResourceContextResult => {
      if (notes.some((n) => noteKey(n) === noteKey(note)))
        return { kind: 'duplicate', refs: references }
      const next = [...notes, note]
      if (!setNotes(next)) return { kind: 'limit', refs: references }
      return { kind: 'added', refs: withDocumentNotes(regular, next) }
    },
    [notes, regular, references, setNotes],
  )
  const add = useCallback(
    (reference: ResourceContextReference): AddResourceContextResult => {
      const result = addResourceContextReference(references, reference)
      if (result.kind === 'added' && atLimit) return { kind: 'limit', refs: references }
      if (result.kind === 'added') setSelection({ resetKey, refs: [...regular, reference], notes })
      return result
    },
    [references, resetKey, regular, notes, atLimit],
  )
  const remove = useCallback(
    (reference: ResourceContextReference): void => {
      setSelection({ resetKey, refs: removeResourceContextReference(regular, reference), notes })
    },
    [regular, resetKey, notes],
  )
  const clear = useCallback(
    (): void => setSelection({ resetKey, refs: [], notes: NO_NOTES }),
    [resetKey],
  )
  const update = useCallback(
    (reference: ResourceContextReference, next: ResourceContextReference) => {
      const refs = regular.map((item) => (item === reference ? next : item))
      if (resourceContextReferencesSchema.safeParse(withDocumentNotes(refs, notes)).success)
        setSelection({ resetKey, refs, notes })
    },
    [regular, resetKey, notes],
  )

  useEffect(() => {
    if (outbound.length > 0) return
    const nextCustom = mergeResourceContextMetadata(runConfigCustom, [])
    if (nextCustom === runConfigCustom || !Object.hasOwn(runConfigCustom, 'resource_context'))
      return
    aui.composer.setRunConfig({ custom: nextCustom })
  }, [aui, outbound.length, runConfigCustom])

  return { references, regular, notes, atLimit, addNote, setNotes, add, remove, clear, update }
}
