export type RoomResponseMode = 'mention_only' | 'suggest' | 'automatic'
export type RoomAgentRole = 'member' | 'researcher' | 'writer' | 'reviewer'
export type RoomMemberRole = 'owner' | 'manager' | 'editor' | 'member'
export type RoomMemberSource = 'owner' | 'direct' | 'group'

export interface RoomLifecycle {
  id: string
  archived_at: string | null
}

export interface RoomGovernance extends RoomLifecycle {
  permissions: string[]
}

export interface RoomSummary extends RoomLifecycle {
  activity?: { unread: boolean; badge_count: number; decisions: number; running: boolean } | null
  name: string | null
  purpose: string | null
  response_mode: RoomResponseMode
  created_at: string
  updated_at: string
  last_activity_at: string
}

export interface RoomDetail extends RoomSummary {
  location_scope?: string | null
  metadata_version?: number
  instructions?: string | null
  instruction_version?: number
  instruction_file_version_ids?: string[]
  textCommandsAvailable?: boolean
  owner_user_id: string
  permissions: string[]
}

export interface RoomCreateResult extends RoomDetail {
  projection_status: 'confirmed' | 'pending'
}

export interface RoomListFilter {
  activity?: boolean
  attention?: boolean
  search?: string
  archived?: boolean
  limit?: number
  offset?: number
  include_room_id?: string
}

export interface RoomPage {
  attention?: RoomSummary[]
  items: RoomSummary[]
  has_more: boolean
  pinned: RoomSummary | null
}

export interface RoomAgentCandidate {
  agent_id: string
  display_name: string
}

export interface RoomAgentParticipant extends RoomAgentCandidate {
  is_team_lead?: boolean
  role: RoomAgentRole
  availability: 'available' | 'unavailable'
}

export interface RoomHumanParticipant {
  user_id: string
  display_name: string
  role: RoomMemberRole
  sources: RoomMemberSource[]
}

export interface RoomParticipants {
  agents: RoomAgentParticipant[]
  humans: RoomHumanParticipant[]
}

export interface RoomAgentInvite {
  agent_id: string
  role: RoomAgentRole
}

export type RoomAgentUpdate = RoomAgentInvite & { is_team_lead?: boolean }

export interface RoomUpdate {
  response_mode: RoomResponseMode
}
