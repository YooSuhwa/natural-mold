'use client'

import { useDraftChatRuntime } from './use-draft-chat-runtime'
import type { MoldyChatProps } from '../moldy-chat-options'
import { AssistantWelcome, creationImage } from './assistant-welcome'
import { MoldyChatView } from '../moldy-chat-view'

export function PendingAgentChat({
  onFirstMessage,
  agentName,
  agentImageUrl,
  emptyContent,
}: Extract<MoldyChatProps, { preset: 'pendingAgent' }>) {
  const runtime = useDraftChatRuntime(onFirstMessage)
  return (
    <MoldyChatView
      preset="settingsAssistant"
      runtime={runtime}
      threadProps={{
        agentName,
        agentImageUrl: agentImageUrl ?? creationImage,
        emptyContent: emptyContent ?? <AssistantWelcome agentName={agentName} createMode />,
      }}
    />
  )
}
