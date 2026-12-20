import type { ReactNode } from 'react'
import type { Agent, MessagesEnvelope } from '@/lib/types'
import type { RoomDetail } from '@/lib/types/room'
import type { User } from '@/lib/types/user'
import type { ConversationRuntimeStatus } from '@/lib/stores/chat-navigator-store'
import type { ChatCommandActions } from '@/lib/chat/commands/chat-command-types'
import type { AssistantPanelKind } from '@/lib/hooks/use-private-chat'
import type { WorkflowAssistResponse } from '@/lib/types/workflow'
import type { SettingsTestChatOptions } from './presets/settings-test-chat'
import type { MoldyPublicTranscript } from './moldy-shared-transcript'

export interface ConversationHistoryStatus {
  conversationId: string
  source?: MessagesEnvelope['conversation_source']
  runId?: string
  runStatus?: string
  messageCount: number
  ready: boolean
  loading: boolean
  failed: boolean
  retry: () => void
}

export interface ConversationOptions {
  agentId?: string
  agent?: Agent
  user?: User | null
  emptyContent?: ReactNode
  threadHeader?: ReactNode
  readOnly?: boolean
  features?: { attachments?: boolean; steer?: boolean; queue?: boolean }
  commandActions?: ChatCommandActions
  onBeforeNewMessage?: () => void
  onNewMessageAccepted?: () => void
  onStreamEnd?: (didMutate: boolean) => void
  onHistoryChange?: (status: ConversationHistoryStatus) => void
  onRuntimeStatusChange?: (status: ConversationRuntimeStatus) => void
}

export interface AssistantChatOptions {
  createMode?: boolean
  agentId: string
  panel?: AssistantPanelKind
  active?: boolean
  agentName?: string
  agentImageUrl?: string
  emptyContent?: ReactNode
  initialMessage?: string
}

export interface BuilderChatOptions {
  sessionId?: string
  initialMessage?: string
  requestId?: string
  onCompleted?: (agentId: string, roomSessionId?: string) => void
  onRequest?: (requestId: string) => void
  onSessionCreated?: (sessionId: string) => void
}

export interface WorkflowChatOptions {
  workflowId: string
  revision: number
  authorized: boolean
  canSend: boolean
  hasProposal: boolean
  onProposal: (proposal: WorkflowAssistResponse) => void
  onReview: () => void
}

export type MoldyChatProps =
  | { preset: 'room'; room: RoomDetail; surface?: 'chat' | 'files' }
  | ({ preset: 'conversation'; draft?: boolean } & ConversationOptions &
      ({ conversationId: string } | { agentId: string; conversationId?: undefined }))
  | ({
      preset: 'quote'
      conversationId: string
      features?: { steer?: boolean; queue?: boolean }
    } & Omit<ConversationOptions, 'features'>)
  | {
      preset: 'skillBuilder'
      sessionId: string
      emptyContent?: ReactNode
      onStreamEnd?: () => void
    }
  | ({ preset: 'agentBuilder' } & BuilderChatOptions)
  | ({ preset: 'settingsAssistant' } & AssistantChatOptions)
  | ({ preset: 'settingsTest' } & SettingsTestChatOptions)
  | {
      preset: 'pendingAgent'
      onFirstMessage: (message: string) => Promise<void>
      agentName?: string
      agentImageUrl?: string
      emptyContent?: ReactNode
    }
  | ({ preset: 'workflowEditor' } & WorkflowChatOptions)
  | { preset: 'shared'; transcript: MoldyPublicTranscript }
