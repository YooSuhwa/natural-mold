import { buildMiddlewareConfigs, buildModelParams } from '@/lib/agents/build-agent-create-request'
import type {
  Agent,
  AgentIdentityMode,
  AgentUpdateRequest,
  MiddlewareConfigEntry,
  ModelParams,
  RuntimePolicyV1,
} from '@/lib/types'
import { arraysEqual, setsEqual } from '@/lib/utils'

export const DEFAULT_TEMPERATURE = 0.7
export const DEFAULT_TOP_P = 1.0
export const DEFAULT_MAX_TOKENS = 4096

export type AgentSettingsDraft = {
  name: string
  description: string
  systemPrompt: string
  modelId: string
  identityMode: AgentIdentityMode
  fallbackIds: string[]
  selectedToolIds: Set<string>
  selectedMcpToolIds: Set<string>
  selectedSkillIds: Set<string>
  selectedSubAgentIds: Set<string>
  requiredLinkIds: Set<string>
  temperature: number
  topP: number
  maxTokens: number
  highReasoning: boolean
  selectedMiddlewareTypes: Set<string>
  openerQuestions: string[]
  runtimePolicy: RuntimePolicyV1 | null
  storedMiddlewareConfigs: MiddlewareConfigEntry[]
  storedModelParams: ModelParams | null
}

function jsonEqual(left: unknown, right: unknown): boolean {
  return JSON.stringify(left) === JSON.stringify(right)
}

function cloneRuntimePolicy(policy: RuntimePolicyV1 | null | undefined): RuntimePolicyV1 | null {
  if (policy === null || policy === undefined) return null
  const copy = structuredClone(policy)
  if (!copy.async_subagents?.agents || Object.keys(copy.async_subagents.agents).length === 0) {
    delete copy.async_subagents
  }
  if (copy.goals?.enabled !== false) delete copy.goals
  return copy
}

function asyncSubagentsKey(policy: RuntimePolicyV1): string {
  return JSON.stringify(
    Object.entries(policy.async_subagents?.agents ?? {})
      .sort(([left], [right]) => left.localeCompare(right))
      .map(([id, item]) => [
        id,
        item.notify_parent !== false,
        item.update_strategy === 'interrupt',
      ]),
  )
}

function runtimePoliciesEqual(
  left: RuntimePolicyV1 | null,
  right: RuntimePolicyV1 | null,
): boolean {
  if (left === null || right === null) return left === right
  return jsonEqual(comparablePolicy(left), comparablePolicy(right))
}

function comparablePolicy(policy: RuntimePolicyV1) {
  return {
    version: policy.version,
    filesystem: policy.filesystem.mode,
    todo: policy.todo.enabled,
    summarization: policy.summarization.mode === 'auto' ? 'auto' : policy.summarization.preset,
    tool_approval: policy.tool_approval ?? null,
    reference: [
      policy.reference?.past_conversations ?? true,
      policy.reference?.conversation_messages ?? false,
    ],
    async_subagents: asyncSubagentsKey(policy),
    goals: policy.goals?.enabled ?? true,
  } satisfies Record<keyof RuntimePolicyV1, unknown>
}

export function createEmptyAgentSettingsDraft(): AgentSettingsDraft {
  return {
    name: '',
    description: '',
    systemPrompt: '',
    modelId: '',
    identityMode: 'per_user',
    fallbackIds: [],
    selectedToolIds: new Set(),
    selectedMcpToolIds: new Set(),
    selectedSkillIds: new Set(),
    selectedSubAgentIds: new Set(),
    requiredLinkIds: new Set(),
    temperature: DEFAULT_TEMPERATURE,
    topP: DEFAULT_TOP_P,
    maxTokens: DEFAULT_MAX_TOKENS,
    highReasoning: false,
    selectedMiddlewareTypes: new Set(),
    openerQuestions: [],
    runtimePolicy: null,
    storedMiddlewareConfigs: [],
    storedModelParams: null,
  }
}

