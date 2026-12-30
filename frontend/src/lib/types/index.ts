import type { ArtifactSummary } from './artifact'
import type { RuntimePolicyV1 } from './runtime-policy'

export * from './credential'
export * from './tool'
export * from './mcp'
export * from './skill'
export * from './skill-builder'
export * from './skill-evaluation'
export * from './skill-revision'
export * from './model'
export * from './health'
export * from './usage'
export * from './memory'
export * from './agent-api'
export * from './audit'
export * from './artifact'
export * from './runtime-policy'

export type AgentIdentityMode = 'fixed' | 'per_user'

export interface AgentBrief {
  id: string
  name: string
  description?: string | null
  image_url?: string | null
}

export interface ModelBrief {
  id: string
  display_name: string
  context_window?: number | null
}

export interface McpToolBrief {
  unsupported_stdio?: boolean
  id: string
  name: string
  call_name?: string | null
  pinned?: boolean
  server_id: string
  server_name?: string | null
}

export interface ToolBrief {
  id: string
  name: string
  call_name?: string | null
  pinned?: boolean
  icon_id?: string | null
}

export interface SkillBrief {
  id: string
  name: string
  slug?: string
  kind?: 'text' | 'package'
  description?: string | null
}

export interface ModelParams {
  reasoning_effort?: string
  temperature?: number
  top_p?: number
  max_tokens?: number
}

export interface MiddlewareConfigEntry {
  type: string
  params: Record<string, unknown>
}

export interface Agent {
  id: string
  moldy_home?: true | null
  my_permissions?: string[]
  runtime_name: string
  identity_mode: AgentIdentityMode
  name: string
  description: string | null
  system_prompt: string
  model: ModelBrief | null
  tools: ToolBrief[]
  mcp_tools: McpToolBrief[]
  skills: SkillBrief[]
  sub_agents: AgentBrief[]
  status: string
  is_favorite: boolean
  model_params: ModelParams | null
  middleware_configs: MiddlewareConfigEntry[]
  template_id: string | null
  created_at: string
  updated_at: string
  last_used_at?: string | null
  image_url: string | null
  image_source?: AgentImageSource | null
  image_appearance_version?: number | null
  image_capture_version?: number | null
  opener_questions: string[] | null
  can_manage_model_connection?: boolean
  llm_credential_id?: string | null
  unread_count: number
  model_fallback_ids?: string[] | null
  runtime_policy: RuntimePolicyV1 | null
  runtime_policy_effective: RuntimePolicyV1
  runtime_policy_source: 'legacy_compat' | 'stored'
  required_link_ids?: string[]
  tool_manifest_prompt_active?: boolean
  owner_only_settings?: string[]
  owner_model_connected?: boolean
  shared_link_ids?: string[]
  hidden_links?: Partial<Record<'tool' | 'mcp_tool' | 'skill' | 'agent', number>>
}

export type AgentImageSource = '3d' | 'generated'

export interface AgentImageUpload {
  image_url: string | null
  image_source: AgentImageSource
  image_appearance_version: number
  image_capture_version: number
  image_etag: string
  previous_image_etag: string
  updated_at: string
  previous_updated_at: string
}

export interface ToolManifestPreview {
  prompt: string
}

export interface AgentSummary {
  id: string
  my_permissions?: string[]
  name: string
  description: string | null
  status: string
  is_favorite: boolean
  image_url: string | null
  model_display_name: string | null
  tool_count: number
  fallback_count: number
  created_at: string
  updated_at: string
  last_used_at?: string | null
  unread_count: number
}

export interface AgentCreateRequest {
  name: string
  description?: string
  system_prompt: string
  model_id: string
  identity_mode?: AgentIdentityMode
  tool_ids?: string[]
  mcp_tool_ids?: string[]
  pinned_tool_ids?: string[]
  pinned_mcp_tool_ids?: string[]
  skill_ids?: string[]
  sub_agent_ids?: string[]
  template_id?: string
  model_params?: ModelParams
  middleware_configs?: MiddlewareConfigEntry[]
  opener_questions?: string[]
  llm_credential_id?: string | null
  model_fallback_ids?: string[] | null
  runtime_policy?: RuntimePolicyV1 | null
}

