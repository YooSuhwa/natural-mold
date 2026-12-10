'use client'

import type { ReactNode } from 'react'
import { AuiConfig, AssistantRuntimeProvider, type AssistantRuntime } from '@assistant-ui/react'
import { HiTLContext, type HiTLContextValue } from '@/lib/chat/hitl-context'
import { createMoldyChatTools } from '@/lib/chat/tool-ui-registry'
import { AssistantThread, type AssistantThreadProps } from './assistant-thread'
import { getChatPreset, supportsConversationCommands, type ChatPresetName } from './chat-presets'

interface InteractiveChatProps {
  readonly preset: ChatPresetName
  readonly runtime: AssistantRuntime
  readonly hitlValue?: HiTLContextValue
  readonly threadProps: AssistantThreadProps
  readonly wrapThread?: (thread: ReactNode) => ReactNode
}

export function MoldyChatView({
  preset,
  runtime,
  hitlValue,
  threadProps,
  wrapThread,
}: InteractiveChatProps) {
  const settings = getChatPreset(preset)
  const config = AuiConfig({
    tools: createMoldyChatTools(
      settings.toolkit,
      settings.mcpApps ? threadProps.conversationId : undefined,
    ),
  })
  const thread = (
    <AssistantThread
      {...settings.thread}
      {...threadProps}
      enableBranchActions={supportsConversationCommands(preset)}
    />
  )

  return (
    <AssistantRuntimeProvider runtime={runtime} config={config}>
      <HiTLContext.Provider value={hitlValue ?? null}>
        {wrapThread ? wrapThread(thread) : thread}
      </HiTLContext.Provider>
    </AssistantRuntimeProvider>
  )
}
