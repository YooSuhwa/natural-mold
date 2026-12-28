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
  pinnedToolIds: Set<string>
  pinnedMcpToolIds: Set<string>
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

export type AgentSettingsField = keyof AgentSettingsDraft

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

const SAME: {
  [Field in AgentSettingsField]: (
    left: AgentSettingsDraft[Field],
    right: AgentSettingsDraft[Field],
  ) => boolean
} = {
  name: Object.is,
  description: Object.is,
  systemPrompt: Object.is,
  modelId: Object.is,
  identityMode: Object.is,
  fallbackIds: arraysEqual,
  selectedToolIds: setsEqual,
  selectedMcpToolIds: setsEqual,
  selectedSkillIds: setsEqual,
  selectedSubAgentIds: setsEqual,
  requiredLinkIds: setsEqual,
  pinnedToolIds: setsEqual,
  pinnedMcpToolIds: setsEqual,
  temperature: Object.is,
  topP: Object.is,
  maxTokens: Object.is,
  highReasoning: Object.is,
  selectedMiddlewareTypes: setsEqual,
  openerQuestions: arraysEqual,
  runtimePolicy: runtimePoliciesEqual,
  storedMiddlewareConfigs: jsonEqual,
  storedModelParams: jsonEqual,
}
const FIELDS = Object.keys(SAME) as AgentSettingsField[]
const STORED_FIELDS: readonly AgentSettingsField[] = [
  'storedMiddlewareConfigs',
  'storedModelParams',
]

export const CONNECTION_FIELDS: readonly AgentSettingsField[] = [
  'selectedToolIds',
  'selectedMcpToolIds',
  'selectedSkillIds',
  'selectedSubAgentIds',
  'requiredLinkIds',
  'pinnedToolIds',
  'pinnedMcpToolIds',
]

function linkedOnly(ids: Set<string>, settings: AgentSettingsDraft): Set<string> {
  return new Set(
    [...ids].filter(
      (id) =>
        settings.selectedToolIds.has(id) ||
        settings.selectedMcpToolIds.has(id) ||
        settings.selectedSkillIds.has(id) ||
        settings.selectedSubAgentIds.has(id),
    ),
  )
}

export function sameField<Field extends AgentSettingsField>(
  field: Field,
  left: AgentSettingsDraft,
  right: AgentSettingsDraft,
): boolean {
  if (field === 'modelId' || field === 'highReasoning')
    return left.modelId === right.modelId && left.highReasoning === right.highReasoning
  if (field === 'pinnedToolIds' || field === 'pinnedMcpToolIds') {
    const selected = field === 'pinnedToolIds' ? left.selectedToolIds : left.selectedMcpToolIds
    const pins = field === 'pinnedToolIds' ? 'pinnedToolIds' : 'pinnedMcpToolIds'
    return [...selected].every((id) => left[pins].has(id) === right[pins].has(id))
  }
  if (field === 'requiredLinkIds')
    return setsEqual(
      linkedOnly(left.requiredLinkIds, left),
      linkedOnly(right.requiredLinkIds, left),
    )
  return SAME[field](left[field], right[field])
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
    pinnedToolIds: new Set(),
    pinnedMcpToolIds: new Set(),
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
    pinnedToolIds: new Set(agent.tools.filter((tool) => tool.pinned).map((tool) => tool.id)),
    pinnedMcpToolIds: new Set(
      (agent.mcp_tools ?? []).filter((tool) => tool.pinned).map((tool) => tool.id),
    ),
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
  return baseline !== null && FIELDS.some((field) => !sameField(field, draft, baseline))
}

function withFields(
  settings: AgentSettingsDraft,
  fields: readonly AgentSettingsField[],
  source: AgentSettingsDraft,
): AgentSettingsDraft {
  return { ...settings, ...Object.fromEntries(fields.map((field) => [field, source[field]])) }
}