export interface AgentUpdateRequest {
  name?: string
  description?: string
  system_prompt?: string
  model_id?: string
  identity_mode?: AgentIdentityMode
  tool_ids?: string[]
  mcp_tool_ids?: string[]
  pinned_tool_ids?: string[]
  pinned_mcp_tool_ids?: string[]
  skill_ids?: string[]
  sub_agent_ids?: string[]
  /** S29: replaces the required marks of every link; omitted leaves them unchanged. */
  required_link_ids?: string[]
  is_favorite?: boolean
  model_params?: ModelParams
  middleware_configs?: MiddlewareConfigEntry[]
  opener_questions?: string[]
  llm_credential_id?: string | null
  model_fallback_ids?: string[] | null
  runtime_policy?: RuntimePolicyV1 | null
  shown_link_ids?: string[]
  remove_hidden_links?: boolean
}

export interface Template {
  id: string
  name: string
  description: string | null
  category: string
  system_prompt: string
  recommended_tools: string[] | null
  recommended_skill_slugs: string[] | null
  recommended_model_id: string | null
  usage_example: string | null
  created_at: string
}

export type ConversationSort = 'updated' | 'created'
export type AgentSort = 'recent' | 'created'
export type NavigatorMode = 'agent_grouped' | 'recent_agents' | 'recent_sessions'

export type ConversationRunStatus =
  | 'queued'
  | 'running'
  | 'interrupted'
  | 'canceling'
  | 'canceled'
  | 'completed'
  | 'failed'
  | 'stale'

export interface ConversationRunActivityMetric {
  kind: string
  namespace: string[]
  call_id: string | null
  name: string | null
  elapsed_ms: number | null
}

export interface ConversationRunMetrics {
  terminal_state: string | null
  elapsed_ms: number | null
  ttft_ms: number | null
  generation_ms: number | null
  tokens_per_second: number | null
  prompt_tokens: number | null
  completion_tokens: number | null
  cache_creation_tokens: number | null
  cache_read_tokens: number | null
  estimated_cost: number | null
  usage_complete: boolean
  root_tool_calls: number | null
  descendant_tool_calls: number | null
  root_subagent_calls: number | null
  descendant_subagent_calls: number | null
  activity_json: ConversationRunActivityMetric[]
  activity_truncated: boolean
}

export interface ConversationRun {
  model_name?: string | null
  id: string
  conversation_id: string
  agent_id: string
  parent_run_id: string | null
  status: ConversationRunStatus
  source: string
  worker_instance_id: string | null
  interrupt_id: string | null
  last_event_id: string | null
  input_preview: string | null
  steer_enabled?: boolean | null
  refusal_retried?: boolean
  error_code: string | null
  error_message: string | null
  cancel_requested_at: string | null
  started_at: string | null
  heartbeat_at: string | null
  completed_at: string | null
  created_at: string
  updated_at: string
  metrics: ConversationRunMetrics | null
}

export interface Conversation {
  id: string
  agent_id: string
  title: string | null
  is_pinned: boolean
  unread_count: number
  last_read_at: string | null
  last_unread_at: string | null
  last_activity_source: string
  last_activity_at: string
  created_at: string
  updated_at: string
  active_run?: ConversationRun | null
}

export interface ConversationListEnvelope {
  items: Conversation[]
  next_cursor: string | null
  has_more: boolean
}

export interface ConversationAgentBrief {
  id: string
  name: string
  image_url: string | null
}

export interface ConversationWithAgent extends Conversation {
  agent: ConversationAgentBrief
}

export interface ConversationWithAgentListEnvelope {
  items: ConversationWithAgent[]
  next_cursor: string | null
  has_more: boolean
}

export interface ConversationPageParams {
  limit?: number
  cursor?: string | null
  q?: string | null
  sort?: ConversationSort
}

export interface ConversationUpdateRequest {
  title?: string
  is_pinned?: boolean
}

export interface ToolCallInfo {
  id?: string
  name: string
  args: Record<string, unknown>
}

export interface MessageFeedbackBrief {
  rating: 'up' | 'down'
}

export interface MessageAttachmentBrief {
  id: string
  filename: string
  mime_type: string
  size_bytes: number
  url: string
}

