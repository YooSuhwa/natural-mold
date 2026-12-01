'use client'

import { useCallback, useState } from 'react'
import { useRouter } from 'next/navigation'
import { MoldyChat } from '@/components/chat/moldy-chat'
import type { BuilderChatOptions } from '@/components/chat/moldy-chat-options'
import { BuilderPageShell } from './builder-page-shell'

export type BuilderPageParams = Pick<
  BuilderChatOptions,
  'initialMessage' | 'requestId' | 'sessionId'
>

function updateBuilderUrl(key: 'requestId' | 'sessionId', id: string) {
  window.history.replaceState(
    null,
    '',
    `/agents/new/conversational?${new URLSearchParams({ [key]: id })}`,
  )
}

export function AgUiBuilderPage({ params }: { readonly params: BuilderPageParams }) {
  const router = useRouter()
  const [createdId, setCreatedId] = useState<string>()
  const onSessionCreated = useCallback((id: string) => {
    setCreatedId(id)
    updateBuilderUrl('sessionId', id)
  }, [])
  const onRequest = useCallback((id: string) => updateBuilderUrl('requestId', id), [])
  const onCompleted = useCallback((id: string) => router.replace(`/agents/${id}`), [router])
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