export function editedFields(
  draft: AgentSettingsDraft,
  baseline: AgentSettingsDraft,
  sent: readonly AgentSettingsDraft[],
): AgentSettingsField[] {
  const mine = settingsAfterSaving(draft)
  return FIELDS.filter(
    (field) =>
      !STORED_FIELDS.includes(field) &&
      (!sameField(field, draft, baseline) ||
        sent.some((earlier) => !sameField(field, mine, earlier))),
  )
}

export function mergeUntouchedAgentSettingsDraft(
  draft: AgentSettingsDraft,
  previousBaseline: AgentSettingsDraft,
  nextBaseline: AgentSettingsDraft,
  sent: readonly AgentSettingsDraft[] = [],
): AgentSettingsDraft {
  return withFields(nextBaseline, editedFields(draft, previousBaseline, sent), draft)
}

export function finishEditing(
  draft: AgentSettingsDraft,
  edited: Partial<AgentSettingsDraft>,
  opened: Partial<AgentSettingsDraft>,
) {
  const after = { ...draft, ...edited }
  const before = { ...draft, ...opened }
  const fields = FIELDS.filter((field) => !sameField(field, after, before))
  return {
    draft: withFields(draft, fields, after),
    changedMeanwhile: fields.filter((field) => !sameField(field, draft, before)),
  }
}

export function fieldsChangedElsewhere(
  baseline: AgentSettingsDraft,
  latest: AgentSettingsDraft,
  sent: readonly AgentSettingsDraft[],
): AgentSettingsField[] {
  return FIELDS.filter(
    (field) =>
      !sameField(field, latest, baseline) && !sent.some((mine) => sameField(field, latest, mine)),
  )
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
    pinned_tool_ids: [...draft.pinnedToolIds].filter((id) => draft.selectedToolIds.has(id)),
    pinned_mcp_tool_ids: [...draft.pinnedMcpToolIds].filter((id) =>
      draft.selectedMcpToolIds.has(id),
    ),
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

export function linkedIds(settings: AgentSettingsDraft): string[] {
  return [
    ...settings.selectedToolIds,
    ...settings.selectedMcpToolIds,
    ...settings.selectedSkillIds,
    ...settings.selectedSubAgentIds,
  ]
}

export function settingsAfterSaving(draft: AgentSettingsDraft): AgentSettingsDraft {
  const { middleware_configs, model_params, pinned_tool_ids, pinned_mcp_tool_ids } =
    buildAgentUpdateRequest(draft)
  return {
    ...draft,
    requiredLinkIds: linkedOnly(draft.requiredLinkIds, draft),
    pinnedToolIds: new Set(pinned_tool_ids),
    pinnedMcpToolIds: new Set(pinned_mcp_tool_ids),
    storedMiddlewareConfigs: middleware_configs ?? [],
    storedModelParams: model_params ?? null,
  }
}

export class UnseenChangeError extends Error {}

export function rebaseAgentUpdate(
  draft: AgentSettingsDraft,
  baseline: AgentSettingsDraft,
  sent: readonly AgentSettingsDraft[],
  latest: Agent,
): AgentUpdateRequest | UnseenChangeError | null {
  const mine = settingsAfterSaving(draft)
  const saved = buildAgentSettingsDraftFromAgent(latest)
  const changedElsewhere = fieldsChangedElsewhere(baseline, saved, sent)
  const unsaved = editedFields(draft, baseline, sent).filter(
    (field) => !sameField(field, mine, saved),
  )
  const savedRequest = buildAgentUpdateRequest(saved)
  const changes: AgentUpdateRequest = Object.fromEntries(
    Object.entries(buildAgentUpdateRequest(withFields(saved, unsaved, mine))).filter(
      ([key, value]) => !jsonEqual(value, savedRequest[key as keyof AgentUpdateRequest]),
    ),
  )
  if (Object.keys(changes).length === 0) return changes
  if (changedElsewhere.length > 0) return null
  const othersMayHaveHiddenConnections =
    latest.my_permissions !== undefined &&
    unsaved.some((field) => CONNECTION_FIELDS.includes(field))
  return othersMayHaveHiddenConnections ? new UnseenChangeError() : changes
}
