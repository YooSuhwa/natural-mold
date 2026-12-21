'use client'

import { createContext, useMemo, type ReactNode } from 'react'
import { useAuiState } from '@assistant-ui/react'
import { composerRefsSchema } from './composer-refs'
import { useMainBinding } from './main-conversation'
import type {
  AppendMessage,
  AttachmentAdapter,
  RunConfig,
  ThreadMessage,
} from '@assistant-ui/react'

import type { createQueueDraftState } from './chat-queue-draft'

export interface AgUiChatActions {
  readonly queueDraftState: ReturnType<typeof createQueueDraftState>
  readonly outputPolicyVersion?: string | null
  readonly resolveMessageId?: (
    message: Pick<ThreadMessage, 'id' | 'metadata'>,
  ) => Promise<string | undefined>
  readonly getBranchRunConfig: (
    operation: 'edit' | 'regenerate',
    message: Pick<ThreadMessage, 'id' | 'metadata'>,
    existing?: RunConfig,
  ) => Promise<RunConfig>
  readonly queueDraft: (message: AppendMessage, steer: boolean) => Promise<void>
  readonly shouldQueue: boolean
  readonly historyPending?: boolean
  readonly canStopActiveRun?: boolean
  readonly attachmentAdapter?: AttachmentAdapter
  readonly stopActiveRun: () => Promise<void>
}

export const AgUiChatActionContext = createContext<AgUiChatActions | null>(null)

type ActionProps = { conversationId: string; actions: AgUiChatActions; children: ReactNode }

export function ConversationActions(props: ActionProps) {
  const main = useMainBinding(props.conversationId)
  if (main?.inlineChoices && main.actions.includes('queue_edit')) return <MainActions {...props} />
  return (
    <AgUiChatActionContext.Provider value={props.actions}>
      {props.children}
    </AgUiChatActionContext.Provider>
  )
}

function MainActions({ actions, children }: ActionProps) {
  const needsReceipt = useAuiState((state) => {
    const refs = state.composer.runConfig.custom?.moldy_refs
    if (!refs) return false
    const parsed = composerRefsSchema.safeParse(refs)
    return parsed.success && parsed.data.bindings.some((item) => item.kind === 'mcp_tool')
  })
  const value = useMemo(
    () => (needsReceipt && !actions.shouldQueue ? { ...actions, shouldQueue: true } : actions),
    [actions, needsReceipt],
  )
  return <AgUiChatActionContext.Provider value={value}>{children}</AgUiChatActionContext.Provider>
}
