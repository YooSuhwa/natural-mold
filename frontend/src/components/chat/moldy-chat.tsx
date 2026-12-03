'use client'

import type { MoldyChatProps } from './moldy-chat-options'
import { MoldySharedTranscript } from './moldy-shared-transcript'
import {
  ConversationChat,
  NewConversationChat,
  SkillBuilderChat,
} from './presets/conversation-chat'
import { AgentBuilderChat } from './presets/agent-builder-chat'
import { PendingAgentChat } from './presets/pending-agent-chat'
import { AssistantAgUiRuntime } from './presets/assistant-chat'
import { SettingsTestChat } from './presets/settings-test-chat'
import { RoomChat } from './presets/room-chat'
import { AgUiWorkflowEditor } from './presets/workflow-editor-chat'

export type { MoldyChatProps } from './moldy-chat-options'

export function MoldyChat(props: MoldyChatProps) {
  switch (props.preset) {
    case 'room':
      return <RoomChat key={props.room.id} room={props.room} surface={props.surface} />
    case 'conversation':
      return props.conversationId === undefined ? (
        <NewConversationChat {...props} />
      ) : (
        <ConversationChat {...props} conversationId={props.conversationId} />
      )
    case 'quote':
      return <ConversationChat {...props} />
    case 'skillBuilder':
      return <SkillBuilderChat {...props} />
    case 'agentBuilder':
      return <AgentBuilderChat {...props} />
    case 'pendingAgent':
      return <PendingAgentChat {...props} />
    case 'settingsAssistant':
      return <AssistantAgUiRuntime {...props} />
    case 'settingsTest':
      return <SettingsTestChat {...props} />
    case 'workflowEditor':
      return <AgUiWorkflowEditor {...props} />
    case 'shared':
      return <MoldySharedTranscript {...props.transcript} />
  }
}
