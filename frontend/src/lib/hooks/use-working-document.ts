'use client'

import { accessRevision } from '@moldy/room-client/access-change'
import { currentOrgScope, isOrgScopeCurrent } from '@moldy/room-client/org-scope-signal'
import { useEffect, useRef } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiFetch } from '@/lib/api/client'
import { artifactKeys, finishRevision, type RevisionProposal } from '@/lib/api/artifacts'
import { conversationKeys } from './use-conversations'
import { useDocumentCapabilities } from '@/lib/chat/use-document-uploads'
import { MOLDY_BRANCH_SWITCHED_EVENT } from '@/lib/chat/branch-switch-events'
import type { ResourceContextReference } from '@/lib/chat/context/resource-context'

type Document = {
  id: string
  name: string
  version_id: string
  version_number: number
  policy: 'follow' | 'pinned'
  edit_target_id: string | null
  current: boolean
  proposal: RevisionProposal | null
}
type State = { generation: number; document: Document | null }
type Bind = { id: string; version_id: string; selection?: { start: number; end: number } }
const path = (cid: string) => '/api/conversations/' + cid + '/working-document'
export const workingKey = (cid: string) => ['working-document', cid] as const

export function useWorkingDocument(cid: string, running = false) {
  const cache = useQueryClient()
  const capabilities = useDocumentCapabilities(!!cid).data
  const enabled = !!cid && capabilities?.editor_protocol === 1 && !!capabilities.revisions
  const key = workingKey(cid)
  const state = useQuery({
    queryKey: key,
    enabled,
    gcTime: 0,
    retry: false,
    queryFn: ({ signal }) => apiFetch<State>(path(cid), { signal }),
  })
  useEffect(() => {
    if (!enabled) return
    const refresh = () => {
      void cache.resetQueries({ queryKey: workingKey(cid) })
    }
    window.addEventListener(MOLDY_BRANCH_SWITCHED_EVENT, refresh)
    return () => window.removeEventListener(MOLDY_BRANCH_SWITCHED_EVENT, refresh)
  }, [cid, cache, enabled])
  const activeRun = useRef<string | null>(null)
  useEffect(() => {
    const finished = !running && activeRun.current === cid
    activeRun.current = enabled && running ? cid : null
    if (enabled && finished) {
      void cache.invalidateQueries({ queryKey: workingKey(cid) })
      void cache.invalidateQueries({ queryKey: artifactKeys.conversation(cid) })
    }
  }, [enabled, running, cid, cache])
  const data = enabled && !state.isError ? state.data : null
  const doc = data?.document
  const scope = currentOrgScope()
  const revision = accessRevision()
  const hasAccess = () => isOrgScopeCurrent(scope) && revision === accessRevision()
  const action = useMutation({
    mutationFn: async (input: Bind | 'detach' | 'confirm' | 'cancel') => {
      if (!hasAccess()) return
      if (!data) throw Error('Missing working version')
      if (
        typeof input === 'object' &&
        !input.selection &&
        doc?.current &&
        doc.policy === 'follow' &&
        !doc.edit_target_id &&
        doc.id === input.id &&
        doc.version_id === input.version_id
      )
        return
      if (input === 'confirm' || input === 'cancel') {
        if (!doc?.proposal) throw Error('Missing draft')
        const saved = await finishRevision(doc.id, doc.proposal, input === 'confirm')
        if (!hasAccess()) return
        await cache.invalidateQueries({ queryKey: conversationKeys.files(cid) })
        if (!hasAccess()) return
        await cache.invalidateQueries({ queryKey: artifactKeys.all })
        if (
          hasAccess() &&
          saved &&
          input === 'confirm' &&
          doc.proposal.validation?.operation === 'agent_convert' &&
          saved.artifact_id !== doc.id
        ) {
          return {
            cid,
            source: doc.id,
            sourceVersion: doc.version_id,
            id: saved.artifact_id,
            version: saved.version_id,
          }
        }
      } else {
        const next = await apiFetch<State>(
          path(cid) + (input === 'detach' ? '?expected_generation=' + data.generation : ''),
          input === 'detach'
            ? { method: 'DELETE' }
            : {
                method: 'PUT',
                body: JSON.stringify({
                  artifact_id: input.id,
                  pinned_version_id: input.version_id,
                  policy: 'follow',
                  expected_generation: data.generation,
                  selection: input.selection,
                }),
              },
        )
        if (hasAccess()) cache.setQueryData(key, next)
      }
    },
    onSettled: () => (hasAccess() ? cache.invalidateQueries({ queryKey: key }) : undefined),
  })
  const reference: ResourceContextReference | undefined =
    doc && data
      ? {
          kind: 'artifact',
          id: doc.id,
          version_id: doc.version_id,
          working_generation: data.generation,
          edit_target_id: doc.edit_target_id ?? undefined,
          label: doc.name.slice(0, 230) + ' v' + doc.version_number,
        }
      : undefined
  return { doc, reference, action, loaded: !!data, failed: enabled && state.isError }
}