export function buildAgentSettingsDraftFromAgent(agent: Agent): AgentSettingsDraft {
  return {
    name: agent.name,
    description: agent.description ?? '',
    systemPrompt: agent.system_prompt,
    modelId: agent.model?.id ?? '',
    identityMode: agent.identity_mode,
    fallbackIds: [...(agent.model_fallback_ids ?? [])],
    selectedToolIds: new Set(agent.tools.map((tool) => tool.id)),
    selectedMcpToolIds: new Set(agent.mcp_tools?.map((tool) => tool.id) ?? []),
    selectedSkillIds: new Set(agent.skills?.map((skill) => skill.id) ?? []),
    selectedSubAgentIds: new Set(agent.sub_agents?.map((subAgent) => subAgent.id) ?? []),
    requiredLinkIds: new Set(agent.required_link_ids ?? []),
    temperature: agent.model_params?.temperature ?? DEFAULT_TEMPERATURE,
    topP: agent.model_params?.top_p ?? DEFAULT_TOP_P,
    maxTokens: agent.model_params?.max_tokens ?? DEFAULT_MAX_TOKENS,
    highReasoning: agent.model_params?.reasoning_effort === 'high',
    selectedMiddlewareTypes: new Set(
      agent.middleware_configs?.map((middleware) => middleware.type) ?? [],
    ),
    openerQuestions: [...(agent.opener_questions ?? [])],
    runtimePolicy: cloneRuntimePolicy(agent.runtime_policy),
    storedMiddlewareConfigs: structuredClone(agent.middleware_configs ?? []),
    storedModelParams: structuredClone(agent.model_params ?? null),
  }
}

export function savedSettingsVersion(agent: Agent): string {
  const settings = JSON.stringify(
    [buildAgentSettingsDraftFromAgent(agent), agent.llm_credential_id],
    (_key, value: unknown) => (value instanceof Set ? [...value].sort() : value),
  )
  let hash = 2166136261
  for (let i = 0; i < settings.length; i += 1)
    hash = Math.imul(hash ^ settings.charCodeAt(i), 16777619)
  return (hash >>> 0).toString(36)
}

export function isAgentSettingsDraftDirty(
  draft: AgentSettingsDraft,
  baseline: AgentSettingsDraft | null,
): boolean {
  if (!baseline) return false
  return (
    draft.name !== baseline.name ||
    draft.description !== baseline.description ||
    draft.systemPrompt !== baseline.systemPrompt ||
    draft.modelId !== baseline.modelId ||
    draft.identityMode !== baseline.identityMode ||
    draft.temperature !== baseline.temperature ||
    draft.topP !== baseline.topP ||
    draft.maxTokens !== baseline.maxTokens ||
    draft.highReasoning !== baseline.highReasoning ||
    !setsEqual(draft.selectedToolIds, baseline.selectedToolIds) ||
    !setsEqual(draft.selectedMcpToolIds, baseline.selectedMcpToolIds) ||
    !setsEqual(draft.selectedSkillIds, baseline.selectedSkillIds) ||
    !setsEqual(draft.selectedSubAgentIds, baseline.selectedSubAgentIds) ||
    !setsEqual(draft.requiredLinkIds, baseline.requiredLinkIds) ||
    !setsEqual(draft.selectedMiddlewareTypes, baseline.selectedMiddlewareTypes) ||
    !arraysEqual(draft.openerQuestions, baseline.openerQuestions) ||
    !arraysEqual(draft.fallbackIds, baseline.fallbackIds) ||
    !runtimePoliciesEqual(draft.runtimePolicy, baseline.runtimePolicy) ||
    !jsonEqual(draft.storedMiddlewareConfigs, baseline.storedMiddlewareConfigs) ||
    !jsonEqual(draft.storedModelParams, baseline.storedModelParams)
  )
}