export type ChatImageDescription =
  | { status: 'ready'; text: string }
  | { status: 'unavailable'; reason: string }

export interface FileItem {
  source: 'generated' | 'attached'
  id: string
  name: string
  mime_type: string
  extension?: string | null
  kind?: string | null
  size_bytes?: number | null
  preview_url: string
  download_url: string
  message_id?: string | null
  created_at: string
  editable: boolean
  model_input?: string | null
  image_description?: ChatImageDescription | null
  image_description_uses?: {
    message_id: string
    runtime_message_id?: string | null
    image_description: ChatImageDescription
  }[]
}

export interface Message {
  is_steer?: boolean
  is_inbox_input?: boolean
  id: string
  runtime_message_id?: string | null
  conversation_id: string
  role: 'user' | 'assistant' | 'tool'
  content: string
  tool_calls: ToolCallInfo[] | null
  tool_call_id: string | null
  tool_name?: string | null
  created_at: string
  feedback?: MessageFeedbackBrief | null
  attachments?: MessageAttachmentBrief[] | null
  artifacts?: ArtifactSummary[] | null
  parent_id?: string | null
  branch_checkpoint_id?: string | null
  siblings?: string[]
  sibling_checkpoint_ids?: string[]
  branch_index?: number | null
  branch_total?: number | null
  usage?: TokenUsageBreakdown | null
}

export interface TokenUsageBreakdown {
  prompt_tokens: number
  completion_tokens: number
  cache_creation_tokens: number
  cache_read_tokens: number
  estimated_cost?: number
  ttft_ms?: number
  generation_ms?: number
  tokens_per_second?: number
}

export interface MessagesEnvelope {
  export_title?: string | null
  conversation_source?: string | null
  messages: Message[]
  active_run?: ConversationRun | null
  latest_run?: ConversationRun | null
  assistant_edit?: { agent_id: string; revision: string } | null
  active_tip_message_id?: string | null
  active_checkpoint_id?: string | null
  total_estimated_cost?: number
}

export interface DebugTraceSummary {
  trace_id: string
  provider: string
  name: string
  status: string
  source: string | null
  started_at: string
  completed_at: string | null
  duration_ms: number | null
  total_tokens: number | null
  moldy_run_id: string
  langfuse_url: string | null
  fallback: boolean
  fallback_reason: string | null
}

export interface DebugTraceSpan {
  id: string
  parent_id: string | null
  name: string
  kind: string
  status: string
  started_at: string | null
  ended_at: string | null
  duration_ms: number | null
  input: unknown
  output: unknown
  metadata: Record<string, unknown>
}

export interface DebugTraceListResponse {
  conversation_id: string
  langfuse_enabled: boolean
  traces: DebugTraceSummary[]
  fallback_reason: string | null
}

export interface DebugTraceDetailResponse {
  conversation_id: string
  trace: DebugTraceSummary
  spans: DebugTraceSpan[]
  raw: Record<string, unknown>[] | Record<string, unknown> | null
  fallback_reason: string | null
}

export interface MessageFeedbackRow {
  id: string
  message_id: string
  conversation_id: string
  rating: 'up' | 'down'
  comment: string | null
  created_at: string
}

export interface UploadResponse {
  id: string
  filename: string
  mime_type: string
  size_bytes: number
  url: string
  created_at: string
}

export type SSEEventType =
  | 'message_start'
  | 'content_delta'
  | 'tool_call_start'
  | 'tool_call_result'
  | 'file_event'
  | 'memory_proposed'
  | 'memory_saved'
  | 'memory_rejected'
  | 'memory_deleted'
  | 'message_end'
  | 'error'
  | 'interrupt'
  | 'stale'
  | 'moldy.excluded_capabilities'

export interface ActionRequest {
  cost_required?: boolean
  cost_preview?: unknown
  registered_tool?: boolean
  tool_label?: string
  account_label?: string
  destination?: string
  approval_reason?: string
  name: string
  args: Record<string, unknown>
  description?: string
}

export type DecisionType = 'approve' | 'edit' | 'reject' | 'respond'

export interface ReviewConfig {
  action_name: string
  allowed_decisions: DecisionType[]
  session_consent_eligible?: boolean
}

