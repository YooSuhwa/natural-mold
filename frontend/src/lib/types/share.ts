import type { Message } from './index'

export interface LegacyTraceEvent {
  id: string | null
  event: string
  data: Record<string, unknown>
}

export interface ProtocolTraceEvent {
  id: string | null
  method: string
  data?: unknown
  namespace?: string[]
  params?: {
    namespace?: string[]
    timestamp?: string | number
    data?: unknown
  }
  seq?: number | null
  event_id?: string | null
  upstream_event_id?: string | null
  run_id?: string | null
  type?: string | null
}

export type TraceEvent = LegacyTraceEvent | ProtocolTraceEvent

export interface TurnTrace {
  assistant_msg_id: string
  events: TraceEvent[]
  last_event_id: string | null
  linked_message_ids: string[] | null
  created_at: string
  completed_at: string | null
}

export interface ShareLink {
  id: string
  share_token: string
  conversation_id: string
  created_at: string
  published_at: string
  revoked_at: string | null
  has_unpublished_changes: boolean
}

export interface SharedAgentBrief {
  name: string
  description: string | null
  image_url: string | null
}

export interface SharedConversationView {
  share_token: string
  conversation_title: string | null
  conversation_created_at: string
  agent: SharedAgentBrief
  messages: Message[]
  traces: TurnTrace[]
  shared_at: string
  connection_stop_notice?: boolean
  connection_stopped?: boolean
}
