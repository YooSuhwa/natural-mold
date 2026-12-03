import type { RoomTimelineAuthor } from '@/lib/ag-ui/room-types'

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