export interface StandardInterruptPayload {
  interrupt_id: string
  namespace?: string[]
  action_requests: ActionRequest[]
  review_configs: ReviewConfig[]
  native?: 'auth_required'
  auth_request_id?: string
}

export interface AuthRequiredInterruptPayload {
  interrupt_id: string
  type: 'auth_required'
  auth_request_id?: string
  reason?: string
  items?: unknown[]
  attempt?: number
  allowed_decisions?: DecisionType[]
}

export type InterruptPayload = StandardInterruptPayload | AuthRequiredInterruptPayload

export interface Decision {
  type: DecisionType
  edited_action?: { name?: string; args: Record<string, unknown> }
  message?: string
  scope?: 'session'
  attempt?: number
}

export interface ResumeDecisionsRequest {
  decisions: Decision[]
}

export interface StalePayload {
  reason: 'broker_lost' | 'broker_lost_no_id' | 'run_worker_lost' | 'broker_gap'
  last_event_id: string | null
}

export type SSEEvent = { id?: string } & (
  | { event: 'message_start'; data: { id: string; role: string } }
  | { event: 'content_delta'; data: { delta?: string; content?: string } }
  | {
      event: 'tool_call_start'
      data: { tool_call_id?: string; tool_name: string; parameters: Record<string, unknown> }
    }
  | {
      event: 'tool_call_result'
      data: { tool_call_id?: string; tool_name: string; result: string }
    }
  | { event: 'file_event'; data: import('./artifact').FileEventPayload }
  | { event: 'moldy.excluded_capabilities'; data: unknown }
  | { event: 'memory_proposed'; data: import('./memory').MemoryEventPayload }
  | { event: 'memory_saved'; data: import('./memory').MemoryEventPayload }
  | { event: 'memory_rejected'; data: import('./memory').MemoryEventPayload }
  | { event: 'memory_deleted'; data: import('./memory').MemoryEventPayload }
  | {
      event: 'message_end'
      data: {
        content: string
        usage: Partial<TokenUsageBreakdown> & Record<string, number>
        status?: 'completed' | 'failed' | 'canceled'
      }
    }
  | { event: 'error'; data: { message: string; code?: string } }
  | { event: 'interrupt'; data: InterruptPayload }
  | { event: 'stale'; data: StalePayload }
)

export interface UserInputOption {
  id?: string
  label: string
  description?: string
  disabled?: boolean
}

export interface UserInputQuestion {
  id?: string
  label?: string
  question?: string
  type: 'single_select' | 'multi_select' | 'text'
  options?: UserInputOption[]
  required?: boolean
}

export interface UsageSummary {
  period: string
  total_tokens: number
  prompt_tokens: number
  completion_tokens: number
  estimated_cost_usd: number
  by_agent: AgentUsageRow[]
}

export interface AgentUsageRow {
  agent_id: string
  agent_name: string
  total_tokens: number
  estimated_cost: number
}

export interface BuilderSession {
  has_room_return?: boolean
  id: string
  status: 'building' | 'streaming' | 'preview' | 'confirming' | 'completed' | 'failed'
  current_phase: number
  user_request: string
  intent: BuilderIntent | null
  tools_result: BuilderToolRecommendation[] | null
  middlewares_result: BuilderMiddlewareRecommendation[] | null
  system_prompt: string | null
  draft_config: BuilderDraftConfig | null
  agent_id: string | null
  conversation_id: string | null
  error_message: string | null
  created_at: string
  updated_at: string
}

export interface BuilderConversation extends BuilderSession {
  conversation_id: string
  conversation_agent_id: string
}

export interface BuilderIntent {
  agent_name: string
  agent_name_ko: string
  agent_description: string
  primary_task_type: string
  tool_preferences: string
  output_style: string
  response_tone: string
  use_cases: string[]
  constraints: string[]
  required_capabilities: string[]
}

export interface BuilderToolRecommendation {
  tool_name: string
  description: string
  reason: string
}

export interface BuilderMiddlewareRecommendation {
  middleware_name: string
  description: string
  reason: string
}

export interface BuilderDraftConfig {
  name: string
  name_ko: string
  description: string
  system_prompt: string
  tools: string[]
  middlewares: string[]
  model_name: string
  primary_task_type: string
  use_cases: string[]
}

