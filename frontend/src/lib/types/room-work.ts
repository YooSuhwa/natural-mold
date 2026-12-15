import type { RoomFileVersion } from '@/lib/types/room-file'
import type { RoomTimelineAssignment, RoomTimelineAuthor } from '@/lib/ag-ui/room-types'

export type RoomWorkGroup = 'unassigned' | 'waiting' | 'decisions'

interface ProposalExecution {
  identity_mode: 'fixed' | 'per_user'
  models: number
  tools: number
  mcp_servers: number
  skills: number
}

export interface RoomWorkItem {
  kind:
    | 'unassigned'
    | 'queued'
    | 'waiting'
    | 'question'
    | 'approval'
    | 'connection'
    | 'result_unknown'
    | 'result_review'
    | 'file_review'
    | 'proposal'
  target_id: string
  message_id: string
  thread_id: string
  message_label: string
  request_id: string
  task_id: string
  assignment_id: string | null
  assignee: RoomTimelineAuthor | null
  attempt_no: number | null
  detail_allowed: boolean
  routing_choices?: {
    plan?: {
      product: 'opinions' | 'synthesis'
      parallel: RoomPlanStep[]
      following: RoomPlanStep[]
    } | null
    plan_token?: string | null
    candidate_ids: string[]
    can_invite: boolean
    can_request_opinions?: boolean
    no_action_suggested?: boolean
    recommended_id?: string | null
    existing_task_id?: string | null
    existing_thread?: { thread_id: string; message_id: string } | null
  } | null
  can_build_agent?: boolean
  can_retry: boolean
  proposal: {
    target: RoomTimelineAuthor
    execution: ProposalExecution[]
    zero_cost: boolean
    max_cost_usd: string | null
  } | null
}

export interface RoomWorkPage {
  group: RoomWorkGroup
  items: RoomWorkItem[]
  total: number
}

export interface RoomAgentWorkPage {
  items: {
    assignment: RoomTimelineAssignment
    thread_id: string
    message_label: string
    current: boolean
    created_at: string
    updated_at: string
    result_ids: string[]
    files: RoomFileVersion[]
  }[]
  has_more: boolean
}

type RoomPlanStep = {
  agent_id: string
  purpose: 'opinion' | 'investigate' | 'draft' | 'review' | 'aggregate'
}