export function mergeUntouchedAgentSettingsDraft(
  draft: AgentSettingsDraft,
  previousBaseline: AgentSettingsDraft,
  nextBaseline: AgentSettingsDraft,
): AgentSettingsDraft {
  return {
    name: draft.name === previousBaseline.name ? nextBaseline.name : draft.name,
    description:
      draft.description === previousBaseline.description
        ? nextBaseline.description
        : draft.description,
    systemPrompt:
      draft.systemPrompt === previousBaseline.systemPrompt
        ? nextBaseline.systemPrompt
        : draft.systemPrompt,
    modelId: draft.modelId === previousBaseline.modelId ? nextBaseline.modelId : draft.modelId,
    identityMode:
      draft.identityMode === previousBaseline.identityMode
        ? nextBaseline.identityMode
        : draft.identityMode,
    fallbackIds: arraysEqual(draft.fallbackIds, previousBaseline.fallbackIds)
      ? nextBaseline.fallbackIds
      : draft.fallbackIds,
    selectedToolIds: setsEqual(draft.selectedToolIds, previousBaseline.selectedToolIds)
      ? nextBaseline.selectedToolIds
      : draft.selectedToolIds,
    selectedMcpToolIds: setsEqual(draft.selectedMcpToolIds, previousBaseline.selectedMcpToolIds)
      ? nextBaseline.selectedMcpToolIds
      : draft.selectedMcpToolIds,
    selectedSkillIds: setsEqual(draft.selectedSkillIds, previousBaseline.selectedSkillIds)
      ? nextBaseline.selectedSkillIds
      : draft.selectedSkillIds,
    selectedSubAgentIds: setsEqual(draft.selectedSubAgentIds, previousBaseline.selectedSubAgentIds)
      ? nextBaseline.selectedSubAgentIds
      : draft.selectedSubAgentIds,
    requiredLinkIds: setsEqual(draft.requiredLinkIds, previousBaseline.requiredLinkIds)
      ? nextBaseline.requiredLinkIds
      : draft.requiredLinkIds,
    temperature:
      draft.temperature === previousBaseline.temperature
        ? nextBaseline.temperature
        : draft.temperature,
    topP: draft.topP === previousBaseline.topP ? nextBaseline.topP : draft.topP,
    highReasoning:
      draft.highReasoning === previousBaseline.highReasoning
        ? nextBaseline.highReasoning
        : draft.highReasoning,
    maxTokens:
      draft.maxTokens === previousBaseline.maxTokens ? nextBaseline.maxTokens : draft.maxTokens,
    selectedMiddlewareTypes: setsEqual(
      draft.selectedMiddlewareTypes,
      previousBaseline.selectedMiddlewareTypes,
    )
      ? nextBaseline.selectedMiddlewareTypes
      : draft.selectedMiddlewareTypes,
    openerQuestions: arraysEqual(draft.openerQuestions, previousBaseline.openerQuestions)
      ? nextBaseline.openerQuestions
      : draft.openerQuestions,
    runtimePolicy: runtimePoliciesEqual(draft.runtimePolicy, previousBaseline.runtimePolicy)
      ? nextBaseline.runtimePolicy
      : draft.runtimePolicy,
    storedMiddlewareConfigs: jsonEqual(
      draft.storedMiddlewareConfigs,
      previousBaseline.storedMiddlewareConfigs,
    )
      ? nextBaseline.storedMiddlewareConfigs
      : draft.storedMiddlewareConfigs,
    storedModelParams: jsonEqual(draft.storedModelParams, previousBaseline.storedModelParams)
      ? nextBaseline.storedModelParams
      : draft.storedModelParams,
  }
}

export function buildAgentUpdateRequest(draft: AgentSettingsDraft): AgentUpdateRequest {
  return {
    name: draft.name,
    description: draft.description,
    system_prompt: draft.systemPrompt,
    model_id: draft.modelId,
    identity_mode: draft.identityMode,
    tool_ids: Array.from(draft.selectedToolIds),
    mcp_tool_ids: Array.from(draft.selectedMcpToolIds),
    skill_ids: Array.from(draft.selectedSkillIds),
    sub_agent_ids: Array.from(draft.selectedSubAgentIds),
    required_link_ids: Array.from(draft.requiredLinkIds),
    middleware_configs: buildMiddlewareConfigs(
      draft.selectedMiddlewareTypes,
      draft.storedMiddlewareConfigs,
    ),
    model_params: buildModelParams(draft, draft.storedModelParams),
    opener_questions: draft.openerQuestions,
    model_fallback_ids: draft.fallbackIds,
    runtime_policy: cloneRuntimePolicy(draft.runtimePolicy),
  }
}

const CONNECTION_FIELDS: readonly (keyof AgentUpdateRequest)[] = [
  'tool_ids',
  'mcp_tool_ids',
  'skill_ids',
  'sub_agent_ids',
  'required_link_ids',
]

export function rebaseAgentUpdate(
  data: AgentUpdateRequest,
  opened: Agent,
  latest: Agent,
): AgentUpdateRequest | null {
  const openedDraft = buildAgentSettingsDraftFromAgent(opened)
  if (isAgentSettingsDraftDirty(openedDraft, buildAgentSettingsDraftFromAgent(latest))) return null
  const unchanged = buildAgentUpdateRequest(openedDraft)
  const changes: AgentUpdateRequest = Object.fromEntries(
    Object.entries(data).filter(
      ([field, value]) => !jsonEqual(value, unchanged[field as keyof AgentUpdateRequest]),
    ),
  )
  const othersMayHaveHiddenConnections = latest.my_permissions !== undefined
  if (othersMayHaveHiddenConnections && CONNECTION_FIELDS.some((field) => field in changes))
    return null
  return changes
}