export type BuilderSSEEventType =
  | 'phase_progress'
  | 'sub_agent_start'
  | 'sub_agent_end'
  | 'build_preview'
  | 'build_failed'
  | 'error'
  | 'info'
  | 'stream_end'

export type BuilderSSEEvent =
  | {
      event: 'phase_progress'
      data: {
        phase: number
        status: 'started' | 'completed' | 'failed' | 'warning'
        message?: string
      }
    }
  | { event: 'sub_agent_start'; data: { phase: number; agent_name: string } }
  | { event: 'sub_agent_end'; data: { phase: number; result_summary: string } }
  | { event: 'build_preview'; data: { draft_config: BuilderDraftConfig } }
  | { event: 'build_failed'; data: { message: string } }
  | { event: 'error'; data: { phase: number; message: string; recoverable: boolean } }
  | { event: 'info'; data: Record<string, unknown> }
  | { event: 'stream_end'; data: Record<string, unknown> }

export interface AssistantToolCallResult {
  tool_name: string
  success: boolean
  summary: string
}

export interface AgentTrigger {
  id: string
  agent_id: string
  name: string
  trigger_type: 'interval' | 'cron' | 'one_time'
  schedule_config: { interval_minutes?: number; cron_expression?: string; scheduled_at?: string }
  input_message: string
  timezone: string
  conversation_policy: string
  schedule_conversation_id: string | null
  target_conversation_id: string | null
  status: 'active' | 'paused' | 'completed' | 'error'
  last_run_at: string | null
  next_run_at: string | null
  last_status: 'running' | 'success' | 'failed' | 'skipped' | null
  last_error: string | null
  run_count: number
  failure_count: number
  max_runs: number | null
  end_at: string | null
  auto_pause_after_failures: number | null
  approval_policy: 'inbox' | 'blocked'
  stop_condition?: string | null
  stop_reason?: string | null
  created_at: string
  updated_at: string
  agent_name?: string | null
  schedule_conversation_title?: string | null
  schedule_conversation_unread_count?: number
}

export interface TriggerCreateRequest {
  name?: string
  trigger_type: 'interval' | 'cron' | 'one_time'
  schedule_config: Record<string, unknown>
  input_message: string
  timezone?: string
  conversation_policy?: string
  target_conversation_id?: string | null
  max_runs?: number | null
  end_at?: string | null
  auto_pause_after_failures?: number | null
  approval_policy?: 'inbox' | 'blocked'
  stop_condition?: string | null
}

export interface TriggerUpdateRequest {
  name?: string
  trigger_type?: AgentTrigger['trigger_type']
  schedule_config?: Record<string, unknown>
  input_message?: string
  timezone?: string
  conversation_policy?: string
  target_conversation_id?: string | null
  status?: AgentTrigger['status']
  max_runs?: number | null
  end_at?: string | null
  auto_pause_after_failures?: number | null
  approval_policy?: 'inbox' | 'blocked'
  stop_condition?: string | null
}

export interface TriggerRun {
  id: string
  trigger_id: string
  agent_id: string
  user_id: string
  conversation_id: string | null
  status:
    | 'queued'
    | 'running'
    | 'waiting'
    | 'canceling'
    | 'success'
    | 'failed'
    | 'skipped'
    | 'canceled'
  source: 'scheduled' | 'run_now'
  input_message: string
  error_message: string | null
  output_preview: string | null
  stop_condition?: string | null
  stop_reason?: string | null
  duration_ms: number | null
  thread_id: string | null
  checkpoint_id: string | null
  trace_id: string | null
  started_at: string
  finished_at: string | null
  created_at: string
}

export interface TriggerSummary {
  total_unread: number
  active_count: number
}

import type { ToolInstance } from './tool'

/**
 * @deprecated Use `ToolInstance` from `@/lib/types/tool` directly.
 */
export type Tool = ToolInstance

export interface MiddlewareRegistryItem {
  type: string
  name: string
  display_name: string
  description: string
  category: 'context' | 'planning' | 'safety' | 'reliability' | 'provider' | string
  config_schema: Record<string, unknown>
  provider_specific: string | null
  superseded_by?: string | null
  disabled_reason?: string | null
}
