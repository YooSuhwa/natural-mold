'use client'

import { officeBuilderRoom, returnNewAgentToOffice } from '@/lib/office-builder-return'
import { useCallback, useState } from 'react'
import { useRouter } from 'next/navigation'
import { roomBuilderActions } from '@/lib/hooks/use-room-builder-return'
import { MoldyChat } from '@/components/chat/moldy-chat'
import type { BuilderChatOptions } from '@/components/chat/moldy-chat-options'
import { BuilderPageShell } from './builder-page-shell'

export type BuilderPageParams = Pick<
  BuilderChatOptions,
  'initialMessage' | 'requestId' | 'sessionId'
>

function updateBuilderUrl(key: 'requestId' | 'sessionId', id: string) {
  const params = new URLSearchParams({ [key]: id })
  const room = officeBuilderRoom(new URLSearchParams(window.location.search))
  if (room) params.set('officeRoom', room)
  window.history.replaceState(null, '', `/agents/new/conversational?${params}`)
}

export function AgUiBuilderPage({ params }: { readonly params: BuilderPageParams }) {
  const router = useRouter()
  const [createdId, setCreatedId] = useState<string>()
  const onSessionCreated = useCallback((id: string) => {
    setCreatedId(id)
    updateBuilderUrl('sessionId', id)
  }, [])
  const onRequest = useCallback((id: string) => updateBuilderUrl('requestId', id), [])
  const sessionId = params.sessionId ?? createdId
  const onCompleted = useCallback(
    async (agentId: string, roomSessionId?: string) => {
      if (!roomSessionId) {
        if (!returnNewAgentToOffice(agentId)) router.replace(`/agents/${agentId}`)
        return
      }
      const atBuilder = () => {
        const url = new URL(window.location.href)
        return (
          sessionId === roomSessionId &&
          url.pathname === '/agents/new/conversational' &&
          url.searchParams.get('sessionId') === roomSessionId
        )
      }
      if (!atBuilder()) return
      let destination = `/agents/${agentId}`
      try {
        const target = await roomBuilderActions.roomReturn(roomSessionId)
        if (target.agent_id === agentId)
          destination = `/projects/${target.room_id}?panel=work&builderSession=${roomSessionId}`
      } catch {
        // A former Room member can still open the agent they just created.
      }
      if (atBuilder()) router.replace(destination)
    },
    [router, sessionId],
  )
  return (
    <BuilderPageShell sessionId={params.sessionId ?? createdId}>
      <MoldyChat
        preset="agentBuilder"
        {...params}
        onRequest={onRequest}
        onSessionCreated={onSessionCreated}
        onCompleted={onCompleted}
      />
    </BuilderPageShell>
  )
}
