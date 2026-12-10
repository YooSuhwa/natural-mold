import type { Toolkit } from '@assistant-ui/react'
import type { AssistantThreadProps } from './assistant-thread'
import { ALL_TOOLKIT, BUILDER_TOOLKIT, WORKFLOW_EDITOR_TOOLKIT } from '@/lib/chat/tool-ui-registry'

interface ChatPreset {
  readonly toolkit: Toolkit
  readonly thread: Pick<
    AssistantThreadProps,
    'compact' | 'variant' | 'agentImagePublicAsset' | 'enableComposerResources'
  >
  readonly mcpApps?: boolean
}

export const chatPresets = {
  room: { toolkit: {}, thread: { variant: 'room', enableComposerResources: false } },
  conversation: { toolkit: ALL_TOOLKIT, thread: {}, mcpApps: true },
  quote: { toolkit: ALL_TOOLKIT, thread: { compact: true }, mcpApps: true },
  skillBuilder: { toolkit: ALL_TOOLKIT, thread: {}, mcpApps: true },
  agentBuilder: { toolkit: BUILDER_TOOLKIT, thread: { variant: 'builder' } },
  settingsAssistant: {
    toolkit: ALL_TOOLKIT,
    thread: { compact: true, agentImagePublicAsset: true, enableComposerResources: false },
  },
  settingsTest: { toolkit: ALL_TOOLKIT, thread: { compact: true }, mcpApps: true },
  workflowEditor: { toolkit: WORKFLOW_EDITOR_TOOLKIT, thread: { compact: true } },
} satisfies Record<string, ChatPreset>

export type ChatPresetName = keyof typeof chatPresets
export type ConversationChatPreset = Extract<
  ChatPresetName,
  'conversation' | 'quote' | 'skillBuilder'
>

export function supportsConversationCommands(preset: ChatPresetName = 'conversation') {
  return ['conversation', 'quote', 'skillBuilder', 'settingsTest'].includes(preset)
}

export function getChatPreset(name: ChatPresetName): ChatPreset {
  return chatPresets[name]
}
