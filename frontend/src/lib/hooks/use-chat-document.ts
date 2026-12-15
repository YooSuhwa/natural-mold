'use client'

import { apiFetch } from '@/lib/api/client'
import type { MessageAttachmentBrief } from '@/lib/types'
import { accessRevision } from '@moldy/room-client/access-change'
import { currentOrgScope, isOrgScopeCurrent } from '@moldy/room-client/org-scope-signal'
import { useEffect, useState } from 'react'
import { useRouter } from 'next/navigation'
import { useMutation, useQuery } from '@tanstack/react-query'
import { conversationsApi } from '@/lib/api/conversations'
import { listArtifactVersions } from '@/lib/api/artifacts'
import { documentKeys } from '@/lib/api/document-keys'
import type { ArtifactSummary } from '@/lib/types'
import {
  resourceContextReferenceSchema,
  type ResourceContextReference,
} from '@/lib/chat/context/resource-context'

type DocumentRef = Extract<ResourceContextReference, { kind: 'artifact' }>

export function versionLabel(name: string, number: number) {
  return `${name.slice(0, 240)} v${number}`
}

export function useNewDocumentChat(selected: ArtifactSummary) {
  const router = useRouter()
  return useMutation({
    mutationFn: async () => {
      const agent = selected.agent_id
      if (!agent) return
      const scope = currentOrgScope()
      const revision = accessRevision()
      const chat = await conversationsApi.create(agent)
      if (!isOrgScopeCurrent(scope) || revision !== accessRevision()) return
      sessionStorage.setItem(
        'document:' + chat.id,
        JSON.stringify({ kind: 'artifact', id: selected.id, version_id: selected.version_id }),
      )
      router.push('/agents/' + agent + '/conversations/' + chat.id)
    },
  })
}

export function useChatDocument(
  conversationId: string,
  add: (ref: ResourceContextReference) => void,
  opened: DocumentRef | null,
) {
  const [failedChat, setFailedChat] = useState<string | null>(null)
  useEffect(() => {
    const key = 'document:' + conversationId
    const scope = currentOrgScope()
    const revision = accessRevision()
    const controller = new AbortController()
    async function restore() {
      const json = sessionStorage.getItem(key)
      if (!json) return
      const ref = resourceContextReferenceSchema.parse(JSON.parse(json))
      if (ref.kind !== 'artifact' || !ref.version_id) throw new Error()
      const data = await listArtifactVersions(ref.id, controller.signal)
      const item = data.items.find((v) => v.version_id === ref.version_id)
      if (!item || !data.read_enabled) throw new Error()
      if (
        controller.signal.aborted ||
        !isOrgScopeCurrent(scope) ||
        revision !== accessRevision() ||
        sessionStorage.getItem(key) !== json
      )
        return
      sessionStorage.removeItem(key)
      setFailedChat(null)
      add({ ...ref, label: versionLabel(item.original_filename, item.version_number) })
    }
    void restore().catch(() => {
      if (!controller.signal.aborted) setFailedChat(conversationId)
    })
    return () => controller.abort()
  }, [conversationId, add])
  const versions = useQuery({
    queryKey: documentKeys.versions(opened?.id ?? '', null, 'editor'),
    enabled: !!opened,
    gcTime: 0,
    retry: false,
    queryFn: ({ signal }) => listArtifactVersions(opened?.id ?? '', signal),
  })
  return { failed: failedChat === conversationId, versions }
}

export function useUploadMetadata(file: string, selected: boolean) {
  return useQuery({
    queryKey: documentKeys.metadata(file),
    enabled: !!file && selected,
    gcTime: 0,
    retry: false,
    queryFn: ({ signal }) =>
      apiFetch<MessageAttachmentBrief>('/api/uploads/' + file + '/metadata', { signal }),
  })
}
