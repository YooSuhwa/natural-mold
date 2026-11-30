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
  /** S29: linked ids whose link is required (12.2). */
  requiredLinkIds: Set<string>
  temperature: number
  topP: number
  maxTokens: number
  selectedMiddlewareTypes: Set<string>
  openerQuestions: string[]
  runtimePolicy: RuntimePolicyV1 | null
  /**
   * What the agent has stored. The editors only choose middleware types and
   * set three model params, so a save sends the other params back from here
   * (for example human_in_the_loop interrupt_on, or recursion_limit).
   */
  storedMiddlewareConfigs: MiddlewareConfigEntry[]
  storedModelParams: ModelParams | null
}

function jsonEqual(left: unknown, right: unknown): boolean {
  return JSON.stringify(left) === JSON.stringify(right)
}

function cloneRuntimePolicy(policy: RuntimePolicyV1 | null | undefined): RuntimePolicyV1 | null {
  if (policy === null || policy === undefined) return null
  return {
    version: policy.version,
    filesystem: { mode: policy.filesystem.mode },
    todo: { enabled: policy.todo.enabled },
    summarization:
      policy.summarization.mode === 'auto'
        ? { mode: 'auto' }
        : { mode: 'preset', preset: policy.summarization.preset },
    ...(policy.tool_approval ? { tool_approval: structuredClone(policy.tool_approval) } : {}),
    ...(policy.reference ? { reference: { ...policy.reference } } : {}),
    ...cloneAsyncSubagents(policy),
    // Goals allowed is the default and is not stored.
    ...(policy.goals?.enabled === false ? { goals: { enabled: false } } : {}),
  }
}

function cloneAsyncSubagents(policy: RuntimePolicyV1): Pick<RuntimePolicyV1, 'async_subagents'> {
  const agents = policy.async_subagents?.agents
  // A section without subagents is not stored: leave it out.
  return agents && Object.keys(agents).length > 0
    ? { async_subagents: { agents: structuredClone(agents) } }
    : {}
}

/** The background subagents in a fixed order, with the server's defaults filled in. */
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
  if (
    left.version !== right.version ||
    left.filesystem.mode !== right.filesystem.mode ||
    left.todo.enabled !== right.todo.enabled ||
    left.summarization.mode !== right.summarization.mode ||
    JSON.stringify(left.tool_approval ?? null) !== JSON.stringify(right.tool_approval ?? null) ||
    // Unset and "connected" are the same policy: the server stores neither.
    (left.reference?.past_conversations ?? true) !==
      (right.reference?.past_conversations ?? true) ||
    (left.reference?.conversation_messages ?? false) !==
      (right.reference?.conversation_messages ?? false) ||
    // No section and a section without subagents are the same policy too.
    asyncSubagentsKey(left) !== asyncSubagentsKey(right) ||
    (left.goals?.enabled ?? true) !== (right.goals?.enabled ?? true)
  ) {
    return false
  }
  if (left.summarization.mode === 'auto') return true
  return (
    right.summarization.mode === 'preset' &&
    left.summarization.preset === right.summarization.preset
  )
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
    selectedMiddlewareTypes: new Set(
      agent.middleware_configs?.map((middleware) => middleware.type) ?? [],
    ),
    openerQuestions: [...(agent.opener_questions ?? [])],
    runtimePolicy: cloneRuntimePolicy(agent.runtime_policy),
    storedMiddlewareConfigs: structuredClone(agent.middleware_configs ?? []),
    storedModelParams: structuredClone(agent.model_params ?? null),
  }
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
    description: draft.description || undefined,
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
    model_fallback_ids: draft.fallbackIds.length > 0 ? draft.fallbackIds : null,
    runtime_policy: cloneRuntimePolicy(draft.runtimePolicy),
  }
}
