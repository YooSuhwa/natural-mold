'use client'

import {
  isMoldyBranchSwitchedEvent,
  MOLDY_BRANCH_SWITCHED_EVENT,
} from '@/lib/chat/branch-switch-events'
import { useAui, useAuiState } from '@assistant-ui/react'
import { useCallback, useEffect, useState } from 'react'

import {
  addResourceContextReference,
  mergeResourceContextMetadata,
  removeResourceContextReference,
  resourceContextMetadata,
  type AddResourceContextResult,
  type ResourceContextReference,
} from './resource-context'

const EMPTY_CUSTOM: Readonly<Record<string, unknown>> = {}
const EMPTY_REFERENCES: readonly ResourceContextReference[] = []

export function mergeWorkingReference(
  refs: readonly ResourceContextReference[],
  working?: ResourceContextReference,
) {
  if (!working || working.kind !== 'artifact') return refs
  const docs = refs.filter((r) => r.kind === 'artifact' || r.kind === 'file')
  if (!docs.length) return refs.length < 8 ? [...refs, working] : refs
  if (
    docs.length !== 1 ||
    docs[0].kind !== 'artifact' ||
    docs[0].document_selection ||
    docs[0].id !== working.id ||
    docs[0].version_id !== working.version_id
  )
    return refs
  return refs.map((ref) => (ref === docs[0] ? working : ref))
}

export function useResourceContextComposer(
  resetKey?: string | number | null,
  initialReferences: readonly ResourceContextReference[] = EMPTY_REFERENCES,
  working?: ResourceContextReference,
): {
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
  }>(() => ({ resetKey, refs: initialReferences }))
  const references = Object.is(selection.resetKey, resetKey) ? selection.refs : EMPTY_REFERENCES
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
        return refs.length === previous.refs.length ? previous : { ...previous, refs }
      })
    }
    window.addEventListener(MOLDY_BRANCH_SWITCHED_EVENT, dropOldQuotes)
    return () => window.removeEventListener(MOLDY_BRANCH_SWITCHED_EVENT, dropOldQuotes)
  }, [])
  const runConfigCustom = useAuiState((state) => state.composer.runConfig.custom ?? EMPTY_CUSTOM)
  const outbound = mergeWorkingReference(references, working)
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

  const add = useCallback(
    (reference: ResourceContextReference): AddResourceContextResult => {
      const result = addResourceContextReference(references, reference)
      if (result.kind === 'added') setSelection({ resetKey, refs: result.refs })
      return result
    },
    [references, resetKey],
  )
  const remove = useCallback(
    (reference: ResourceContextReference): void => {
      setSelection({ resetKey, refs: removeResourceContextReference(references, reference) })
    },
    [references, resetKey],
  )
  const clear = useCallback((): void => setSelection({ resetKey, refs: [] }), [resetKey])
  const update = useCallback(
    (reference: ResourceContextReference, next: ResourceContextReference) => {
      setSelection({ resetKey, refs: references.map((item) => (item === reference ? next : item)) })
    },
    [references, resetKey],
  )

  useEffect(() => {
    if (outbound.length > 0) return
    const nextCustom = mergeResourceContextMetadata(runConfigCustom, [])
    if (nextCustom === runConfigCustom || !Object.hasOwn(runConfigCustom, 'resource_context'))
      return
    aui.composer.setRunConfig({ custom: nextCustom })
  }, [aui, outbound.length, runConfigCustom])

  return { references, add, remove, clear, update }
}
